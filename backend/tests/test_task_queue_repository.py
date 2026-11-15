"""用临时数据库验证领取、取消和补图预算，不触碰用户队列。"""

from app.services.task_queue_repository import QueueRepository


def test_generation_priority_and_exact_cancellation(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    run = repository.enqueue_generation("task-a", {"video_url": "同合集?p=1"})
    repository.enqueue_repair("task-a", run["generation"], {"missing": [1]})
    repository.enqueue_generation("task-b", {"video_url": "同合集?p=2"})
    first = repository.claim()
    assert first["kind"] == "generate"
    assert first["task_id"] == "task-a"
    repository.finish(first["id"], "succeeded")
    second = repository.claim()
    assert second["task_id"] == "task-b"
    repository.finish(second["id"], "succeeded")
    repository.cancel_task("task-a")
    assert repository.claim() is None
    assert repository.is_current("task-b", second["generation"])


def test_pause_is_durable_and_accepts_submissions(tmp_path):
    path = tmp_path / "queue.sqlite3"
    repository = QueueRepository(path)
    repository.pause({"kind": "resources", "message": "内存不足"})
    repository.enqueue_generation("task", {"video_url": "视频"})
    assert repository.claim() is None
    reopened = QueueRepository(path)
    assert reopened.queue_snapshot()["paused"]
    reopened.resume()
    assert reopened.claim()["task_id"] == "task"


def test_recovery_does_not_replay_running_generation(tmp_path):
    path = tmp_path / "queue.sqlite3"
    repository = QueueRepository(path)
    repository.enqueue_generation("running", {})
    repository.enqueue_generation("waiting", {})
    first = repository.claim()
    assert first["task_id"] == "running"
    restarted = QueueRepository(path)
    interrupted = restarted.recover_interrupted()
    assert [row["task_id"] for row in interrupted] == ["running"]
    assert restarted.task_snapshot("running")["state"] == "interrupted"
    assert restarted.claim()["task_id"] == "waiting"


def test_old_generation_and_cancelled_task_are_not_current(tmp_path):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    first = repository.enqueue_generation("task", {"version": 1})
    newer = repository.enqueue_generation("task", {"version": 2})
    assert not repository.is_current("task", first["generation"])
    assert repository.is_current("task", newer["generation"])
    assert repository.claim()["payload"]["version"] == 2
    repository.cancel_task("task")
    assert not repository.is_current("task", newer["generation"])


def test_automatic_repair_budget_is_not_reset_by_reopen_or_duplicate(tmp_path):
    path = tmp_path / "queue.sqlite3"
    repository = QueueRepository(path)
    generation = repository.enqueue_generation("task", {})["generation"]
    note = repository.claim()
    repository.finish(note["id"], "succeeded")
    repair = repository.enqueue_repair("task", generation, {"missing": [1]})
    assert repository.enqueue_repair("task", generation, {"missing": [1]})["id"] == repair["id"]
    first = repository.claim()
    assert first["automatic_attempts"] == 1
    repository.finish(first["id"], "queued")
    restarted = QueueRepository(path)
    second = restarted.claim()
    assert second["automatic_attempts"] == 2
    restarted.finish(second["id"], "queued")
    assert restarted.claim() is None
    assert restarted.task_snapshot("task")["repair"]["automatic_attempts"] == 2
    restarted.enqueue_repair("task", generation, {}, manual=True)
    manual = restarted.claim()
    assert manual["manual"]
    assert manual["automatic_attempts"] == 2
    restarted.finish(manual["id"], "failed")
    assert restarted.claim() is None
