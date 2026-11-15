"""整批预检／发布、冲突保留及收费不确定恢复的合成回归。"""

import io
import zipfile
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.importer import Imports
from bilinote_runtime.note_repository.operations import Operations
from bilinote_runtime.note_repository.contracts import strict_json


class ImportTests(RepositoryCase):
    def test_duplicate_json_fields_and_nonfinite_values_are_protocol_errors(self):
        for value in ('{"id":"one","id":"two"}', '{"value":NaN}', '{"value":Infinity}'):
            with self.assertRaisesRegex(RepositoryError, 'invalid_json'):
                strict_json(value)

    def prepare(self):
        self.note_run()
        resource = self.resource()
        saved = self.publish(resources=[resource])
        self.repository.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 5})
        self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "message-1",
                                       {"role": "user", "content": "合成问答"})
        self.destination = NoteRepository(self.root / "destination", free_bytes=lambda: 20 * 1024 ** 3)
        self.imports = Imports(self.destination)
        return saved

    def preflight(self, operation_id="import-1"):
        operation = Archives(self.repository).export()
        path = Archives(self.repository).artifact(operation["id"])
        created = self.imports.create(operation_id)
        with path.open("rb") as stream:
            self.imports.upload(created["id"], stream)
        return self.imports.preflight(created["id"])

    def test_roundtrip_keeps_versions_reading_chat_and_resource(self):
        saved = self.prepare()
        prepared = self.preflight()
        self.assertEqual(self.destination.list()["notes"], [])
        completed = self.imports.publish(prepared["id"])
        self.assertEqual(completed["result"]["tasks_resumed"], 0)
        value = self.destination.get("note-1")
        self.assertEqual(value["head"], saved["revision_id"])
        self.assertEqual(value["revisions"][0]["payload"]["markdown"], "合成正文")
        attached = self.destination.attachments("note-1")
        self.assertEqual(attached["reading"][0]["value"], {"offset": 5})
        self.assertEqual(attached["messages"][0]["payload"]["content"], "合成问答")

    def test_publish_failure_leaves_no_half_batch(self):
        self.prepare()
        self.repository.create_note(note_id="note-2")
        prepared = self.preflight()
        def fault(point):
            if point == "import_before_commit":
                raise OSError("合成发布失败")
        self.destination.fault = fault
        with self.assertRaises(OSError):
            self.imports.publish(prepared["id"])
        self.assertEqual(self.destination.list()["notes"], [])
        self.assertEqual(Operations(self.destination).get(prepared["id"])["state"], "failed")

    def test_after_commit_disconnect_reuses_receipt_without_duplicate(self):
        self.prepare()
        prepared = self.preflight()
        def fault(point):
            if point == "import_after_commit":
                raise ConnectionError("合成响应中断")
        self.destination.fault = fault
        with self.assertRaises(ConnectionError):
            self.imports.publish(prepared["id"])
        self.destination.fault = lambda point: None
        completed = self.imports.publish(prepared["id"])
        self.assertEqual(completed["state"], "completed")
        self.assertEqual(len(self.destination.get("note-1")["revisions"]), 1)

    def test_imported_unfinished_run_is_paused_and_uncertainty_is_not_cleared(self):
        self.prepare()
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.repository.begin_call("run-2", "summary-0", "synthetic-request")
        prepared = self.preflight()
        self.imports.publish(prepared["id"])
        run = self.destination.run("run-2")
        self.assertEqual(run["state"], "paused")
        self.assertEqual(run["uncertain"], 1)
        with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
            self.destination.set_run_state("run-2", "running")

    def test_new_branch_does_not_replace_local_head(self):
        self.prepare()
        self.imports.publish(self.preflight()["id"])
        self.destination.start_run("note-1", {}, run_id="local-run")
        local = self.destination.publish("local-run", {"markdown": "本地当前正文"})
        self.repository.start_run("note-1", {}, run_id="source-run")
        self.repository.publish("source-run", {"markdown": "另一条来源分支"})
        prepared = self.preflight("import-2")
        self.assertFalse(any(row["blocking"] for row in prepared["progress"]["conflicts"]))
        self.imports.publish(prepared["id"])
        value = self.destination.get("note-1")
        self.assertEqual(value["head"], local["revision_id"])
        self.assertEqual(len(value["revisions"]), 3)
        self.assertEqual(self.destination.run("source-run")["source_generation"], 2)

    def test_reading_conflict_keeps_local_and_persists_incoming_difference(self):
        saved = self.prepare()
        self.imports.publish(self.preflight()["id"])
        self.destination.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 9}, expected_version=1)
        prepared = self.preflight("import-2")
        self.imports.publish(prepared["id"])
        self.assertEqual(self.destination.attachments("note-1")["reading"][0]["value"], {"offset": 9})
        with closing(self.destination.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_import_differences WHERE operation_id=? AND family='reading'",
                                                (prepared["id"],)).fetchone()[0], 1)

    def test_explicit_incoming_reading_choice_is_not_silent_overwrite(self):
        saved = self.prepare()
        self.imports.publish(self.preflight()["id"])
        self.destination.put_attachment("reading", "note-1", saved["revision_id"], "markdown", {"offset": 9}, expected_version=1)
        prepared = self.preflight("import-2")
        conflict = next(row for row in prepared["progress"]["conflicts"] if row["family"] == "reading")
        self.imports.publish(prepared["id"], decisions={conflict["key"]: "incoming"})
        self.assertEqual(self.destination.attachments("note-1")["reading"][0]["value"], {"offset": 5})

    def test_changed_local_state_requires_new_preflight(self):
        self.prepare()
        prepared = self.preflight()
        self.destination.create_note(note_id="new-local-note")
        with self.assertRaisesRegex(RepositoryError, "preflight_changed"):
            self.imports.publish(prepared["id"])
        self.assertEqual([row["id"] for row in self.destination.list()["notes"]], ["new-local-note"])

    def test_archive_path_escape_is_rejected_without_extraction(self):
        self.prepare()
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            archive.writestr("../outside", "禁止越界")
        payload.seek(0)
        created = self.imports.create()
        self.imports.upload(created["id"], payload)
        with self.assertRaisesRegex(RepositoryError, "archive_path_denied"):
            self.imports.preflight(created["id"])
        self.assertEqual(self.destination.list()["notes"], [])
        self.assertFalse((self.root / "outside").exists())

    def test_duplicate_operation_does_not_reimport_and_different_decision_is_rejected(self):
        self.prepare()
        prepared = self.preflight()
        first = self.imports.publish(prepared["id"])
        self.assertEqual(first["result"], self.imports.publish(prepared["id"])["result"])
        with self.assertRaisesRegex(RepositoryError, "idempotency_conflict"):
            self.imports.publish(prepared["id"], decisions={"changed": "incoming"})

    def test_cancel_prepared_import_keeps_history_empty_and_releases_resource_pin(self):
        self.prepare()
        prepared = self.preflight()
        Operations(self.destination).cancel(prepared["id"])
        with self.assertRaisesRegex(RepositoryError, "operation_not_ready"):
            self.imports.publish(prepared["id"])
        self.assertEqual(self.destination.list()["notes"], [])
        self.assertEqual(len(self.destination.resources.collect(before=10 ** 20)), 1)

    def test_completed_import_intermediates_can_trim_but_receipt_and_export_remain(self):
        from bilinote_runtime.note_repository.archive import operation_path
        self.prepare()
        prepared = self.preflight()
        self.imports.publish(prepared['id'])
        input_file = operation_path(self.destination, prepared['id'], 'input.zip')
        self.assertTrue(input_file.exists())
        archives = Archives(self.destination)
        exported = archives.export(operation_id='local-export')
        result = archives.trim_intermediates()
        self.assertGreater(result['temporary_file_bytes_deleted'], 0)
        self.assertFalse(input_file.exists())
        self.assertTrue(archives.artifact(exported['id']).exists())
        self.assertEqual(self.imports.publish(prepared['id'])['state'], 'completed')
        self.assertFalse(archives.trim_intermediates()['temporary_file_bytes_deleted'])
