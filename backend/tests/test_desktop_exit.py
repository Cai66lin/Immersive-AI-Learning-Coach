"""退出门禁使用合成会话，不启动桌面或真实作业。"""
import subprocess
import threading

import pytest
from fastapi import HTTPException
from app.services import task_queue
from app.services.desktop_exit import coordinate_exit
from app.services.media_health import MediaHealth
from app.services.queue_runtime import QueueRuntime
from app.services.task_queue_repository import QueueRepository


def test_session_authorization_and_stale_commands(tmp_path, monkeypatch):
    # 本用例验证旧模式的会话门；项目Agent与新仓库门另有独立合成用例。
    from bilinote_runtime import profile
    monkeypatch.setattr(profile, 'is_desktop', lambda: False)
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    runtime = QueueRuntime(repository, {}, health)
    monkeypatch.setattr(task_queue, "_runtime", runtime)
    monkeypatch.setenv("BILINOTE_DESKTOP_SESSION", "合成会话")
    try:
        with pytest.raises(HTTPException) as error:
            coordinate_exit("prepare", 1, "其他会话")
        assert error.value.status_code == 403
        assert runtime._exit_attempt is None
        assert coordinate_exit("prepare", 1, "合成会话")["preparing"]
        assert coordinate_exit("prepare", 2, "合成会话")["attempt"] == 2
        with pytest.raises(HTTPException):
            coordinate_exit("cancel", 1, "合成会话")
        assert runtime._exit_attempt == 2
        coordinate_exit("cancel", 2, "合成会话")
        with pytest.raises(HTTPException):
            coordinate_exit("prepare", 2, "合成会话")
        assert runtime._exit_attempt is None
        assert not repository.queue_snapshot()["manual_paused"]
    finally:
        runtime.close()


def test_exit_preparation_stops_new_dispatch_but_not_running_stage(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("运行", {})
    repository.enqueue_generation("等待", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    started, finish, next_started = [threading.Event() for _ in range(3)]
    def run(job):
        if job["task_id"] == "运行":
            started.set()
            assert finish.wait(3)
        else:
            next_started.set()
    runtime = QueueRuntime(repository, {"generate": run}, health, workers=1)
    runtime.start()
    try:
        assert started.wait(2)
        assert runtime.exit_gate(1, True)
        finish.set()
        assert not next_started.wait(0.15)
        assert not repository.queue_snapshot()["manual_paused"]
        assert runtime.exit_gate(1, False)
        assert next_started.wait(2)
    finally:
        finish.set()
        runtime.close()


def test_exit_ack_waits_for_inflight_claim_and_returns_unstarted_job(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("领取中", {})
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    claiming, release, acknowledged, executed = [threading.Event() for _ in range(4)]
    original = repository.claim
    def claim():
        claiming.set()
        assert release.wait(3)
        return original()
    monkeypatch.setattr(repository, "claim", claim)
    runtime = QueueRuntime(repository, {"generate": lambda job: executed.set()}, health, workers=1)
    runtime.start()
    def prepare():
        if runtime.exit_gate(1, True):
            acknowledged.set()
    thread = threading.Thread(target=prepare, daemon=True)
    try:
        assert claiming.wait(2)
        thread.start()
        assert not acknowledged.wait(0.1)
        release.set()
        assert acknowledged.wait(2)
        assert not executed.is_set()
        assert repository.task_snapshot("领取中")["state"] == "queued"
        assert not repository.queue_snapshot()["manual_paused"]
        assert runtime.exit_gate(1, False)
        assert executed.wait(2)
    finally:
        release.set()
        runtime.close()
        if thread.ident is not None:
            thread.join(2)
