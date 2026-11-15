"""控制接口、状态展示和批量结果的隔离回归。"""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.routers import note
from app.services import task_queue
from app.services.task_queue_repository import QueueRepository


@pytest.fixture
def api_queue(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    runtime = SimpleNamespace(repository=repository, notify=Mock())
    monkeypatch.setattr(task_queue, "_runtime", runtime)
    monkeypatch.setattr(note, "NOTE_OUTPUT_DIR", tmp_path / "results")
    return repository, runtime


def data(response):
    return json.loads(response.body)["data"]


def test_batch_controls_finish_all_targets_and_keep_per_item_results(api_queue):
    repository, _ = api_queue
    old = repository.enqueue_generation("changed", {})
    newer = repository.enqueue_generation("changed", {})
    target = repository.enqueue_generation("target", {})
    result = data(note.control_tasks(note.TaskControlRequest(action="cancel", tasks=[
        note.RecordRequest(task_id="changed", generation=old["generation"]),
        note.RecordRequest(task_id="target", generation=target["generation"]),
        note.RecordRequest(task_id="target", generation=target["generation"]),
        note.RecordRequest(),
    ])))
    assert result["counts"] == {"success": 1, "failed": 2, "skipped": 1}
    assert len(result["results"]) == 4
    assert repository.is_current("changed", newer["generation"])
    assert not repository.is_current("target", target["generation"])


def test_status_distinguishes_manual_pause_and_interruption(api_queue):
    repository, _ = api_queue
    job = repository.enqueue_generation("task", {})
    repository.control_task("task", "pause", job["generation"])
    paused = data(note.get_task_status("task"))
    assert paused["status"] == "PAUSED"
    assert paused["queue"]["task_paused"]
    repository.control_task("task", "resume", job["generation"])
    repository.claim()
    repository.recover_interrupted()
    assert data(note.get_task_status("task"))["status"] == "INTERRUPTED"


def test_global_continue_does_not_override_environment_or_task_pause(api_queue):
    repository, _ = api_queue
    job = repository.enqueue_generation("task", {})
    repository.control_task("task", "pause", job["generation"])
    repository.pause({"kind": "missing", "message": "工具未就绪"})
    note.control_queue(note.QueueControlRequest(paused=True))
    result = data(note.control_queue(note.QueueControlRequest(paused=False)))
    assert not result["manual_paused"]
    assert result["environment_paused"]
    assert repository.task_snapshot("task")["task_paused"]
    assert repository.claim() is None


def test_single_delete_stale_generation_is_rejected(api_queue):
    repository, _ = api_queue
    old = repository.enqueue_generation("task", {})
    newer = repository.enqueue_generation("task", {})
    result = json.loads(note.delete_task(note.RecordRequest(task_id="task", generation=old["generation"])).body)
    assert result["code"] != 0
    assert repository.is_current("task", newer["generation"])


def test_batch_response_does_not_expose_repair_payload(api_queue):
    repository, _ = api_queue
    job = repository.enqueue_generation("task", {})
    repository.enqueue_repair("task", job["generation"], {"private": "内部恢复上下文"})
    result = data(note.control_tasks(note.TaskControlRequest(action="pause", tasks=[note.RecordRequest(task_id="task")])))
    assert "payload" not in result["results"][0]["queue"]["repair"]


def test_legacy_runtime_config_is_frozen_only_once(api_queue):
    repository, _ = api_queue
    job = repository.enqueue_generation("task", {})
    first = repository.freeze_runtime_config(job["id"], {"transcriber_type": "fast-whisper", "whisper_model_size": "base"})
    second = repository.freeze_runtime_config(job["id"], {"transcriber_type": "groq", "whisper_model_size": "tiny"})
    assert second == first


def test_unreasonable_batch_size_is_rejected_without_side_effects(api_queue):
    repository, runtime = api_queue
    response = json.loads(note.control_tasks(note.TaskControlRequest(action="cancel", tasks=[])).body)
    assert response["code"] != 0
    runtime.notify.assert_not_called()
    assert repository.queue_snapshot()["counts"] == {}


def test_lightweight_snapshot_omits_body_and_private_recovery_data(api_queue, monkeypatch):
    repository, _ = api_queue
    job = repository.enqueue_generation("task", {"private": "内部生成参数"})
    repository.enqueue_repair("task", job["generation"], {"private": "内部补图参数"})
    monkeypatch.setattr(note, "load_note_from_file", Mock(side_effect=AssertionError("控制快照不应读取正文")), raising=False)
    response = data(note.task_control_snapshot(note.TaskSnapshotsRequest(tasks=[
        note.RecordRequest(task_id="task"), note.RecordRequest(task_id="legacy"),
    ])))
    assert response["results"][0]["generation"] == job["generation"]
    assert response["results"][1]["generation"] == 0
    assert response["results"][1]["queue"] is None
    encoded = json.dumps(response, ensure_ascii=False)
    assert "内部" not in encoded and "markdown" not in encoded and "payload" not in encoded
