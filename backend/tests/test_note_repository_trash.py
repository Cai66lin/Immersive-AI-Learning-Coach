"""统一仓库回收、等待、容量确认、恢复及共享资源保护。"""

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.snapshots import Snapshots
from bilinote_runtime.note_repository.trash import Trash
import threading


class TrashTests(RepositoryCase):
    def prepare(self):
        self.note_run()
        resource = self.resource()
        saved = self.publish(resources=[resource])
        self.trash = Trash(self.repository)
        return saved, resource

    def test_archive_is_atomic_and_restore_keeps_reading(self):
        saved, _ = self.prepare()
        self.repository.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 5})
        item = self.trash.archive("note-1", item_id="trash-1")
        self.assertEqual(item["state"], "archived")
        self.assertEqual(self.repository.list()["notes"], [])
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.trash.restore("trash-1")
        self.assertEqual(self.repository.get("note-1")["head"], saved["revision_id"])
        self.assertEqual(self.repository.attachments("note-1")["reading"][0]["value"], {"offset": 5})

    def test_active_generation_waits_and_late_user_writes_are_blocked(self):
        saved, _ = self.prepare()
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.repository.set_run_state("run-2", "running")
        item = self.trash.archive("note-1", item_id="trash-1")
        self.assertEqual(item["state"], "waiting")
        self.assertEqual(self.repository.run("run-2")["state"], "pausing")
        with self.assertRaisesRegex(RepositoryError, "note_recycling"):
            self.repository.put_attachment("drafts", "note-1", saved["revision_id"], "chat", "迟到草稿")
        self.repository.set_run_state("run-2", "paused")
        self.assertEqual(self.trash.archive("note-1", item_id="trash-1")["state"], "archived")
        self.trash.restore("trash-1")
        self.assertEqual(self.repository.run("run-2")["state"], "paused")

    def test_capacity_does_not_hide_note_without_confirmation(self):
        self.prepare()
        self.trash.quota_bytes = 1
        item = self.trash.archive("note-1", item_id="trash-1")
        self.assertEqual(item["state"], "capacity")
        self.assertEqual(len(self.repository.list()["notes"]), 1)
        self.assertEqual(self.trash.archive("note-1", item_id="trash-1", confirm_capacity=True)["state"], "archived")

    def test_before_commit_failure_does_not_remove_history(self):
        self.prepare()
        def fault(point):
            if point == "trash_before_commit":
                raise OSError("合成回收保存失败")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.trash.archive("note-1", item_id="trash-1")
        self.assertEqual(len(self.repository.list()["notes"]), 1)
        self.assertEqual(self.trash.list()["items"], [])

    def test_missing_original_group_requires_explicit_target(self):
        self.prepare()
        self.repository.save_groups([{"id": "group-1", "name": "原组"}],
            [{"note_id": "note-1", "group_id": "group-1", "position": 0}], expected_sequence=self.repository.info()["sequence"])
        self.trash.archive("note-1", item_id="trash-1")
        self.repository.save_groups([], [], expected_sequence=self.repository.info()["sequence"])
        with self.assertRaisesRegex(RepositoryError, "restore_group_required"):
            self.trash.restore("trash-1")
        self.assertEqual(self.trash.restore("trash-1", group_confirmed=True)["state"], "restored")

    def test_explicit_purge_keeps_snapshot_resource_until_export_finishes(self):
        self.prepare()
        Snapshots(self.repository).capture(operation_id="snapshot-1")
        self.trash.archive("note-1", item_id="trash-1")
        purged = self.trash.purge("trash-1", operation_id="purge-1", confirmed=True)
        self.assertEqual(purged["physical_bytes_released"], 0)
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        completed = Archives(self.repository).build("snapshot-1")
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(len(self.repository.resources.collect(before=10 ** 20)), 1)
        self.assertEqual(self.trash.purge("trash-1", operation_id="purge-1", confirmed=True), purged)

    def test_removed_note_is_visible_to_incremental_cache_as_tombstone(self):
        self.prepare()
        sequence = self.repository.info()["sequence"]
        self.trash.archive("note-1", item_id="trash-1")
        value = self.repository.list(after=sequence)
        self.assertEqual(value["removed"][0]["state"], "trashed")
        sequence = self.repository.info()["sequence"]
        self.trash.purge("trash-1", operation_id="purge-1", confirmed=True)
        self.assertEqual(self.repository.list(after=sequence)["removed"][0]["state"], "purged")

    def test_partial_group_snapshot_cannot_drop_unloaded_note_assignment(self):
        self.prepare()
        self.repository.create_note(note_id="note-2")
        with self.assertRaisesRegex(RepositoryError, "groups_incomplete"):
            self.repository.save_groups([], [{"note_id": "note-1", "group_id": None, "position": 0}],
                                        expected_sequence=self.repository.info()["sequence"])

    def test_initial_archive_requires_exact_head_and_generation(self):
        saved, _ = self.prepare()
        with self.assertRaisesRegex(RepositoryError, "note_identity_changed"):
            self.trash.archive("note-1", item_id="trash-1", check_identity=True,
                               expected_head=saved["revision_id"], expected_generation=2)
        self.assertFalse(self.trash.list()["items"])
        self.assertEqual(Archives(self.repository).export()['state'], 'completed')

    def test_waiting_chat_lease_can_save_answer_but_blocks_new_activity(self):
        saved, _ = self.prepare()
        with self.repository.activities.operation("note-1"):
            self.assertEqual(self.trash.archive("note-1", item_id="trash-1")["state"], "waiting")
            errors = []
            def late():
                try:
                    with self.repository.activities.operation("note-1"):
                        errors.append("错误放行")
                except RepositoryError as error:
                    errors.append(error.code)
            thread = threading.Thread(target=late)
            thread.start()
            thread.join(5)
            self.assertEqual(errors, ["note_recycling"])
            self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "answer-1",
                                           {"role": "assistant", "content": "已发活动的合成结果"})
            self.assertEqual(self.trash.maintain()["items"][0]["state"], "waiting")
        self.assertEqual(self.trash.maintain()["items"][0]["state"], "archived")
        self.trash.restore("trash-1")
        self.assertEqual(len(self.repository.attachments("note-1")["messages"]), 1)

    def test_capacity_cancel_preserves_history_and_does_not_resume_generation(self):
        self.note_run()
        self.repository.set_run_state("run-1", "queued")
        self.trash = Trash(self.repository, quota_bytes=-1)
        self.assertEqual(self.trash.archive("note-1", item_id="trash-1")["state"], "capacity")
        self.assertEqual(self.trash.capacity("trash-1")["state"], "cancelled")
        self.assertEqual(self.repository.run("run-1")["state"], "paused")
        self.assertEqual(len(self.repository.list()["notes"]), 1)
        self.assertFalse(self.trash.list()["items"])

    def test_permanent_capacity_choice_is_one_transaction_and_idempotent(self):
        self.prepare()
        self.trash.quota_bytes = 1
        self.trash.archive("note-1", item_id="trash-1")
        def fault(point):
            if point == "purge_before_commit":
                raise OSError("合成永久清理保存失败")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.trash.capacity("trash-1", permanent=True, operation_id="permanent-1")
        self.assertEqual(self.trash.item("trash-1")["state"], "capacity")
        self.assertEqual(len(self.repository.list()["notes"]), 1)
        self.repository.fault = lambda _: None
        result = self.trash.capacity("trash-1", permanent=True, operation_id="permanent-1")
        self.assertTrue(result["purged"])
        self.assertEqual(result, self.trash.capacity("trash-1", permanent=True, operation_id="permanent-1"))

    def test_activity_period_maintenance_purges_only_expired_archived_items(self):
        self.prepare()
        now = self.repository.clock()
        self.trash.archive("note-1", item_id="trash-1")
        self.assertEqual(len(self.trash.maintain()["items"]), 1)
        self.repository.clock = lambda: now + 31 * 86400
        maintained = self.trash.maintain()
        self.assertFalse(maintained["items"])
        self.assertGreater(maintained["physical_bytes_released"], 0)
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
