"""受管资源的完整性、持有关系和删除中断核对。"""

import io
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError


class AssetTests(RepositoryCase):
    def test_active_stream_pin_protects_resource_after_note_owner_is_removed(self):
        value = self.resource()
        reader_id, _, path = self.repository.resources.pin_read(value["id"])
        with self.repository.database.transaction() as connection:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='prepared'")
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.assertTrue(path.exists())
        self.repository.resources.release_read(reader_id)
        removed = self.repository.resources.collect(before=10 ** 20)
        self.assertEqual(removed[0]["physical_bytes_released"], len(b"synthetic-resource"))

    def test_wrong_declared_digest_is_not_registered(self):
        with self.assertRaisesRegex(RepositoryError, "resource_integrity"):
            self.repository.resources.put(io.BytesIO(b"synthetic"), expected_hash="0" * 64)
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resources").fetchone()[0], 0)

    def test_wrong_declared_size_stops_without_publication(self):
        with self.assertRaisesRegex(RepositoryError, "resource_size_mismatch"):
            self.repository.resources.put(io.BytesIO(b"synthetic"), expected_size=1)

    def test_shared_resource_is_not_collected_after_one_holder_is_removed(self):
        self.note_run()
        resource = self.resource()
        self.publish(resources=[resource])
        self.repository.create_note(note_id="note-2")
        self.repository.start_run("note-2", {}, run_id="run-2")
        self.repository.publish("run-2", {"markdown": "另一篇"}, resources=[resource["id"]])
        with self.repository.database.transaction() as connection:
            first = connection.execute("SELECT id FROM note_revisions WHERE note_id='note-1'").fetchone()[0]
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (first,))
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])

    def test_gc_after_unlink_failure_has_durable_recovery_marker(self):
        resource = self.resource()
        with self.repository.database.transaction() as connection:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='prepared' AND owner_id=?",
                               (resource["preparation_id"],))
        def fault(point):
            if point == "resource_unlinked":
                raise OSError("合成删除后中断")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.repository.resources.collect(before=10 ** 20)
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT state FROM note_resources").fetchone()[0], "deleting")
        self.repository.fault = lambda point: None
        removed = self.repository.resources.collect(before=10 ** 20)
        self.assertEqual(len(removed), 1)
        self.assertEqual(removed[0]["id"], resource["id"])

    def test_unregistered_disk_file_is_not_guessed_as_garbage(self):
        unregistered = self.root / "objects" / "unknown"
        unregistered.parent.mkdir(parents=True, exist_ok=True)
        unregistered.write_bytes(b"unknown-owner")
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.assertTrue(unregistered.exists())

    def test_partial_business_result_is_not_a_missing_ready_resource(self):
        self.note_run()
        saved = self.repository.publish("run-1", {"markdown": "可读正文", "completion": {
            "status": "partial", "items": [{"id": "image-1", "state": "not_generated", "reason": "synthetic_failure"}]}})
        self.assertTrue(saved["saved"])
        self.assertEqual(self.repository.get("note-1")["revisions"][0]["payload"]["completion"]["status"], "partial")
