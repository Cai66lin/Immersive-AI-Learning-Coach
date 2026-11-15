"""v2确认失效、整批事务、防重导与本地差异保护，仅合成临时库。"""

from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.contracts import canonical, digest
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.importer import Imports
from bilinote_runtime.note_repository.provenance import source_note_id
from bilinote_runtime.note_repository.repository import NoteRepository
from bilinote_runtime.note_repository.trash import Trash


class TransferV2Tests(RepositoryCase):
    def origin(self, task='task-a'):
        note_id = source_note_id('source', task)
        self.repository.create_note(note_id=note_id)
        value = {'source_status': 'PENDING', 'source_generation': 0, 'title': '合成', 'resume_reason': 'evidence_unavailable'}
        with self.repository.database.transaction() as connection:
            connection.execute('INSERT INTO note_provenance VALUES(?,?,?,?,?,?,?)',
                ('source', task, note_id, 'snapshot', 1, canonical(value), digest(value)))
        return note_id

    def preflight(self, target=None, note_ids=None):
        archive = Archives(self.repository)
        operation = archive.export(note_ids=note_ids)
        target = target or NoteRepository(self.root / 'target')
        imports = Imports(target)
        created = imports.create()
        with archive.artifact(operation['id']).open('rb') as stream:
            imports.upload(created['id'], stream)
        checked = imports.preflight(created['id'])
        return target, imports, checked

    def test_missing_or_wrong_confirmation_never_publishes(self):
        self.origin()
        target, imports, checked = self.preflight()
        for token in (None, 'wrong'):
            with self.assertRaisesRegex(RepositoryError, 'confirmation_changed'):
                imports.publish(checked['id'], confirmation_token=token)
        self.assertEqual([], target.list()['notes'])
        token = checked['progress']['confirmation_token']
        first = imports.publish(checked['id'], confirmation_token=token)
        self.assertEqual(first, imports.publish(checked['id'], confirmation_token=token))

    def test_target_changed_requires_fresh_preflight_not_implicit_retry(self):
        self.origin()
        target, imports, checked = self.preflight()
        target.create_note(note_id='local')
        with self.assertRaisesRegex(RepositoryError, 'preflight_changed'):
            imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        self.assertEqual(['local'], [row['id'] for row in target.list()['notes']])
        next_checked = imports.preflight(checked['id'])
        self.assertNotEqual(checked['progress']['confirmation_token'], next_checked['progress']['confirmation_token'])

    def test_changed_staged_rows_cannot_reuse_confirmation(self):
        self.origin()
        target, imports, checked = self.preflight()
        with target.database.transaction() as connection:
            row = connection.execute("SELECT record_key,payload FROM note_snapshot_rows WHERE operation_id=? AND family='notes'", (checked['id'],)).fetchone()
            import json
            payload = json.loads(row['payload'])
            payload['created'] = 2
            connection.execute("UPDATE note_snapshot_rows SET payload=? WHERE operation_id=? AND family='notes' AND record_key=?",
                               (canonical(payload), checked['id'], row['record_key']))
        with self.assertRaisesRegex(RepositoryError, 'confirmation_changed'):
            imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        self.assertEqual([], target.list()['notes'])

    def test_source_absence_does_not_delete_and_trashed_note_is_not_restored(self):
        first, second = self.origin(), self.origin('task-b')
        target, imports, checked = self.preflight()
        imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        item = Trash(target).archive(first)
        target, imports, checked = self.preflight(target, [first])
        self.assertEqual(1, checked['progress']['source_summary']['not_in_package'])
        imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        self.assertIsNotNone(target.get(first, include_trash=True)['trashed'])
        self.assertEqual(second, target.get(second)['id'])
        self.assertEqual('archived', Trash(target).item(item['id'])['state'])

    def test_source_marker_never_deletes_an_active_local_note(self):
        note_id = self.origin()
        target, imports, checked = self.preflight()
        imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        item = Trash(self.repository).archive(note_id)
        Trash(self.repository).purge(item['id'], confirmed=True, operation_id='purge')
        target, imports, checked = self.preflight(target)
        imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        self.assertEqual(note_id, target.get(note_id)['id'])
        with closing(target.database.connect()) as connection:
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_source_deletions').fetchone()[0])

    def test_same_export_time_different_observations_cannot_guess_latest(self):
        note_id = self.origin()
        target, imports, checked = self.preflight()
        imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        payload = {'source_status': 'FAILED', 'source_generation': 0, 'title': '合成', 'resume_reason': 'evidence_unavailable'}
        with self.repository.database.transaction() as connection:
            connection.execute('UPDATE note_provenance SET snapshot_id=?,payload=?,digest=? WHERE note_id=?',
                               ('another-snapshot', canonical(payload), digest(payload), note_id))
        target, imports, checked = self.preflight(target)
        self.assertTrue(any(row['blocking'] for row in checked['progress']['conflicts']))
        with self.assertRaisesRegex(RepositoryError, 'import_identity_conflict'):
            imports.publish(checked['id'], confirmation_token=checked['progress']['confirmation_token'])
        self.assertEqual('PENDING', target.get(note_id)['provenance']['payload']['source_status'])
