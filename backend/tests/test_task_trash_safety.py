"""回收失败与共享边界；所有文件均来自合成临时项目。"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from task_trash_test_support import sample, references
from app.services.runtime_activity import RuntimeActivity
from app.services.task_queue_repository import QueueRepository
from app.services.task_trash.service import TrashService


class TrashSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.queue = QueueRepository(self.root / "backend/data/queue.sqlite3")
        self.activity = RuntimeActivity()
        self.service = TrashService(self.root, self.queue, self.activity)
        self.payload = sample()
        self.result = self.root / "backend/note_results/note-a.json"
        self.result.parent.mkdir(parents=True)
        self.result.write_text('{"generation":1,"markdown":"合成成果"}', encoding="utf-8")

    def archive(self):
        item = self.service.archive(self.payload)
        self.assertEqual(item["state"], "archive_ready")
        return self.service.remove_committed(item["id"], references())

    def image(self):
        image = self.root / "backend/static/screenshots/picture.png"
        image.parent.mkdir(parents=True)
        image.write_bytes(b"synthetic")
        self.payload["task"]["markdown"][0]["content"] = "![](/static/screenshots/picture.png)"
        return image

    def test_failed_remove_ack_keeps_recovery_snapshot_and_files(self):
        item = self.service.archive(self.payload)
        with self.assertRaises(ValueError):
            self.service.remove_committed(item["id"], self.payload["references"])
        self.assertEqual(self.service.item(item["id"])["state"], "archive_ready")
        self.assertEqual(self.service.repository.snapshot(item["id"])["chat"]["draft"], "未发送草稿")

    def test_current_course_snapshot_keeps_image_in_place(self):
        image = self.image()
        source = self.root / "sources/project/course/revision.md"
        source.parent.mkdir(parents=True)
        source.write_text("![](/static/screenshots/picture.png)", encoding="utf-8")
        item = self.archive()
        self.assertTrue(image.exists())
        self.assertEqual(self.service.purge(item["id"], references())["state"], "purged")
        self.assertTrue(image.exists())

    def test_gap_cleanup_only_removes_current_owner_after_actual_purge(self):
        gap = '/static/screenshots/source-missing.png'
        with self.queue._connection(write=True) as connection:
            for owner in ('note-a', 'note-b'):
                connection.execute('INSERT INTO history_image_gaps VALUES(?,?,?,?,?,?)',
                    (owner, gap, 'synthetic', 'hash', 1, 'source_not_found'))
        item = self.archive()
        self.assertEqual(len(self.queue.history_image_gaps('note-a')), 1)
        self.assertEqual(self.service.purge(item['id'], references())['state'], 'purged')
        self.assertEqual(self.queue.history_image_gaps('note-a'), [])
        self.assertEqual(len(self.queue.history_image_gaps('note-b')), 1)

    def test_last_trash_reference_reclaims_previously_shared_image(self):
        image = self.image()
        second = sample("note-b")
        second["task"]["markdown"][0]["content"] = "![](/static/screenshots/picture.png)"
        self.payload["references"]["tasks"].append({"id": "note-b", "images": ["/static/screenshots/picture.png"], "video_ids": []})
        first = self.service.archive(self.payload)
        self.service.remove_committed(first["id"], second["references"])
        second_item = self.service.archive(second)
        self.service.remove_committed(second_item["id"], references())
        self.assertTrue(image.exists())
        self.service.purge(first["id"], references())
        self.assertTrue(image.exists())
        final = self.service.purge(second_item["id"], references())
        self.assertEqual(final["state"], "purged")
        self.assertFalse(image.exists())

    def test_new_reference_after_archive_moves_image_back_instead_of_deleting(self):
        image = self.image()
        item = self.archive()
        self.assertFalse(image.exists())
        shared = references([{"id": "new-task", "images": ["/static/screenshots/picture.png"], "video_ids": []}])
        result = self.service.purge(item["id"], shared)
        self.assertEqual(result["state"], "purged")
        self.assertTrue(image.exists())
        self.assertGreater(result["retained_count"], 0)

    def test_partial_cleanup_never_claims_complete_and_can_resume(self):
        self.image()
        item = self.archive()
        original = Path.unlink
        def fail_image(path, *args, **kwargs):
            if path.suffix == ".png":
                raise PermissionError("合成占用")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_image):
            partial = self.service.purge(item["id"], references())
        self.assertEqual(partial["state"], "partial")
        self.assertTrue(self.service.repository.snapshot_path(item["id"]).exists())
        self.assertEqual(self.service.purge(item["id"], references())["state"], "purged")
        self.assertFalse(self.service.repository.snapshot_path(item["id"]).exists())

    def test_move_then_ledger_failure_is_reconciled_without_second_copy(self):
        original = self.service.repository.update
        failed = [False]
        def update(operation_id, **values):
            if "assets" in values and any(asset["state"] == "moved" for asset in values["assets"]) and not failed[0]:
                failed[0] = True
                raise OSError("合成提交失败")
            return original(operation_id, **values)
        with patch.object(self.service.repository, "update", update):
            first = self.service.archive(self.payload)
        self.assertEqual(first["state"], "waiting")
        self.assertFalse(self.result.exists())
        item = self.service.settle(first["id"], self.payload["references"])
        self.assertEqual(item["state"], "archive_ready")
        self.assertEqual(len(list(self.service.repository.item_dir(item["id"]).glob("assets/*"))), 1)

    def test_index_failure_does_not_publish_archive_ready(self):
        self.service.clear_index = lambda task_id: (_ for _ in ()).throw(RuntimeError("合成索引失败"))
        first = self.service.archive(self.payload)
        self.assertEqual(first["state"], "waiting")
        self.service.clear_index = lambda task_id: None
        self.assertEqual(self.service.settle(first["id"], self.payload["references"])["state"], "archive_ready")

    def test_incomplete_current_references_refuse_purge(self):
        item = self.archive()
        result = self.service.purge(item["id"], {"complete": False, "revision": "x", "tasks": []})
        self.assertEqual(result["state"], "partial")
        self.assertTrue(self.service.repository.snapshot_path(item["id"]).exists())

    def test_capacity_permanent_requires_unchanged_snapshot(self):
        self.service.quota_bytes = 1
        item = self.service.archive(self.payload)
        changed = copy.deepcopy(self.payload)
        changed["task"]["markdown"][0]["content"] = "新编辑"
        with self.assertRaises(ValueError):
            self.service.permanent_capacity(item["id"], changed)
        ready = self.service.permanent_capacity(item["id"], self.payload)
        self.assertEqual(ready["state"], "archive_ready")
        self.assertEqual(self.service.remove_committed(item["id"], references())["state"], "purged")

    def test_capacity_can_be_cancelled_without_deleting_live_files(self):
        self.service.quota_bytes = 1
        item = self.service.archive(self.payload)
        self.assertEqual(self.service.cancel_capacity(item["id"])["state"], "restored")
        self.assertTrue(self.result.exists())
        self.assertFalse(self.service.repository.snapshot_path(item["id"]).exists())

    def test_multipart_media_does_not_move_other_parts_or_external_files(self):
        self.payload["task"]["formData"].update(platform="bilibili", video_url="https://www.bilibili.com/video/BVsynthetic/?p=2")
        self.payload["task"]["audioMeta"]["video_id"] = "BVsynthetic"
        folder = self.root / "backend/data"
        first = folder / "BVsynthetic.mp4"
        second = folder / "BVsynthetic_p2.mp4"
        first.write_bytes(b"part-one")
        second.write_bytes(b"part-two")
        self.archive()
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())

    def test_escaping_image_reference_stops_all_file_movement(self):
        self.payload["task"]["markdown"][0]["content"] = "![](/static/screenshots/../../outside.png)"
        item = self.service.archive(self.payload)
        self.assertEqual(item["state"], "waiting")
        self.assertEqual(item["error"], "path_denied")
        self.assertTrue(self.result.exists())

    def test_queue_restore_unfinished_is_paused_and_cannot_auto_claim(self):
        self.payload["task"]["status"] = "RUNNING"
        self.queue.enqueue_generation("note-a", {})
        job = self.queue.claim()
        lease = self.activity.try_acquire("合成生成")
        item = self.service.archive(self.payload)
        self.queue.finish(job["id"], "cancelled")
        lease.release()
        item = self.service.settle(item["id"], self.payload["references"])
        self.service.remove_committed(item["id"], references())
        self.service.restore(item["id"])
        self.service.restore_committed(item["id"])
        self.assertTrue(self.queue.task_snapshot("note-a")["task_paused"])
        self.assertEqual(self.queue.task_snapshot("note-a")["state"], "succeeded")
        self.assertIsNone(self.queue.claim())

    def test_disk_reserve_failure_is_before_any_snapshot_or_cancel(self):
        self.service.free_bytes = lambda: 1024 ** 3
        with self.assertRaises(ValueError):
            self.service.archive(self.payload)
        self.assertTrue(self.result.exists())
        self.assertEqual(self.service.repository.list(), [])

    def test_compaction_interruption_is_repaired_without_retaining_body_forever(self):
        item = self.archive()
        with patch.object(self.service.repository, "compact_payload", side_effect=OSError("合成失败")):
            self.service.purge(item["id"], references())
        # 清理异常必须可见，且快照尚保留；再次明确清理可完成。
        self.assertTrue(self.service.repository.snapshot_path(item["id"]).exists())
        self.assertEqual(self.service.item(item["id"])["state"], "compacting")
        self.assertEqual(self.service.purge(item["id"], references())["state"], "purged")

    def test_snapshot_unlinked_before_compaction_commit_can_resume(self):
        item = self.archive()
        original = self.service.repository.update
        failed = [False]
        def update(operation_id, **values):
            if values.get("snapshot_bytes") == 0 and not failed[0]:
                failed[0] = True
                raise OSError("合成提交中断")
            return original(operation_id, **values)
        with patch.object(self.service.repository, "update", update):
            interrupted = self.service.purge(item["id"], references())
        self.assertEqual(interrupted["state"], "compacting")
        self.assertFalse(self.service.repository.snapshot_path(item["id"]).exists())
        self.service.list()
        self.assertEqual(self.service.purge(item["id"], references())["state"], "purged")


if __name__ == "__main__":
    unittest.main()
