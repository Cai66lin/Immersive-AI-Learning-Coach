"""合成阶段资源的共同提交、恢复及损坏停止，不用旧目录补缺项。"""

import io
import base64
from contextlib import closing
from unittest.mock import Mock

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run
from bilinote_runtime.note_repository.stages import StageLedger


class StageTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.note_run()

    def test_saved_stage_recovers_managed_file_without_rerunning_callback(self):
        with bind_run(self.repository, "run-1") as binding:
            path = binding.workspace / "synthetic.mp4"
            path.write_bytes(b"synthetic-media")
            ledger = StageLedger(binding)
            callback = Mock(return_value={"file_path": str(path), "segment": ["仅合成"]})
            first = ledger.run("media", callback, artifacts=lambda: [(path, "summary")])
            self.assertEqual(first["file_path"], str(path))
            path.unlink()
            recovered = ledger.run("media", callback)
            self.assertEqual(callback.call_count, 1)
            self.assertTrue(recovered["file_path"].startswith(str(binding.workspace)))
            with open(recovered["file_path"], "rb") as source:
                self.assertEqual(source.read(), b"synthetic-media")
            self.assertNotIn(str(path), str(self.repository.stages("run-1")))

    def test_declared_resource_damage_stops_instead_of_recreating_stage(self):
        with bind_run(self.repository, "run-1") as binding:
            path = binding.workspace / "media.mp3"
            path.write_bytes(b"synthetic")
            callback = Mock(return_value={"path": str(path)})
            ledger = StageLedger(binding)
            ledger.run("media", callback, lambda: [path])
            with closing(self.repository.database.connect()) as connection:
                row = connection.execute("SELECT path FROM note_resources").fetchone()
            (self.root / row[0]).write_bytes(b"tampered!")
            with self.assertRaisesRegex(RepositoryError, "resource_integrity"):
                ledger.run("media", callback)
            self.assertEqual(callback.call_count, 1)

    def test_resource_registration_already_has_run_owner_before_stage_commit(self):
        with bind_run(self.repository, "run-1") as binding:
            prepared = self.repository.resources.put(io.BytesIO(b"synthetic"), owner=("run", "run-1"))
            self.assertNotIn("preparation_id", prepared)
            self.assertFalse(self.repository.resources.collect(before=10 ** 20))
            with closing(self.repository.database.connect()) as connection:
                self.assertEqual(connection.execute("SELECT owner_kind FROM note_resource_refs").fetchone()[0], "run")

    def test_stage_save_failure_never_claims_completion_and_retains_resource_for_review(self):
        with bind_run(self.repository, "run-1") as binding:
            path = binding.workspace / "media.mp3"
            path.write_bytes(b"synthetic")
            def fault(point):
                if point == "stage_before_commit":
                    raise OSError("合成保存故障")
            self.repository.fault = fault
            with self.assertRaises(OSError):
                StageLedger(binding).run("media", lambda: {"path": str(path)}, lambda: [path])
            self.assertFalse(self.repository.stages("run-1"))
            self.assertFalse(self.repository.resources.collect(before=10 ** 20))

    def test_multimodal_base64_is_not_embedded_in_persistent_stage_or_zip_records(self):
        uri = "data:image/jpeg;base64," + base64.b64encode(b"synthetic-frame" * 50).decode("ascii")
        with bind_run(self.repository, "run-1") as binding:
            callback = Mock(return_value={"video_img_urls": [uri]})
            ledger = StageLedger(binding)
            ledger.run("media", callback)
            stored = str(self.repository.stages("run-1"))
            self.assertNotIn(uri, stored)
            self.assertIn("$data_resource", stored)
            self.assertEqual(ledger.run("media", callback)["video_img_urls"], [uri])
            self.assertEqual(callback.call_count, 1)

    def test_authentication_metadata_is_not_saved_but_technical_text_is_unchanged(self):
        with bind_run(self.repository, "run-1") as binding:
            value = {"raw_info": {"title": "合成", "http_headers": {"Cookie": "synthetic-cookie"}},
                     "content": "api_key是这篇笔记的技术示例，不改正文"}
            StageLedger(binding).run("media", lambda: value)
            stored = str(self.repository.stages("run-1"))
            self.assertNotIn("synthetic-cookie", stored)
            self.assertIn(value["content"], stored)
