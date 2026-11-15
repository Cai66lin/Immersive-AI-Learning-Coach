"""用受控阶段验证暂停释放名额，未执行真实下载或模型请求。"""
import subprocess
import threading

from app.services import task_queue
from app.services.media_health import MediaHealth
from app.services.queue_runtime import QueueRuntime
from app.services.task_queue_repository import QueueRepository


def test_dispatch_waiting_for_repository_does_not_hold_notification_lock(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    runtime = QueueRuntime(repository, {}, health, workers=1)
    entered = threading.Event()
    original = repository.has_runnable
    def checked():
        entered.set()
        return original()
    monkeypatch.setattr(repository, "has_runnable", checked)
    try:
        # 实际运行调度方法，仅由合成线程持有仓库锁；超时断言避免真死锁。
        with repository._lock:
            runtime.start()
            assert entered.wait(1)
            acquired = runtime._condition.acquire(timeout=0.2)
            if acquired:
                runtime._condition.release()
            assert acquired, "调度等待仓库锁时仍持有通知锁，持仓库锁的提交方无法通知"
    finally:
        runtime.close()


def test_notification_between_empty_check_and_wait_is_not_lost(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    checked, release, executed = [threading.Event() for _ in range(3)]
    original = repository.has_runnable
    first = [True]
    def has_runnable():
        value = original()
        if first[0]:
            first[0] = False
            checked.set()
            assert release.wait(3)
        return value
    monkeypatch.setattr(repository, "has_runnable", has_runnable)
    runtime = QueueRuntime(repository, {"generate": lambda job: executed.set()}, health, workers=1)
    runtime.start()
    try:
        assert checked.wait(2)
        repository.enqueue_generation("检查后新提交", {})
        runtime.notify()
        release.set()
        assert executed.wait(2)
    finally:
        release.set()
        runtime.close()


def test_stable_pause_never_claims_and_resume_wakes_dispatch(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("合成", {})
    repository.set_manual_pause(True)
    calls = []
    original = repository.claim
    def claim():
        calls.append(1)
        return original()
    monkeypatch.setattr(repository, "claim", claim)
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    executed = threading.Event()
    runtime = QueueRuntime(repository, {"generate": lambda job: executed.set()}, health, workers=1)
    runtime.start()
    try:
        assert not executed.wait(1.2)
        assert calls == []
        repository.set_manual_pause(False)
        runtime.notify()
        assert executed.wait(2)
        assert len(calls) == 1
    finally:
        runtime.close()


def test_safe_pause_releases_worker_for_other_task(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    first = repository.enqueue_generation("first", {})
    repository.enqueue_generation("second", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    started, boundary, second_started, resumed = [threading.Event() for _ in range(4)]
    calls = []

    def generate(job):
        calls.append(job["task_id"])
        if job["task_id"] == "first":
            if calls.count("first") == 1:
                started.set()
                assert boundary.wait(3)
                task_queue.control_checkpoint("first")
            else:
                resumed.set()
        else:
            second_started.set()
        return {"state": "succeeded"}

    runtime = QueueRuntime(repository, {"generate": generate}, health, workers=1)
    runtime.start()
    try:
        assert started.wait(2)
        repository.control_task("first", "pause", first["generation"])
        boundary.set()
        assert second_started.wait(2)
        assert repository.task_snapshot("first")["control_state"] == "paused"
        assert not resumed.is_set()
        repository.control_task("first", "resume", first["generation"])
        runtime.notify()
        assert resumed.wait(2)
        assert calls == ["first", "second", "first"]
    finally:
        boundary.set()
        runtime.close()


def test_media_recovery_does_not_start_user_paused_queue(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.set_manual_pause(True)
    repository.enqueue_generation("task", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    called = threading.Event()
    runtime = QueueRuntime(repository, {"generate": lambda job: called.set()}, health, workers=1)
    runtime.start()
    try:
        health.verify()
        assert not called.wait(0.1)
        assert repository.queue_snapshot()["manual_paused"]
    finally:
        runtime.close()


def test_unknown_media_gate_is_not_hidden_by_manual_pause(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.set_manual_pause(True)
    repository.enqueue_generation("task", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    runtime = QueueRuntime(repository, {"generate": lambda job: {"state": "succeeded"}}, health, workers=1)
    try:
        assert repository.queue_snapshot()["environment_paused"]
        repository.set_manual_pause(False)
        assert repository.claim() is None
        health.verify()
        assert repository.claim()["task_id"] == "task"
    finally:
        runtime.close()


def test_graceful_shutdown_records_interruption_at_boundary(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("task", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    started, boundary = threading.Event(), threading.Event()

    def generate(job):
        started.set()
        assert boundary.wait(3)
        task_queue.control_checkpoint("task")
        raise AssertionError("停止后的下一阶段不能运行")

    runtime = QueueRuntime(repository, {"generate": generate}, health, workers=1)
    runtime.start()
    try:
        assert started.wait(2)
        runtime.close()
        boundary.set()
        with runtime._condition:
            assert runtime._condition.wait_for(lambda: runtime._active == 0, timeout=2)
        assert repository.task_snapshot("task")["control_state"] == "interrupted"
        assert repository.claim() is None
    finally:
        boundary.set()
        runtime.close()
