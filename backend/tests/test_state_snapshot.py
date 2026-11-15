"""轻量读取在隔离目录验证，不读取或改写安装版笔记。"""
import json
from pathlib import Path

from app.services.task_queue_repository import QueueRepository
from app.services.task_state_snapshot import task_state_snapshot


def test_snapshot_does_not_decode_payload(tmp_path, monkeypatch):
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    repository.enqueue_generation("合成", {"正文": "字" * 1048576})
    def checked(row):
        assert "payload" not in row.keys()
        return dict(row)
    monkeypatch.setattr(repository, "_row", checked)
    snapshot = repository.task_snapshot("合成")
    assert "payload" not in (snapshot.get("repair") or {})
    assert snapshot["state"] == "queued"
    assert repository.has_runnable()
    repository.set_manual_pause(True)
    assert not repository.has_runnable()


def test_state_only_reads_small_status_and_stats_result(tmp_path, monkeypatch):
    (tmp_path / "合成.status.json").write_text(json.dumps({"status": "SUCCESS"}), encoding="utf-8")
    result = tmp_path / "合成.json"
    result.write_text("正文" * 524288, encoding="utf-8")
    original = Path.read_text
    read = []

    def checked(path, *args, **kwargs):
        read.append(path.name)
        assert path.name != "合成.json"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", checked)
    first = task_state_snapshot("合成", None, tmp_path)
    assert first["status"] == "SUCCESS"
    assert read == ["合成.status.json"]
    result.write_text("补图后的正文", encoding="utf-8")
    assert task_state_snapshot("合成", None, tmp_path)["result_token"] != first["result_token"]


def test_pause_and_finished_repair_have_separate_status(tmp_path):
    queue = {"generation": 1, "state": "queued", "cancelled": False, "paused": True,
             "pause_reasons": [{"message": "用户暂停"}], "control_state": "paused"}
    assert task_state_snapshot("合成", queue, tmp_path)["status"] == "PAUSED"
    queue["state"] = "succeeded"
    (tmp_path / "合成.json").write_text("合成正文", encoding="utf-8")
    assert task_state_snapshot("合成", queue, tmp_path)["status"] == "SUCCESS"
