"""隔离联动回归：不使用真实任务、模型、网络或用户数据库。"""
import asyncio
import json
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock
import pytest
from app.services.media_health import MediaHealth, MediaEnvironmentError
from app.services.queue_runtime import QueueRuntime, context
from app.services.task_queue_repository import QueueRepository
from app.services import task_queue


def healthy():
    health = MediaHealth(resolver=lambda: {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"},
                         runner=lambda command, **kwargs: subprocess.CompletedProcess(command, 0))
    health.verify()
    return health


@pytest.fixture
def isolated_job(tmp_path, monkeypatch):
    from app.services import screenshot_repair
    monkeypatch.setattr(screenshot_repair, "read_video_duration", lambda _: 10)
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "results"))
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    job = repository.enqueue_generation("task", {})
    context.job, context.repository = job, repository
    yield repository, job
    context.job, context.repository = None, None


def test_dispatcher_claims_only_free_slots_and_recovers_after_validation(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("first", {})
    repository.enqueue_generation("second", {})
    health = healthy()
    started, released, completed, second_started = [threading.Event() for _ in range(4)]
    def generate(job):
        if job["task_id"] == "first":
            started.set()
            assert released.wait(3)
            completed.set()
        else:
            second_started.set()
        return {"state": "succeeded"}
    runtime = QueueRuntime(repository, {"generate": generate}, health, workers=1)
    runtime.start()
    try:
        assert started.wait(2)
        assert repository.task_snapshot("second")["state"] == "queued"
        health.report_failure("ffmpeg", MediaEnvironmentError("resources", "资源不足"))
        released.set()
        assert completed.wait(2)
        assert not second_started.wait(0.1)
        assert repository.task_snapshot("second")["state"] == "queued"
        health.verify()
        assert second_started.wait(2)
        assert not repository.queue_snapshot()["paused"]
    finally:
        released.set()
        runtime.close()


def test_environment_error_is_not_full_generation_retry(tmp_path, monkeypatch):
    from app.routers import note
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path))
    run = Mock(side_effect=MediaEnvironmentError("resources", "资源不足"))
    monkeypatch.setattr(note, "_run_note_task_once", run)
    with pytest.raises(MediaEnvironmentError):
        note.run_note_task("task", "视频", "bilibili", "medium")
    assert run.call_count == 1


def test_cancelled_callback_cannot_write_result_or_status(isolated_job):
    from app.services.task_files import write_json, output_dir, update_status
    repository, job = isolated_job
    repository.cancel_task(job["task_id"])
    assert not write_json("task", ".json", {"markdown": "旧结果"})
    assert not update_status("task", "SUCCESS")
    assert not (output_dir() / "task.json").exists()


def test_older_generation_cannot_write_over_new_result(isolated_job):
    from app.services.task_files import write_json
    repository, job = isolated_job
    repository.enqueue_generation("task", {"新代次": True})
    assert not write_json("task", ".json", {"generation": job["generation"]})


def test_repair_only_missing_images_without_model_calls(isolated_job, monkeypatch, tmp_path):
    from app.services import screenshot_repair
    from app.services.task_files import write_json, output_dir
    from app.services.note import NoteGenerator
    repository, job = isolated_job
    video = tmp_path / "video.mp4"
    video.write_bytes("测试缓存".encode("utf-8"))
    image = tmp_path / "fixed.jpg"
    image.write_bytes("测试截图".encode("utf-8"))
    token = "<!--bilinote-missing:abc-->[截图暂缺（00:02）]"
    write_json("task", ".json", {"generation": job["generation"], "result_revision": 1,
        "markdown": "保留正文 ![](/已有.jpg) " + token,
        "completion": {"source": {"video_path": str(video)}, "items": [
            {"url": "/已有.jpg", "timestamp": 1, "index": 0},
            {"url": None, "timestamp": 2, "index": 1, "token": token}]}})
    forbidden = Mock(side_effect=AssertionError("补图不能加载模型"))
    monkeypatch.setattr(NoteGenerator, "__init__", forbidden)
    screenshot = Mock(return_value=str(image))
    monkeypatch.setattr(screenshot_repair, "generate_screenshot", screenshot)
    assert screenshot_repair.execute_screenshot_repair(job)["state"] == "succeeded"
    result = json.loads((output_dir() / "task.json").read_text(encoding="utf-8"))
    assert result["completion"]["failed"] == 0
    assert result["result_revision"] == 2
    assert "保留正文 ![](/已有.jpg)" in result["markdown"]
    assert screenshot.call_count == 1
    assert screenshot.call_args.args[2] == 2
    forbidden.assert_not_called()


def test_saved_result_recovery_creates_repair_without_replaying_generation(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    job = repository.enqueue_generation("task", {})
    repository.claim()
    (tmp_path / "task.json").write_text(json.dumps({"generation": job["generation"],
        "markdown": "已完成文字", "completion": {"status": "partial"}}), encoding="utf-8")
    repository.recover_saved_results(tmp_path)
    assert repository.recover_interrupted() == []
    assert repository.task_snapshot("task")["state"] == "succeeded"
    assert repository.claim()["kind"] == "repair"


def test_queue_directory_rejects_two_active_owners(tmp_path):
    from app.services.queue_lock import QueueLock
    first = QueueLock(tmp_path / "queue.lock")
    try:
        with pytest.raises(RuntimeError):
            QueueLock(tmp_path / "queue.lock")
    finally:
        first.close()
    QueueLock(tmp_path / "queue.lock").close()


def test_health_endpoint_polling_never_runs_tool(monkeypatch):
    from app.routers import config
    health = healthy()
    forbidden = Mock(side_effect=AssertionError("健康轮询不能启动进程"))
    health._runner = forbidden
    monkeypatch.setattr(config, "get_media_health", lambda: health)
    for _ in range(20):
        response = asyncio.run(config.sys_health())
        assert json.loads(response.body)["data"]["media_health"]["status"] == "ok"
    forbidden.assert_not_called()
