"""暂停意图、精确取消和恢复顺序的隔离回归，不接触安装版队列。"""
import sqlite3

from app.services.task_queue_repository import QueueRepository


def test_user_global_pause_survives_media_recovery_and_restart(tmp_path):
    path = tmp_path / "queue.sqlite3"
    repository = QueueRepository(path)
    repository.set_manual_pause(True)
    repository.pause({"kind": "resources", "message": "媒体异常"})
    repository.enqueue_generation("task", {})
    repository.resume()
    assert repository.queue_snapshot()["manual_paused"]
    assert repository.claim() is None
    reopened = QueueRepository(path)
    assert reopened.queue_snapshot()["manual_paused"]
    reopened.set_manual_pause(False)
    assert reopened.claim()["task_id"] == "task"


def test_paused_task_is_skipped_without_losing_original_order(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    first = repository.enqueue_generation("first", {})
    repository.enqueue_generation("second", {})
    assert repository.control_task("first", "pause", first["generation"])["status"] == "success"
    second = repository.claim()
    assert second["task_id"] == "second"
    repository.finish(second["id"], "succeeded")
    assert repository.claim() is None
    repository.enqueue_generation("third", {})
    repository.control_task("first", "resume", first["generation"])
    assert repository.claim()["task_id"] == "first"


def test_global_resume_does_not_clear_task_pause(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    generation = repository.enqueue_generation("task", {})["generation"]
    repository.control_task("task", "pause", generation)
    repository.set_manual_pause(True)
    repository.set_manual_pause(False)
    snapshot = repository.task_snapshot("task")
    assert snapshot["task_paused"]
    assert snapshot["control_state"] == "paused"
    assert repository.claim() is None


def test_running_task_reports_pausing_then_parks_without_failure(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("task", {})
    job = repository.claim()
    repository.control_task("task", "pause", job["generation"])
    assert repository.task_snapshot("task")["control_state"] == "pausing"
    repository.park(job["id"], "安全边界暂停")
    snapshot = repository.task_snapshot("task")
    assert snapshot["state"] == "queued"
    assert snapshot["control_state"] == "paused"
    assert repository.claim() is None


def test_stale_generation_control_cannot_cancel_or_pause_newer_run(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    first = repository.enqueue_generation("task", {})
    newer = repository.enqueue_generation("task", {})
    for action in ("cancel", "pause", "resume"):
        assert repository.control_task("task", action, first["generation"])["status"] == "failed"
    assert repository.is_current("task", newer["generation"])
    assert not repository.task_snapshot("task")["task_paused"]


def test_cancelled_callback_and_resume_cannot_revive_task(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("task", {})
    job = repository.claim()
    repository.control_task("task", "cancel", job["generation"])
    repository.park(job["id"])
    assert repository.task_snapshot("task")["state"] == "cancelled"
    assert repository.control_task("task", "resume", job["generation"])["status"] == "skipped"
    assert repository.claim() is None


def test_completed_race_is_not_relabelled_paused(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("task", {})
    job = repository.claim()
    repository.finish(job["id"], "succeeded")
    result = repository.control_task("task", "pause", job["generation"])
    assert result["status"] == "skipped"
    assert repository.task_snapshot("task")["control_state"] == "succeeded"


def test_parked_repair_keeps_automatic_failure_budget(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    generation = repository.enqueue_generation("task", {})["generation"]
    note = repository.claim()
    repository.finish(note["id"], "succeeded")
    repository.enqueue_repair("task", generation, {})
    repair = repository.claim()
    assert repair["automatic_attempts"] == 1
    repository.control_task("task", "pause", generation)
    repository.park(repair["id"])
    assert repository.task_snapshot("task")["state"] == "succeeded"
    assert repository.task_snapshot("task")["repair"]["automatic_attempts"] == 0
    repository.control_task("task", "resume", generation)
    assert repository.claim()["automatic_attempts"] == 1


def test_interrupted_generation_requires_explicit_resume_after_restart(tmp_path):
    path = tmp_path / "queue.sqlite3"
    repository = QueueRepository(path)
    original = repository.enqueue_generation("task", {"model_name": "原模型"})
    repository.claim()
    restarted = QueueRepository(path)
    restarted.recover_interrupted()
    assert restarted.claim() is None
    assert restarted.control_task("task", "resume", original["generation"])["status"] == "success"
    continued = restarted.claim()
    assert continued["generation"] == original["generation"]
    assert continued["payload"]["model_name"] == "原模型"


def test_legacy_schema_migrates_without_changing_existing_run(tmp_path):
    path = tmp_path / "queue.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE runs(task_id TEXT PRIMARY KEY,generation INTEGER NOT NULL,cancelled INTEGER NOT NULL DEFAULT 0)")
        connection.execute("INSERT INTO runs VALUES('legacy',7,0)")
    repository = QueueRepository(path)
    assert repository.is_current("legacy", 7)
    assert not repository.task_snapshot("legacy")["task_paused"]


def test_task_resume_leaves_environment_gate_closed(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    generation = repository.enqueue_generation("task", {})["generation"]
    repository.control_task("task", "pause", generation)
    repository.pause({"kind": "launch_failed", "message": "工具异常"})
    repository.control_task("task", "resume", generation)
    assert repository.task_snapshot("task")["environment_paused"]
    assert repository.claim() is None


def test_cancel_is_idempotent_for_legacy_frontend_only_note(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    assert repository.control_task("legacy", "cancel")["status"] == "success"
    assert repository.control_task("legacy", "cancel")["status"] == "success"


def test_stale_phase_update_cannot_touch_current_generation(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    old = repository.enqueue_generation("task", {})
    repository.set_phase(old["id"], "旧阶段")
    newer = repository.enqueue_generation("task", {})
    repository.set_phase(old["id"], "旧回调")
    assert repository.task_snapshot("task")["phase"] == ""
    repository.set_phase(newer["id"], "模型总结")
    assert repository.task_snapshot("task")["phase"] == "模型总结"
