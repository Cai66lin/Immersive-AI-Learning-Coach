"""完整阶段续跑、产物保护与代次隔离，不调用真实模型。"""
import json
from unittest.mock import Mock

import pytest

from app.services.queue_runtime import context
from app.services.stage_checkpoint import StageCheckpoint
from app.services.task_control_state import TaskPaused, TaskCancelled, CheckpointInvalid
from app.services.task_queue_repository import QueueRepository


@pytest.fixture
def isolated_stage(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "results"))
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    job = repository.enqueue_generation("task", {"model_name": "原模型"})
    context.job, context.repository = job, repository
    yield repository, job, tmp_path
    context.job, context.repository = None, None


def test_completed_stage_survives_pause_and_does_not_repeat_model(isolated_stage):
    repository, job, _ = isolated_stage
    checkpoint = StageCheckpoint("task")

    def model():
        repository.control_task("task", "pause", job["generation"])
        return {"markdown": "已完成模型结果", "images": ["原图"]}

    with pytest.raises(TaskPaused):
        checkpoint.run("summary", model)
    assert repository.task_snapshot("task")["phase"] == "模型总结"
    repository.control_task("task", "resume", job["generation"])
    forbidden = Mock(side_effect=AssertionError("完整总结不得重复计费"))
    result = StageCheckpoint("task").run("summary", forbidden)
    assert result == {"markdown": "已完成模型结果", "images": ["原图"]}
    forbidden.assert_not_called()


def test_restart_reuses_completed_stages_and_original_parameters(isolated_stage):
    repository, job, _ = isolated_stage
    StageCheckpoint("task").run("transcript", lambda: {"text": "字幕", "segments": [1, 2]})
    context.repository = QueueRepository(repository.path)
    context.job = context.repository.get_job("task", job["generation"])
    assert StageCheckpoint("task").run("transcript", lambda: pytest.fail("不应重新转写"))["segments"] == [1, 2]


def test_changed_stage_artifact_refuses_silent_rework(isolated_stage):
    _, _, tmp_path = isolated_stage
    video = tmp_path / "video.mp4"
    video.write_bytes(b"original")
    StageCheckpoint("task").run("media", lambda: {"video": str(video)}, artifacts=lambda: [video])
    video.write_bytes(b"changed!")
    with pytest.raises(CheckpointInvalid):
        StageCheckpoint("task")


def test_invalid_json_checkpoint_is_not_silently_discarded(isolated_stage):
    checkpoint = StageCheckpoint("task")
    checkpoint.run("summary", lambda: "正文")
    checkpoint.path.write_text("{", encoding="utf-8")
    with pytest.raises(CheckpointInvalid):
        StageCheckpoint("task")


def test_cancel_during_stage_does_not_save_or_start_next_stage(isolated_stage):
    repository, job, _ = isolated_stage
    checkpoint = StageCheckpoint("task")

    def work():
        repository.control_task("task", "cancel", job["generation"])
        return "旧结果"

    with pytest.raises(TaskCancelled):
        checkpoint.run("summary", work)
    assert not checkpoint.path.exists()


def test_new_generation_cannot_reuse_previous_complete_stage(isolated_stage):
    repository, _, _ = isolated_stage
    old = StageCheckpoint("task")
    old.run("summary", lambda: "旧正文")
    newer = repository.enqueue_generation("task", {"model_name": "新模型"})
    context.job = newer
    checkpoint = StageCheckpoint("task")
    assert checkpoint.path != old.path
    assert checkpoint.run("summary", lambda: "新正文") == "新正文"


def test_changed_original_payload_is_rejected(isolated_stage):
    _, job, _ = isolated_stage
    StageCheckpoint("task").run("summary", lambda: "正文")
    context.job = {**job, "payload": {"model_name": "其他模型"}}
    with pytest.raises(CheckpointInvalid):
        StageCheckpoint("task")


def test_stage_snapshot_does_not_store_credentials(isolated_stage):
    checkpoint = StageCheckpoint("task")
    checkpoint.run("summary", lambda: "正文")
    data = json.loads(checkpoint.path.read_text(encoding="utf-8"))
    assert "payload" not in data
    assert data["generation"] == 1


def test_missing_registered_checkpoint_refuses_silent_rework(isolated_stage):
    repository, job, _ = isolated_stage
    checkpoint = StageCheckpoint("task")
    checkpoint.run("summary", lambda: "已计费完成的正文")
    assert repository.get_job("task", job["generation"])["checkpoint_saved"] == 1
    checkpoint.path.unlink()
    with pytest.raises(CheckpointInvalid, match="检查点缺失"):
        StageCheckpoint("task")
