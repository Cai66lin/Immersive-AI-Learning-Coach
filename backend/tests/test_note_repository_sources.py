"""课程来源边界冻结权威修订，图片持有不依赖浏览器或笔记是否仍在活动历史。"""

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.sources import freeze_notes
from bilinote_runtime.note_repository.trash import Trash


class SourceTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.note_run()
        self.resource_value = self.resource()
        self.revision = self.publish(resources=[self.resource_value])["revision_id"]

    def test_freeze_accepts_only_note_and_exact_revision_not_browser_body(self):
        selected = [{"task_id": "note-1", "version": self.revision}]
        result = freeze_notes(self.repository, selected)
        self.assertEqual(result[0]["content"], "合成正文")
        self.assertEqual(result[0]["version"], self.revision)
        with self.assertRaisesRegex(RepositoryError, "source_fields_invalid"):
            freeze_notes(self.repository, [{**selected[0], "content": "浏览器试图覆盖正文"}])

    def test_failed_regeneration_does_not_hide_old_published_source(self):
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.repository.set_run_state("run-2", "failed")
        self.assertEqual(freeze_notes(self.repository, [{"task_id": "note-1", "version": self.revision}])[0]["version"], self.revision)

    def test_changed_head_or_missing_source_resource_stops_complete_selection(self):
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.publish(run_id="run-2", text="新合成修订")
        with self.assertRaisesRegex(RepositoryError, "source_revision_changed"):
            freeze_notes(self.repository, [{"task_id": "note-1", "version": self.revision}])

    def test_frozen_source_resource_survives_note_purge(self):
        freeze_notes(self.repository, [{"task_id": "note-1", "version": self.revision}])
        trash = Trash(self.repository)
        trash.archive("note-1", item_id="trash-1")
        trash.purge("trash-1", operation_id="purge-1", confirmed=True)
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])

    def test_invalid_later_selection_rolls_back_earlier_source_pins(self):
        with self.assertRaises(RepositoryError):
            freeze_notes(self.repository, [{"task_id": "note-1", "version": self.revision}, {"task_id": "missing", "version": "missing-revision"}])
        with self.repository.database.transaction() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resource_refs WHERE owner_kind='source'").fetchone()[0], 0)
