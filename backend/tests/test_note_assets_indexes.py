"""索引逐项清理失败可恢复，不删除共享库，也不允许旧身份复活。"""

from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository
from bilinote_runtime.note_repository.indexes import trim_indexes
from bilinote_runtime.note_repository.trash import Trash


class IndexTests(RepositoryCase):
    def purged(self):
        self.note_run()
        self.publish()
        trash = Trash(self.repository)
        trash.archive('note-1', item_id='trash-1')
        return trash.purge('trash-1', operation_id='purge-1', confirmed=True)

    def test_purge_records_cleanup_in_same_transaction_and_retry_is_single_note(self):
        self.assertEqual(self.purged()['physical_bytes_released'], 0)
        repository = NoteRepository(self.root)
        self.assertEqual(trim_indexes(repository)['unconfirmed'][0]['error'], 'index_cleanup_unavailable')
        calls = []
        def unavailable(note_id):
            calls.append(note_id)
            raise OSError('合成索引占用')
        repository.index_cleanup = unavailable
        self.assertEqual(trim_indexes(repository)['unconfirmed'][0]['error'], 'index_cleanup_unconfirmed')
        repository.index_cleanup = calls.append
        self.assertEqual(trim_indexes(repository)['removed_index_notes'], ['note-1'])
        self.assertFalse(trim_indexes(repository)['removed_index_notes'])
        self.assertEqual(calls, ['note-1', 'note-1'])

    def test_purge_failure_does_not_schedule_cleanup_or_lose_note(self):
        self.note_run()
        self.publish()
        trash = Trash(self.repository)
        trash.archive('note-1', item_id='trash-1')
        self.repository.fault = lambda point: (_ for _ in ()).throw(OSError('合成失败')) if point == 'purge_before_commit' else None
        with self.assertRaises(OSError):
            trash.purge('trash-1', operation_id='purge-1', confirmed=True)
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_index_cleanup').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_records').fetchone()[0], 1)

    def test_deleted_identity_cannot_be_recreated_while_cleanup_is_pending(self):
        self.purged()
        with self.assertRaisesRegex(RepositoryError, 'note_deleted'):
            self.repository.create_note(note_id='note-1', operation_id='different-create')
