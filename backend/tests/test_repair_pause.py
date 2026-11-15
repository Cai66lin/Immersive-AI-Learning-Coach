"""补图安全边界与重启回归；仅使用隔离产物和受控截图。"""
import json
from unittest.mock import Mock

import pytest

from app.services import screenshot_repair, task_queue
from app.services.queue_runtime import context
from app.services.task_control_state import TaskPaused
from app.services.task_files import output_dir, write_json
from app.services.task_queue_repository import QueueRepository


@pytest.fixture
def repair_job(tmp_path, monkeypatch):
    monkeypatch.setattr(screenshot_repair, "read_video_duration", lambda _: 10)
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "results"))
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    generation = repository.enqueue_generation("task", {})["generation"]
    original = repository.claim()
    repository.finish(original["id"], "succeeded")
    repository.enqueue_repair("task", generation, {})
    job = repository.claim()
    context.job, context.repository, context.runtime = job, repository, None
    token = "<!--bilinote-missing:test-->[截图暂缺（00:02）]"
    write_json("task", ".json", {
        "generation": generation, "result_revision": 1,
        "markdown": "正文 ![](/已有.jpg) " + token,
        "completion": {"source": {"platform": "bilibili", "video_url": "隔离地址"},
                       "items": [{"index": 0, "timestamp": 1, "url": "/已有.jpg"},
                                 {"index": 1, "timestamp": 2, "url": None, "token": token}]},
    })
    yield repository, job
    context.job, context.repository, context.runtime = None, None, None


def read_result():
    return json.loads((output_dir() / "task.json").read_text(encoding="utf-8"))


def test_download_boundary_saves_source_then_resume_only_repairs_missing(repair_job, tmp_path, monkeypatch):
    from app.services.constant import SUPPORT_PLATFORM_MAP
    repository, job = repair_job
    video = tmp_path / "video.mp4"
    image = tmp_path / "image.jpg"
    image.write_bytes(b"image")

    def download(_):
        video.write_bytes(b"video")
        repository.control_task("task", "pause", job["generation"])
        return str(video)

    downloader = Mock(download_video=Mock(side_effect=download))
    monkeypatch.setitem(SUPPORT_PLATFORM_MAP, "bilibili", downloader)
    screenshot = Mock(return_value=str(image))
    monkeypatch.setattr(screenshot_repair, "generate_screenshot", screenshot)
    with pytest.raises(TaskPaused):
        screenshot_repair.execute_screenshot_repair(job)
    repository.park(job["id"])
    assert read_result()["completion"]["source"]["video_path"] == str(video)
    assert read_result()["markdown"].startswith("正文 ![](/已有.jpg)")
    screenshot.assert_not_called()
    assert repository.task_snapshot("task")["repair"]["automatic_attempts"] == 0
    repository.control_task("task", "resume", job["generation"])
    context.job = repository.claim()
    outcome = screenshot_repair.execute_screenshot_repair(context.job)
    assert outcome["state"] == "succeeded"
    downloader.download_video.assert_called_once()
    screenshot.assert_called_once()
    assert read_result()["completion"]["failed"] == 0


def test_partial_batch_saves_progress_before_pause(repair_job, tmp_path, monkeypatch):
    repository, job = repair_job
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video")
    result = read_result()
    result["completion"]["source"]["video_path"] = str(video)
    write_json("task", ".json", result)

    def failed_screenshot(*args):
        repository.control_task("task", "pause", job["generation"])
        raise ValueError("受控坏帧")

    monkeypatch.setattr(screenshot_repair, "generate_screenshot", failed_screenshot)
    with pytest.raises(TaskPaused):
        screenshot_repair.execute_screenshot_repair(job)
    repository.park(job["id"])
    assert read_result()["completion"]["items"][1]["reason"] == "受控坏帧"
    assert repository.task_snapshot("task")["state"] == "succeeded"
    assert repository.task_snapshot("task")["control_state"] == "paused"
    assert repository.task_snapshot("task")["repair"]["automatic_attempts"] == 0


def test_complete_batch_wins_over_pause_race(repair_job, tmp_path, monkeypatch):
    repository, job = repair_job
    video, image = tmp_path / "video.mp4", tmp_path / "image.jpg"
    video.write_bytes(b"video")
    image.write_bytes(b"image")
    result = read_result()
    result["completion"]["source"]["video_path"] = str(video)
    write_json("task", ".json", result)

    def screenshot(*args):
        repository.control_task("task", "pause", job["generation"])
        return str(image)

    monkeypatch.setattr(screenshot_repair, "generate_screenshot", screenshot)
    outcome = screenshot_repair.execute_screenshot_repair(job)
    repository.finish(job["id"], outcome["state"])
    assert read_result()["completion"]["failed"] == 0
    assert repository.task_snapshot("task")["control_state"] == "succeeded"


def test_cancel_during_screenshot_cannot_publish_result(repair_job, tmp_path, monkeypatch):
    repository, job = repair_job
    video, image = tmp_path / "video.mp4", tmp_path / "image.jpg"
    video.write_bytes(b"video")
    image.write_bytes(b"image")
    result = read_result()
    result["completion"]["source"]["video_path"] = str(video)
    write_json("task", ".json", result)

    def screenshot(*args):
        repository.control_task("task", "cancel", job["generation"])
        return str(image)

    monkeypatch.setattr(screenshot_repair, "generate_screenshot", screenshot)
    assert screenshot_repair.execute_screenshot_repair(job)["state"] == "cancelled"
    assert read_result() == result


def test_out_of_range_repair_finishes_failed_without_executing_or_discarding_marker(repair_job, tmp_path, monkeypatch):
    repository, job = repair_job
    video = tmp_path / "video.mp4"
    video.write_bytes(b"synthetic-video")
    original = read_result()
    original["completion"]["source"]["video_path"] = str(video)
    write_json("task", ".json", original)
    monkeypatch.setattr(screenshot_repair, "read_video_duration", lambda _: 1.5)
    screenshot = Mock()
    monkeypatch.setattr(screenshot_repair, "generate_screenshot", screenshot)
    outcome = screenshot_repair.execute_screenshot_repair(job)
    repository.finish(job["id"], outcome["state"])
    assert outcome["state"] == "failed"
    assert repository.claim() is None
    result = read_result()
    assert result["completion"]["failed"] == 1
    assert result["completion"]["items"][1]["reason"] == "screenshot_time_out_of_range"
    assert result["completion"]["items"][0]["url"] == "/已有.jpg"
    assert result["markdown"] == original["markdown"]
    screenshot.assert_not_called()


def test_interrupted_repair_requires_manual_resume(repair_job):
    repository, job = repair_job
    reopened = QueueRepository(repository.path)
    assert reopened.recover_interrupted() == []
    assert reopened.task_snapshot("task")["state"] == "succeeded"
    assert reopened.task_snapshot("task")["control_state"] == "interrupted"
    assert reopened.claim() is None
    assert reopened.control_task("task", "resume", job["generation"])["status"] == "success"
    assert reopened.claim()["kind"] == "repair"
