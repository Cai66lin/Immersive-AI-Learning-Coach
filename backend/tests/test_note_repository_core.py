"""统一权威、提交窗口、稳定修订及附属记录的合成回归。"""

import io
import sqlite3
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository


class CoreTests(RepositoryCase):
    def test_group_metadata_keeps_auto_identity_and_explicit_ungrouped_separate(self):
        self.note_run()
        self.repository.create_note(note_id="note-2")
        self.repository.save_groups([{"id": "auto:BV123", "name": "合成合集", "metadata": {"kind": "auto", "bv": "BV123", "fallbackName": "原合集"}}],
            [{"note_id": "note-1", "group_id": "auto:BV123", "position": 1, "automatic": 1},
             {"note_id": "note-2", "group_id": None, "position": 0, "automatic": 0}], expected_sequence=self.repository.info()["sequence"])
        saved = self.repository.list()
        self.assertEqual(saved["groups"][0]["metadata"]["kind"], "auto")
        self.assertEqual({row["note_id"]: row["automatic"] for row in saved["memberships"]}, {"note-1": 1, "note-2": 0})

    def test_note_run_and_revision_have_distinct_identities(self):
        self.note_run()
        saved = self.publish()
        self.assertNotEqual(saved["note_id"], saved["run_id"])
        self.assertNotIn(saved["revision_id"], (saved["note_id"], saved["run_id"]))
        value = self.repository.get("note-1")
        self.assertEqual(value["head"], saved["revision_id"])
        self.assertEqual(value["run"]["state"], "succeeded")

    def test_failed_regeneration_does_not_hide_previous_revision(self):
        self.note_run()
        first = self.publish()
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.repository.set_run_state("run-2", "failed")
        value = self.repository.get("note-1")
        self.assertEqual(value["head"], first["revision_id"])
        self.assertEqual(value["run"]["state"], "failed")
        self.assertEqual(value["revisions"][0]["payload"]["markdown"], "合成正文")

    def test_publish_receipt_is_idempotent_and_conflict_is_rejected(self):
        self.note_run()
        first = self.publish()
        self.assertEqual(first, self.publish())
        with self.assertRaisesRegex(RepositoryError, "idempotency_conflict"):
            self.publish(text="不同正文")
        self.assertEqual(len(self.repository.get("note-1")["revisions"]), 1)

    def test_before_commit_failure_does_not_publish_partial_note(self):
        self.note_run()
        resource = self.resource()
        def fault(point):
            if point == "publish_before_commit":
                raise OSError("合成提交失败")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.publish(resources=[resource])
        value = self.repository.get("note-1")
        self.assertIsNone(value["head"])
        self.assertEqual(value["revisions"], [])
        self.assertEqual(value["run"]["state"], "paused")
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])

    def test_after_commit_response_failure_reuses_saved_receipt(self):
        self.note_run()
        def fault(point):
            if point == "publish_after_commit":
                raise ConnectionError("合成响应中断")
        self.repository.fault = fault
        with self.assertRaises(ConnectionError):
            self.publish()
        reopened = NoteRepository(self.root)
        saved = reopened.publish("run-1", {"markdown": "合成正文"})
        self.assertTrue(saved["saved"])
        self.assertEqual(len(reopened.get("note-1")["revisions"]), 1)

    def test_prepared_and_published_resources_are_protected(self):
        self.note_run()
        resource = self.resource()
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.publish(resources=[resource])
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        with closing(self.repository.database.connect()) as connection:
            holders = connection.execute("SELECT owner_kind FROM note_resource_refs").fetchall()
        self.assertEqual([row[0] for row in holders], ["revision"])

    def test_missing_or_corrupt_ready_resource_stops_publication(self):
        self.note_run()
        resource = self.resource()
        with closing(self.repository.database.connect()) as connection:
            _, path = self.repository.resources.require(connection, resource["id"])
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(RepositoryError, "resource_missing|resource_integrity"):
            self.publish(resources=[resource])
        self.assertIsNone(self.repository.get("note-1")["head"])

    def test_resource_dedup_preserves_each_preparation(self):
        first, second = self.resource(), self.resource()
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["preparation_id"], second["preparation_id"])
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resources").fetchone()[0], 1)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resource_refs").fetchone()[0], 2)

    def test_disk_guard_does_not_create_saved_resource(self):
        self.repository.resources.free_bytes = lambda: 1
        with self.assertRaisesRegex(RepositoryError, "disk_space"):
            self.resource()
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resources").fetchone()[0], 0)

    def test_recorded_call_result_is_reused_without_new_request(self):
        self.note_run()
        call = self.repository.begin_call("run-1", "summary-0", "synthetic-request")
        self.repository.finish_call(call["id"], {"content": "已保存的合成结果"})
        resumed = self.repository.begin_call("run-1", "summary-0", "synthetic-request")
        self.assertEqual(resumed["state"], "saved")
        self.assertEqual(resumed["result"]["content"], "已保存的合成结果")

    def test_unresolved_call_intent_blocks_automatic_reissue(self):
        self.note_run()
        self.repository.begin_call("run-1", "summary-0", "synthetic-request")
        reopened = NoteRepository(self.root)
        with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
            reopened.begin_call("run-1", "summary-0", "synthetic-request")
        self.assertEqual(reopened.run("run-1")["state"], "paused")
        with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
            reopened.set_run_state("run-1", "running")

    def test_reading_compare_and_swap_and_message_identity(self):
        self.note_run()
        saved = self.publish()
        self.repository.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 5})
        with self.assertRaisesRegex(RepositoryError, "attachment_changed"):
            self.repository.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 6})
        message = {"role": "user", "content": "合成问题"}
        self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "message-1", message)
        self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "message-1", message)
        with self.assertRaisesRegex(RepositoryError, "message_conflict"):
            self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "message-1", {"content": "不同"})
        self.assertEqual(len(self.repository.attachments("note-1")["messages"]), 1)

    def test_credentials_cannot_enter_request_or_model_descriptor(self):
        self.repository.create_note(note_id="note-1")
        with self.assertRaisesRegex(RepositoryError, "credentials_not_allowed"):
            self.repository.start_run("note-1", {"api_key": "synthetic-not-a-key"})
        self.repository.start_run("note-1", {}, run_id="run-1")
        with self.assertRaisesRegex(RepositoryError, "credentials_not_allowed"):
            self.repository.publish("run-1", {"markdown": "正文", "model": {"api_key": "synthetic"}})

    def test_foreign_schema_does_not_get_silently_migrated(self):
        with closing(sqlite3.connect(self.repository.database.path)) as connection:
            connection.execute("PRAGMA user_version=99")
        with self.assertRaisesRegex(RepositoryError, "schema_not_supported"):
            NoteRepository(self.root)

    def test_file_path_cannot_be_supplied_as_identity(self):
        with self.assertRaisesRegex(RepositoryError, "invalid_identity"):
            self.repository.create_note(note_id="../outside")

    def test_run_stage_is_immutable_and_keeps_required_resource(self):
        self.note_run()
        resource = self.resource()
        saved = self.repository.save_stage("run-1", "transcript", {"text": "合成转写"}, resources=[resource])
        self.assertEqual(saved["stage"], "transcript")
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        with self.assertRaisesRegex(RepositoryError, "stage_conflict"):
            self.repository.save_stage("run-1", "transcript", {"text": "不同转写"})

    def test_groups_have_server_side_conflict_detection(self):
        self.note_run()
        sequence = self.repository.info()["sequence"]
        saved = self.repository.save_groups([{"id": "group-1", "name": "合成分组"}],
                                            [{"note_id": "note-1", "group_id": "group-1", "position": 0}],
                                            expected_sequence=sequence)
        self.assertTrue(saved["saved"])
        with self.assertRaisesRegex(RepositoryError, "groups_changed"):
            self.repository.save_groups([], [], expected_sequence=sequence)
