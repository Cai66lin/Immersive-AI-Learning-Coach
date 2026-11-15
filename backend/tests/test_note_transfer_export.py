"""快照资源保护、两档ZIP64资料包与操作收据。"""

import json
import struct
import zipfile
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.operations import Operations, OperationCancelled
from bilinote_runtime.note_repository.package_reader import PackageReader
from bilinote_runtime.note_repository.snapshots import Snapshots


class ExportTests(RepositoryCase):
    def test_download_pin_blocks_artifact_cleanup_until_stream_finishes(self):
        self.note_run()
        self.publish()
        archives = Archives(self.repository)
        value = archives.export()
        path = archives.pin_read(value["id"])
        with self.assertRaisesRegex(RepositoryError, "artifact_in_use"):
            archives.cleanup(value["id"])
        self.assertTrue(path.exists())
        archives.release_read(value["id"])
        self.assertGreater(archives.cleanup(value["id"])["removed_bytes"], 0)
    def prepare(self):
        self.note_run()
        resource = self.resource()
        saved = self.publish(resources=[resource])
        self.repository.append_message("note-1", saved["revision_id"], "conversation-1", "message-1",
                                       {"role": "user", "content": "私人合成问题"})
        return saved, resource

    def test_complete_archive_contains_history_resources_and_chat(self):
        self.prepare()
        operation = Archives(self.repository).export(operation_id="export-1")
        path = Archives(self.repository).artifact(operation["id"])
        with PackageReader(path) as package:
            rows = list(package.records())
            package.verify_resources()
            self.assertEqual(package.manifest["profile"], "complete")
        self.assertIn("messages", [family for family, row in rows])
        self.assertIn("calls", package.manifest["counts"])
        with zipfile.ZipFile(path) as archive:
            self.assertTrue(any(name.startswith("resources/") for name in archive.namelist()))
            self.assertNotIn(b"base64", archive.read("records.jsonl"))
            with path.open("rb") as raw:
                raw.seek(archive.getinfo("records.jsonl").header_offset + 4)
                self.assertEqual(struct.unpack("<H", raw.read(2))[0], 45)

    def test_results_profile_does_not_include_chat_drafts_or_runs(self):
        self.prepare()
        operation = Archives(self.repository).export(profile="results")
        with PackageReader(Archives(self.repository).artifact(operation["id"])) as package:
            rows = list(package.records())
        self.assertFalse(set(family for family, row in rows) & {"runs", "stages", "calls", "messages", "drafts"})
        revision = next(row for family, row in rows if family == "revisions")
        self.assertIsNone(revision["run_id"])

    def test_snapshot_does_not_mix_later_revision(self):
        first, _ = self.prepare()
        snapshot = Snapshots(self.repository).capture(operation_id="snapshot-1")
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.repository.publish("run-2", {"markdown": "快照之后的新正文"})
        operation = Archives(self.repository).build(snapshot["id"])
        with PackageReader(Archives(self.repository).artifact(operation["id"])) as package:
            rows = list(package.records())
        note = next(row for family, row in rows if family == "notes")
        self.assertEqual(note["head"], first["revision_id"])
        self.assertEqual(sum(family == "revisions" for family, row in rows), 1)

    def test_snapshot_pins_resource_independently_from_live_note(self):
        _, resource = self.prepare()
        Snapshots(self.repository).capture(operation_id="snapshot-1")
        with self.repository.database.transaction() as connection:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='revision'")
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        operations = Operations(self.repository)
        operations.cancel("snapshot-1")
        self.assertEqual(len(self.repository.resources.collect(before=10 ** 20)), 1)

    def test_completed_operation_is_idempotent(self):
        self.prepare()
        first = Archives(self.repository).export(operation_id="export-1")
        second = Archives(self.repository).export(operation_id="export-1")
        self.assertEqual(first["result"], second["result"])
        self.assertEqual(Operations(self.repository).cancel("export-1")["state"], "completed")

    def test_cancel_before_build_does_not_publish_artifact(self):
        self.prepare()
        Snapshots(self.repository).capture(operation_id="export-1")
        Operations(self.repository).cancel("export-1")
        with self.assertRaises(OperationCancelled):
            Archives(self.repository).build("export-1")
        with self.assertRaisesRegex(RepositoryError, "artifact_not_ready"):
            Archives(self.repository).artifact("export-1")

    def test_explicit_artifact_cleanup_keeps_receipt(self):
        self.prepare()
        operation = Archives(self.repository).export(operation_id="export-1")
        result = Archives(self.repository).cleanup(operation["id"])
        self.assertGreater(result["removed_bytes"], 0)
        self.assertEqual(Operations(self.repository).get("export-1")["state"], "completed")
        with self.assertRaisesRegex(RepositoryError, "artifact_cleaned"):
            Archives(self.repository).artifact("export-1")

    def test_corrupt_required_resource_is_not_treated_as_business_gap(self):
        _, resource = self.prepare()
        with closing(self.repository.database.connect()) as connection:
            _, path = self.repository.resources.require(connection, resource["id"])
        path.unlink()
        with self.assertRaisesRegex(RepositoryError, "resource_missing"):
            Archives(self.repository).export(operation_id="export-1")
        self.assertEqual(Operations(self.repository).get("export-1")["state"], "failed")

    def test_unselected_note_does_not_enter_selection_package(self):
        self.prepare()
        self.repository.create_note(note_id="note-2")
        self.repository.start_run("note-2", {}, run_id="run-2")
        self.repository.publish("run-2", {"markdown": "未选笔记"})
        operation = Archives(self.repository).export(note_ids=["note-1"])
        with PackageReader(Archives(self.repository).artifact(operation["id"])) as package:
            rows = list(package.records())
        self.assertEqual([row["id"] for family, row in rows if family == "notes"], ["note-1"])
