"""规范化来源、v2和删除标记仅在显式合成根中验证。"""

import io
import json
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.contracts import PACKAGE_FORMAT, PACKAGE_FORMAT_V2, canonical, digest
from bilinote_runtime.note_repository.importer import Imports
from bilinote_runtime.note_repository.package_reader import PackageReader
from bilinote_runtime.note_repository.provenance import Provenance, source_note_id
from bilinote_runtime.note_repository.repository import NoteRepository
from bilinote_runtime.note_repository.trash import Trash
from bilinote_runtime.note_repository.database import SCHEMA
from bilinote_runtime.note_repository.schema_upgrade import upgrade_schema


class SourceProvenanceTests(RepositoryCase):
    def test_preview_checks_source_digest_and_never_exposes_full_details(self):
        note_id = self.origin()
        details = {'form': {'video_url': 'https://www.bilibili.com/video/BVsynthetic?p=10',
                            'platform': 'bilibili', 'extras': '仅合成备注'},
                   'transcript': {'full_text': '仅合成转写'}}
        with self.repository.database.transaction() as connection:
            connection.execute('INSERT INTO note_source_details VALUES(?,?,?,?,?)',
                               ('synthetic-source', 'synthetic-task', 'snapshot-1', canonical(details), digest(details)))
            self.assertEqual(Provenance(self.repository).form_preview(connection, note_id),
                             {key: details['form'][key] for key in ('video_url', 'platform')})
            connection.execute("UPDATE note_source_details SET digest='invalid'")
        with self.assertRaisesRegex(RepositoryError, 'source_provenance_integrity'):
            self.repository.list()

    @staticmethod
    def publish_import(imports, operation_id):
        token = imports.operations.get(operation_id)["progress"].get("confirmation_token")
        return imports.publish(operation_id, confirmation_token=token)

    def origin(self):
        note_id = source_note_id("synthetic-source", "synthetic-task")
        self.repository.create_note(note_id=note_id)
        payload = {"source_status": "PENDING", "source_generation": 0, "title": "合成旧来源", "resume_reason": "evidence_unavailable"}
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO note_provenance VALUES(?,?,?,?,?,?,?)", (
                "synthetic-source", "synthetic-task", note_id, "snapshot-1", 1, canonical(payload), digest(payload)))
        return note_id

    def roundtrip(self, *, source=None):
        archive = Archives(source or self.repository)
        operation = archive.export()
        data = archive.artifact(operation["id"]).read_bytes()
        target = NoteRepository(self.root / "target", free_bytes=lambda: 20 * 1024 ** 3)
        imports = Imports(target)
        imported = imports.create()
        imports.upload(imported["id"], io.BytesIO(data))
        imports.preflight(imported["id"])
        return target, imports, imported["id"], data

    def test_native_export_remains_strict_v1(self):
        self.note_run()
        self.publish()
        operation = Archives(self.repository).export()
        with PackageReader(Archives(self.repository).artifact(operation["id"])) as package:
            self.assertEqual(PACKAGE_FORMAT, package.manifest["format"])
            self.assertNotIn("provenance", package.manifest["counts"])
            list(package.records())

    def test_no_body_source_roundtrip_has_no_invented_run(self):
        note_id = self.origin()
        target, imports, operation_id, data = self.roundtrip()
        self.assertIn(PACKAGE_FORMAT_V2.encode("ascii"), data)
        self.publish_import(imports, operation_id)
        self.assertIsNone(target.get(note_id)["head"])
        self.assertIsNone(target.get(note_id)["run"])
        with closing(target.database.connect()) as connection:
            self.assertEqual("PENDING", Provenance(target).view(connection, note_id)["payload"]["source_status"])

    def test_forged_origin_identity_blocks_complete_export(self):
        self.origin()
        with self.repository.database.transaction() as connection:
            connection.execute("UPDATE note_provenance SET task_id='another-task'")
        with self.assertRaises(RepositoryError):
            Archives(self.repository).export()

    def test_source_observation_same_identity_different_content_conflicts(self):
        note_id = self.origin()
        target, imports, operation_id, unused = self.roundtrip()
        self.publish_import(imports, operation_id)
        with self.repository.database.transaction() as connection:
            payload = {"source_status": "PAUSED", "source_generation": 0, "title": "合成旧来源", "resume_reason": "evidence_unavailable"}
            connection.execute("UPDATE note_provenance SET payload=?,digest=?", (canonical(payload), digest(payload)))
        archive = Archives(self.repository)
        operation = archive.export()
        next_import = imports.create()
        imports.upload(next_import["id"], io.BytesIO(archive.artifact(operation["id"]).read_bytes()))
        checked = imports.preflight(next_import["id"])
        self.assertTrue(any(row["blocking"] for row in checked["progress"]["conflicts"]))
        with self.assertRaises(RepositoryError):
            self.publish_import(imports, next_import["id"])
        self.assertIsNone(target.get(note_id)["head"])

    def test_purged_source_cannot_reappear_from_same_package(self):
        note_id = self.origin()
        target, imports, operation_id, data = self.roundtrip()
        self.publish_import(imports, operation_id)
        item = Trash(target).archive(note_id)
        Trash(target).purge(item["id"], operation_id="purge-source", confirmed=True)
        markers = Provenance(target).markers()
        self.assertEqual(1, len(markers))
        self.assertEqual({"source_id", "task_id", "note_id", "sequence"}, set(markers[0]))
        repeated = imports.create()
        imports.upload(repeated["id"], io.BytesIO(data))
        checked = imports.preflight(repeated["id"])
        self.assertEqual(1, checked["progress"]["source_summary"]["deleted_blocked"])
        result = self.publish_import(imports, repeated["id"])["result"]
        self.assertEqual(0, result["new_notes"])
        self.assertEqual(1, result["deleted_blocked"])
        with self.assertRaises(RepositoryError):
            target.get(note_id)
        with self.assertRaises(RepositoryError):
            Provenance(target).clear_marker("synthetic-source", "synthetic-task", operation_id="clear-marker")
        sequence = Provenance(target).markers()[0]['sequence']
        with self.assertRaisesRegex(RepositoryError, 'source_marker_changed'):
            Provenance(target).clear_marker('synthetic-source', 'synthetic-task', operation_id='stale-clear', confirmed=True, expected_sequence=sequence + 1)
        Provenance(target).clear_marker("synthetic-source", "synthetic-task", operation_id="clear-marker", confirmed=True, expected_sequence=sequence)
        self.assertEqual([], Provenance(target).markers())

    def test_purge_keeps_no_source_body_in_marker(self):
        note_id = self.origin()
        payload = {"transcript": {"full_text": "仅合成、应删除的来源正文"}}
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO note_source_details VALUES(?,?,?,?,?)", (
                "synthetic-source", "synthetic-task", "snapshot-1", canonical(payload), digest(payload)))
        item = Trash(self.repository).archive(note_id)
        Trash(self.repository).purge(item["id"], operation_id="purge-details", confirmed=True)
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM note_source_details").fetchone()[0])
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM note_provenance").fetchone()[0])
        self.assertNotIn("来源正文", json.dumps(Provenance(self.repository).markers(), ensure_ascii=False))

    def test_v1_native_schema_upgrade_preserves_original_revision(self):
        self.note_run()
        revision = self.publish()
        with self.repository.database.transaction() as connection:
            for table in ("note_source_details", "note_resource_maps", "note_provenance", "note_source_deletions"):
                connection.execute("DROP TABLE " + table)
            connection.execute("PRAGMA user_version=1")
        reopened = NoteRepository(self.root, free_bytes=lambda: 20 * 1024 ** 3)
        self.assertEqual(self.repository.get("note-1")["head"], reopened.get("note-1")["head"])
        self.assertIsNotNone(revision)
        with closing(reopened.database.connect()) as connection:
            self.assertEqual(2, connection.execute("PRAGMA user_version").fetchone()[0])

    def test_failed_schema_upgrade_rolls_back_without_resetting_v1(self):
        self.note_run()
        self.publish()
        with self.repository.database.transaction() as connection:
            for table in ("note_source_details", "note_resource_maps", "note_provenance", "note_source_deletions"):
                connection.execute("DROP TABLE " + table)
            connection.execute("PRAGMA user_version=1")
        with closing(self.repository.database.connect()) as connection:
            class InterruptedConnection:
                def execute(self, statement, *args):
                    if "CREATE TABLE IF NOT EXISTS note_source_details" in statement:
                        raise OSError("合成升级中断")
                    return connection.execute(statement, *args)

                def commit(self):
                    connection.commit()

                def rollback(self):
                    connection.rollback()
            with self.assertRaises(OSError):
                upgrade_schema(InterruptedConnection(), SCHEMA)
            self.assertEqual(1, connection.execute("PRAGMA user_version").fetchone()[0])
            self.assertEqual(1, connection.execute("SELECT COUNT(*) FROM note_revisions").fetchone()[0])
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='note_provenance'").fetchone())

    def mapped_revision(self, *, missing=False):
        note_id = self.origin()
        self.repository.start_run(note_id, {"model_name": "synthetic"}, run_id="mapped-run")
        path = "/static/screenshots/synthetic.jpg"
        resource = self.resource(b"synthetic-image-bytes") if not missing else None
        self.repository.publish("mapped-run", {"markdown": "![合成图](" + path + ")"}, resources=[resource] if resource else [])
        revision_id = self.repository.get(note_id)["head"]
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO note_resource_maps VALUES(?,?,?,?,?)", (revision_id, path,
                resource["id"] if resource else None, "source_missing" if missing else "ready",
                canonical({"path": path, "reason": "source_not_found" if missing else "verified_source"})))
        return note_id, revision_id, resource

    def test_resource_mapping_roundtrip_does_not_rewrite_markdown(self):
        note_id, revision_id, resource = self.mapped_revision()
        target, imports, operation_id, unused = self.roundtrip()
        self.publish_import(imports, operation_id)
        self.assertEqual(self.repository.get(note_id)["revisions"][0]["payload"]["markdown"],
                         target.get(note_id)["revisions"][0]["payload"]["markdown"])
        with closing(target.database.connect()) as connection:
            maps = Provenance(target).maps(connection, revision_id)
            self.assertEqual(resource["id"], maps[0]["resource_id"])

    def test_source_gap_has_no_fake_resource_and_survives_roundtrip(self):
        unused_note, revision_id, unused_resource = self.mapped_revision(missing=True)
        target, imports, operation_id, unused = self.roundtrip()
        self.publish_import(imports, operation_id)
        with closing(target.database.connect()) as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM note_resources").fetchone()[0])
            self.assertEqual("source_missing", Provenance(target).maps(connection, revision_id)[0]["state"])

    def test_mapping_cannot_claim_ready_without_resource_reference(self):
        unused_note, unused_revision, unused_resource = self.mapped_revision(missing=True)
        with self.repository.database.transaction() as connection:
            connection.execute("UPDATE note_resource_maps SET state='ready',evidence=?", (
                canonical({"path": "/static/screenshots/synthetic.jpg", "reason": "verified_source"}),))
        with self.assertRaises(RepositoryError):
            Archives(self.repository).export()

    def test_marker_only_complete_archive_protects_next_import(self):
        note_id = self.origin()
        item = Trash(self.repository).archive(note_id)
        Trash(self.repository).purge(item["id"], operation_id="purge-marker-export", confirmed=True)
        target, imports, operation_id, unused = self.roundtrip()
        self.publish_import(imports, operation_id)
        self.assertEqual(1, len(Provenance(target).markers()))
        self.assertEqual([], target.list()["notes"])

    def test_frozen_mapping_validates_and_protects_resources_and_original_text(self):
        from bilinote_runtime.note_repository.sources import freeze_notes
        from bilinote_runtime.note_repository.frozen_metadata import validate_metadata
        note_id, revision_id, resource = self.mapped_revision()
        selected = [{'task_id': note_id, 'version': revision_id}]
        frozen = freeze_notes(self.repository, selected)[0]
        metadata = validate_metadata(frozen['note_metadata'], frozen['content'])
        self.assertEqual(resource['id'], metadata['resource_maps'][0]['resource_id'])
        self.assertEqual('![合成图](/static/screenshots/synthetic.jpg)', frozen['content'])
        with self.repository.database.transaction() as connection:
            row, path = self.repository.resources.require(connection, resource['id'])
        path.write_bytes(b'new-corruption')
        with self.assertRaises(RepositoryError):
            freeze_notes(self.repository, selected)

    def test_frozen_source_gap_remains_explicit_and_purge_counts_source_text(self):
        from bilinote_runtime.note_repository.sources import freeze_notes
        note_id, revision_id, unused = self.mapped_revision(missing=True)
        frozen = freeze_notes(self.repository, [{'task_id': note_id, 'version': revision_id}])[0]
        self.assertEqual([], frozen['note_metadata']['resources'])
        self.assertEqual('source_missing', frozen['note_metadata']['resource_maps'][0]['state'])
        with self.repository.database.transaction() as connection:
            before = Trash(self.repository).logical_bytes(connection, only_note=note_id)
            value = {'transcript': {'full_text': '合成附属文字' * 20}}
            connection.execute('INSERT INTO note_source_details VALUES(?,?,?,?,?)', ('synthetic-source', 'synthetic-task', 'snapshot-1', canonical(value), digest(value)))
            after = Trash(self.repository).logical_bytes(connection, only_note=note_id)
        self.assertEqual(len(canonical(value).encode('utf-8')), after - before)

    def test_agent_catalogue_uses_unchanged_text_and_metadata_digest_checks_resources(self):
        import sys
        from pathlib import Path
        from unittest.mock import patch
        from bilinote_runtime.snapshots import publish_sources
        from bilinote_runtime.note_repository.sources import freeze_notes
        learning_path = str(Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning')
        with patch.object(sys, 'path', [learning_path, *sys.path]):
            from agent.project_sources import ProjectCatalogue
            from agent.contracts import AgentError
        self.repository = NoteRepository(self.root / 'development' / 'note-repository')
        note_id, revision_id, resource = self.mapped_revision()
        frozen = freeze_notes(self.repository, [{'task_id': note_id, 'version': revision_id}])
        root = self.root / 'development' / 'sources'
        selected = publish_sources(root, frozen)
        catalogue = ProjectCatalogue(root)
        self.assertEqual(frozen[0]['content'], catalogue.read(selected[0]))
        with self.repository.database.transaction() as connection:
            unused, resource_path = self.repository.resources.require(connection, resource['id'])
        resource_path.write_bytes(b'changed')
        with self.assertRaises(AgentError):
            catalogue.read(selected[0])

    def test_incomplete_recognized_database_is_not_silently_recreated(self):
        self.note_run(); self.publish()
        with closing(self.repository.database.connect()) as connection:
            connection.execute('DROP TABLE note_reading')
            connection.execute('PRAGMA user_version=1')
            with self.assertRaisesRegex(RepositoryError, 'schema_not_supported'):
                upgrade_schema(connection, SCHEMA)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='note_reading'").fetchone())
            self.assertEqual(1, connection.execute('PRAGMA user_version').fetchone()[0])
            self.assertEqual(1, connection.execute('SELECT COUNT(*) FROM note_revisions').fetchone()[0])
