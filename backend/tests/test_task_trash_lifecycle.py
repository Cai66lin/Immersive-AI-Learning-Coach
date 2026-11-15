"""使用临时项目和合成任务验证完整回收，不接触当前项目资料。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from task_trash_test_support import sample, references
from app.services.runtime_activity import RuntimeActivity
from app.services.task_queue_repository import QueueRepository
from app.services.task_trash.service import TrashService


class TrashLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.output = self.root / "backend/note_results"
        self.output.mkdir(parents=True)
        self.queue = QueueRepository(self.root / "backend/data/task_queue.sqlite3")
        self.activity = RuntimeActivity()
        self.clock = [100000.0]
        self.service = TrashService(self.root, self.queue, self.activity, now=lambda: self.clock[0])
        self.payload = sample()
        self.queue.enqueue_generation("note-a", {"video_url": "合成视频"})
        job = self.queue.claim()
        self.queue.finish(job["id"], "succeeded")
        self.result = self.output / "note-a.json"
        self.result.write_text(json.dumps({"generation": 1, "markdown": "合成正文"}), encoding="utf-8")

    def archived(self, payload=None):
        item = self.service.archive(payload or self.payload)
        self.assertEqual(item["state"], "archive_ready")
        item = self.service.remove_committed(item["id"], references())
        self.assertEqual(item["state"], "archived")
        return item

    def test_archive_then_restore_keeps_versions_chat_reading_and_no_generation(self):
        item = self.archived()
        self.assertFalse(self.result.exists())
        restored = self.service.restore(item["id"])
        self.assertEqual(restored["snapshot"]["task"]["markdown"], self.payload["task"]["markdown"])
        self.assertEqual(restored["snapshot"]["reading"], self.payload["reading"])
        self.assertEqual(restored["snapshot"]["chat"], self.payload["chat"])
        self.assertTrue(self.result.exists())
        self.service.restore_committed(item["id"])
        self.assertTrue(self.queue.task_snapshot("note-a")["task_paused"])
        self.assertIsNone(self.queue.claim())

    def test_source_image_gap_metadata_survives_archive_restore_and_reopen(self):
        gap = {'path': '/static/screenshots/source-missing.jpg', 'reason': 'source_not_found'}
        self.payload['task']['historyTransfer'] = {'packageId': 'synthetic', 'sourceStatus': 'SUCCESS',
            'resumeReason': 'source_job_terminal', 'imageGaps': [gap]}
        self.payload['task']['markdown'][0]['content'] += ' ![](' + gap['path'] + ')'
        with self.queue._connection(write=True) as connection:
            connection.execute('INSERT INTO history_image_gaps VALUES(?,?,?,?,?,?)',
                ('note-a', gap['path'], 'synthetic', 'synthetic-hash', 1, gap['reason']))
        item = self.archived()
        self.assertEqual(self.queue.history_image_gaps('note-a')[0]['path'], gap['path'])
        restored = self.service.restore(item['id'])
        self.assertEqual(restored['snapshot']['task']['historyTransfer']['imageGaps'], [gap])
        self.service.restore_committed(item['id'])
        reopened = QueueRepository(self.root / 'backend/data/task_queue.sqlite3')
        self.assertEqual(len(reopened.history_image_gaps('note-a')), 1)
        self.assertIsNone(reopened.claim())

    def test_active_lease_waits_until_writer_finishes(self):
        lease = self.activity.try_acquire("合成下载")
        self.addCleanup(lease.release)
        item = self.service.archive(self.payload)
        self.assertEqual(item["state"], "waiting")
        self.assertTrue(self.result.exists())
        lease.release()
        item = self.service.settle(item["id"])
        self.assertEqual(item["state"], "archive_ready")
        self.assertFalse(self.result.exists())

    def test_capacity_failure_keeps_live_files(self):
        self.service.quota_bytes = 1
        item = self.service.archive(self.payload)
        self.assertEqual(item["state"], "capacity")
        self.assertTrue(self.result.exists())
        self.assertFalse(self.queue.task_snapshot("note-a")["cancelled"])

    def test_shared_image_survives_archive_and_purge(self):
        image = self.root / "backend/static/screenshots/shared.jpg"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"synthetic-image")
        self.payload["task"]["markdown"][0]["content"] += " ![](/static/screenshots/shared.jpg)"
        self.payload["references"]["tasks"] += [{"id": "note-b", "images": ["/static/screenshots/shared.jpg"], "video_ids": []}]
        item = self.archived()
        self.assertTrue(image.exists())
        result = self.service.purge(item["id"], references([{"id": "note-b", "images": ["/static/screenshots/shared.jpg"], "video_ids": []}]))
        self.assertEqual(result["state"], "purged")
        self.assertTrue(image.exists())
        self.assertNotIn("snapshot", self.service.list()["items"][0])

    def test_duplicate_operation_never_moves_twice(self):
        first = self.service.archive(self.payload)
        second = self.service.archive(self.payload)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(self.service.list()["items"]), 1)

    def test_new_generation_is_blocked_while_in_trash(self):
        item = self.archived()
        with self.assertRaises(ValueError):
            self.queue.enqueue_generation("note-a", {})
        self.assertEqual(self.service.list()["items"][0]["id"], item["id"])

    def test_expiration_requires_complete_current_references(self):
        item = self.archived()
        self.clock[0] += 30 * 86400 + 1
        self.service.tick({"complete": False, "revision": "unknown", "tasks": []})
        self.assertEqual(self.service.list()["items"][0]["state"], "archived")
        self.service.tick(references())
        self.assertEqual(self.service.list()["items"][0]["state"], "purged")

    def test_restore_collision_never_overwrites_new_file(self):
        item = self.archived()
        self.result.write_text("新文件", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.service.restore(item["id"])
        self.assertEqual(self.result.read_text(encoding="utf-8"), "新文件")

    def test_reopen_reuses_persistent_operation(self):
        item = self.archived()
        reopened = TrashService(self.root, self.queue, self.activity, now=lambda: self.clock[0])
        self.assertEqual(reopened.list()["items"][0]["id"], item["id"])
        self.assertEqual(reopened.restore(item["id"])["snapshot"]["chat"]["draft"], "未发送草稿")

    def test_incomplete_references_do_not_move_files(self):
        self.payload["references"]["complete"] = False
        item = self.service.archive(self.payload)
        self.assertEqual(item["state"], "waiting")
        self.assertTrue(self.result.exists())

    def test_save_failure_does_not_cancel_or_move(self):
        with patch.object(self.service.repository, "create", side_effect=OSError("合成写入失败")):
            with self.assertRaises(OSError):
                self.service.archive(self.payload)
        self.assertFalse(self.queue.task_snapshot("note-a")["cancelled"])
        self.assertTrue(self.result.exists())


if __name__ == "__main__":
    unittest.main()
