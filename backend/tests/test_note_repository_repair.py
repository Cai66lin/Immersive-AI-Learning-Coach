"""补图使用受管媒体及新修订，保存失败后复用已取得图片而非重做。"""

from pathlib import Path
from unittest.mock import Mock, patch

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run
from bilinote_runtime.note_repository.stages import StageLedger
from bilinote_runtime.note_repository.repair import prepare_repair
from bilinote_runtime.note_repository.archive import Archives


class RepairTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        duration_patch = patch("app.utils.video_helper.read_video_duration", return_value=10)
        self.duration_probe = duration_patch.start()
        self.addCleanup(duration_patch.stop)
        self.note_run()
        self.binding = bind_run(self.repository, "run-1")
        self.current = self.binding.__enter__()
        self.addCleanup(lambda: self.binding.__exit__(None, None, None))
        media = self.current.workspace / "synthetic.mp4"
        media.write_bytes(b"synthetic-video")
        StageLedger(self.current).run("media", lambda: {"video_path": str(media)}, artifacts=lambda: [(media, "postprocess")])
        self.original = self.repository.publish("run-1", {"markdown": "<missing>", "completion": {"status": "partial", "failed": 1,
            "items": [{"id": "image-1", "index": 0, "timestamp": 1, "token": "<missing>", "url": None, "reason": "合成缺图"}]}})
        def screenshot(video, output, *_):
            path = Path(output) / "synthetic.jpg"
            path.write_bytes(b"synthetic-image")
            return str(path)
        self.screenshot = Mock(side_effect=screenshot)

    def publish_repair(self, value):
        return self.repository.publish_repair("run-1", value["base_revision"], value["payload"],
            resources=value["resources"], operation_id=value["operation_id"])

    def test_repair_creates_immutable_revision_and_preserves_old_body_and_receipt(self):
        value = prepare_repair(self.current, self.screenshot)
        result = self.publish_repair(value)
        note = self.repository.get("note-1")
        self.assertEqual(len(note["revisions"]), 2)
        self.assertEqual(note["head"], result["revision_id"])
        self.assertEqual(next(row for row in note["revisions"] if row["id"] == self.original["revision_id"])["payload"]["markdown"], "<missing>")
        self.assertEqual(result, self.publish_repair(value))
        self.screenshot.assert_called_once()
        # 完成后原媒体可清理；完整资料仍可导出历史缺图版和当前补图版。
        self.assertEqual(len(self.repository.resources.collect(before=10 ** 20)), 1)
        self.assertEqual(Archives(self.repository).export()["state"], "completed")

    def test_before_commit_failure_reuses_prepared_image_without_second_screenshot(self):
        value = prepare_repair(self.current, self.screenshot)
        def fault(point):
            if point == "repair_before_commit":
                raise OSError("合成保存失败")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.publish_repair(value)
        self.assertEqual(self.repository.get("note-1")["head"], self.original["revision_id"])
        self.repository.fault = lambda _: None
        replay = prepare_repair(self.current, self.screenshot)
        self.publish_repair(replay)
        self.screenshot.assert_called_once()

    def test_media_damage_stops_without_retrieving_source_or_calling_screenshot(self):
        with self.repository.database.transaction() as connection:
            row = connection.execute("SELECT path FROM note_resources").fetchone()
        (self.root / row[0]).unlink()
        with self.assertRaisesRegex(RepositoryError, "resource_missing"):
            prepare_repair(self.current, self.screenshot)
        self.screenshot.assert_not_called()

    def test_screenshot_path_escape_is_not_downgraded_to_business_missing_image(self):
        outside = self.root / "outside.jpg"
        outside.write_bytes(b"not-owned-by-repair")
        with self.assertRaisesRegex(RepositoryError, "path_denied"):
            prepare_repair(self.current, lambda *_: str(outside))
        self.assertTrue(outside.exists())

    def test_out_of_range_is_preserved_without_screenshot_or_repeatable_repair(self):
        self.duration_probe.return_value = 0.5
        value = prepare_repair(self.current, self.screenshot)
        self.assertFalse(value["retryable"])
        self.assertEqual(value["failed"], 1)
        self.assertEqual(value["payload"]["completion"]["items"][0]["reason"], "screenshot_time_out_of_range")
        self.assertEqual(value["payload"]["markdown"], "<missing>")
        self.assertEqual(self.repository.get("note-1")["head"], self.original["revision_id"])
        self.screenshot.assert_not_called()
        receipt = self.publish_repair(value)
        replay = prepare_repair(self.current, self.screenshot)
        self.assertTrue(replay["unchanged"])
        self.assertFalse(replay["retryable"])
        self.assertEqual(self.repository.get("note-1")["head"], receipt["revision_id"])
        self.screenshot.assert_not_called()

    def test_unknown_duration_never_uses_source_metadata_or_exception_text(self):
        self.duration_probe.side_effect = ValueError("合成私有探测内容")
        value = prepare_repair(self.current, self.screenshot)
        self.assertFalse(value["retryable"])
        self.assertEqual(value["payload"]["completion"]["items"][0]["reason"], "screenshot_duration_unverified")
        self.screenshot.assert_not_called()
