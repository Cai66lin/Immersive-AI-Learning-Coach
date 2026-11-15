"""共享环境活动边界与刷新竞态；不调用真实模型或用户实例。"""

import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.media_health import MediaHealth
from app.services.media_refresh import MediaRefresher
from app.services.queue_runtime import QueueRuntime
from app.services.runtime_activity import RuntimeActivity, RuntimeBusyError, RuntimeWaitTimeout
from app.services.task_queue_repository import QueueRepository


def healthy():
    health = MediaHealth(resolver=lambda: {"ffmpeg": "工具", "ffprobe": "探测"},
        runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    return health


def test_claimed_job_not_started_still_prevents_refresh(tmp_path):
    gate, submitted = RuntimeActivity(), threading.Event()
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("任务", {})
    runtime = QueueRuntime(repository, {"generate": lambda job: {"state": "succeeded"}}, healthy(), activity=gate)
    pool = runtime._pool
    pool.shutdown()
    pending = []
    class DeferredPool:
        def submit(self, fn, *args):
            pending.append((fn, args))
            submitted.set()
        def shutdown(self, **kwargs):
            pass
    runtime._pool = DeferredPool()
    runtime.start()
    try:
        assert submitted.wait(2)
        assert repository.task_snapshot("任务")["state"] == "running"
        with pytest.raises(RuntimeBusyError):
            with gate.refresh():
                pass
        repository.cancel_task("任务")
        assert gate.snapshot()["active"]
        fn, args = pending[0]
        fn(*args)
        assert gate.snapshot()["active"] == {}
    finally:
        runtime.close()


def test_refresh_blocks_claim_but_allows_submissions_and_resumes(tmp_path):
    gate, started = RuntimeActivity(), threading.Event()
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    runtime = QueueRuntime(repository, {"generate": lambda job: started.set() or {"state": "succeeded"}}, healthy(), activity=gate)
    try:
        with gate.refresh():
            runtime.start()
            repository.enqueue_generation("新增任务", {})
            runtime.notify()
            assert not started.wait(0.05)
            assert repository.task_snapshot("新增任务")["state"] == "queued"
        runtime.notify()
        assert started.wait(2)
    finally:
        runtime.close()


def test_submit_exception_releases_lease_and_records_explicit_failure(tmp_path):
    gate, finished = RuntimeActivity(), threading.Event()
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("任务", {})
    runtime = QueueRuntime(repository, {}, healthy(), activity=gate)
    runtime._pool.shutdown()
    finish = repository.finish
    def record(*args, **kwargs):
        finish(*args, **kwargs)
        finished.set()
    repository.finish = record
    runtime.start()
    try:
        assert finished.wait(2)
        assert repository.task_snapshot("任务")["state"] == "failed"
        assert gate.snapshot()["active"] == {}
        assert runtime._active == 0
    finally:
        runtime.close()


def test_two_refreshes_no_duplicate_probe_and_callbacks_cannot_leak_exclusive():
    gate, entered, release = RuntimeActivity(), threading.Event(), threading.Event()
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        entered.set()
        assert release.wait(2)
        return subprocess.CompletedProcess(command, 0)
    health = MediaHealth(runner=runner)
    health.subscribe(lambda snapshot: (_ for _ in ()).throw(ValueError("故意失败的监听")))
    env = {"PATH": "原值"}
    refresher = MediaRefresher(health, gate, lambda: "新值", env, lambda path: {"ffmpeg": "工具", "ffprobe": "探测"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(refresher.refresh)
        assert entered.wait(2)
        try:
            assert refresher.refresh()["refresh"]["status"] == "checking"
            assert health.snapshot()["checking"]
            assert len(calls) == 1
        finally:
            release.set()
        assert first.result()["refresh"]["applied"]
    assert len(calls) == 2
    assert not gate.snapshot()["refreshing"]


@pytest.mark.parametrize("method,args", [("query", ("任务", "问题")), ("delete_index", ("任务",)),
    ("is_indexed", ("任务",)), ("index_task", ("任务",)), ("__init__", ())])
def test_vector_wait_timeout_is_not_swallowed(method, args, monkeypatch):
    from app.services import runtime_activity as activity_module
    from app.services.vector_store import VectorStoreManager
    class BlockedGate:
        def operation(self, kind):
            raise RuntimeWaitTimeout()
    monkeypatch.setattr(activity_module, "runtime_activity", BlockedGate())
    manager = object.__new__(VectorStoreManager)
    with pytest.raises(RuntimeWaitTimeout):
        getattr(manager, method)(*args)


def test_index_submission_waits_before_callable_and_releases_after_exception(monkeypatch):
    from app.services import runtime_activity as activity_module, task_queue
    gate, started = RuntimeActivity(), threading.Event()
    monkeypatch.setattr(activity_module, "runtime_activity", gate)
    def index():
        started.set()
        assert gate.snapshot()["active"] == {"自动索引": 1}
        raise ValueError("替身索引失败")
    with gate.refresh():
        future = task_queue.submit_index(index)
        assert not started.wait(0.05)
    with pytest.raises(ValueError):
        future.result(timeout=2)
    assert gate.snapshot()["active"] == {}
