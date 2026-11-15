"""发布准备的故障窗口与关闭屏障，仅使用合成包和独立临时库。"""
import threading
from contextlib import closing
from unittest.mock import patch

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.runtime import NoteRuntime


class PublicationTests(RepositoryCase):
    def test_first_confirmation_waits_for_preflight_return_without_second_click(self):
        entered = threading.Event()
        original = self.runtime.imports.preflight
        def preparing(*args, **kwargs):
            value = original(*args, **kwargs)
            entered.set()
            if not self.release.wait(4): raise TimeoutError('合成预检收尾')
            return value
        with patch.object(self.runtime.imports, 'preflight', side_effect=preparing):
            self.runtime.validate('import-1')
            self.assertTrue(entered.wait(1))
            accepted = self.runtime.publish('import-1', confirmation_token=self.token)
            self.assertEqual(accepted['state'], 'working')
            self.assertEqual(accepted['phase'], 'preparing_publication')
            self.assertEqual(self.runtime.repository.list()['notes'], [])
            self.release.set()
            self.assertEqual(self.runtime.wait('import-1', timeout=5)['state'], 'completed')
            self.assertEqual(len(self.runtime.repository.list()['notes']), 1)

    def test_executor_refusal_after_acceptance_is_durable_failure_without_publication(self):
        with patch.object(self.runtime.executor, 'submit', side_effect=RuntimeError('合成执行器已停止')):
            with self.assertRaises(RuntimeError):
                self.runtime.publish('import-1')
        self.assertEqual(self.runtime.operations.get('import-1')['state'], 'failed')
        self.assertEqual(self.runtime.repository.list()['notes'], [])
        self.assertEqual(self.runtime.activity()['active_operations'], 0)

    def setUp(self):
        super().setUp()
        self.note_run()
        resource = self.resource()
        self.publish(resources=[resource['id']])
        archive = Archives(self.repository)
        archive.export(operation_id='source-export')
        self.runtime = NoteRuntime(self.root / 'target', free_bytes=lambda: 20 * 1024**3)
        self.runtime.create_import('import-1')
        pipe, _ = self.runtime.upload('import-1')
        pipe.write(archive.artifact('source-export').read_bytes()); pipe.end()
        self.runtime.wait('import-1', timeout=5)
        self.runtime.validate('import-1')
        value = self.runtime.wait('import-1', timeout=5)
        self.token = value['progress'].get('confirmation_token')
        self.release = threading.Event()

    def tearDown(self):
        self.release.set()
        for _, future in self.runtime.tasks.values():
            future.result(timeout=5)
        self.runtime.close()
        super().tearDown()

    def block_resource(self):
        original = self.runtime.repository.resources.require
        entered = threading.Event()
        def require(*args, **kwargs):
            entered.set()
            if not self.release.wait(4):
                raise TimeoutError()
            return original(*args, **kwargs)
        return patch.object(self.runtime.repository.resources, 'require', side_effect=require), entered

    def test_first_confirmation_is_durable_before_resource_verification(self):
        blocked, entered = self.block_resource()
        with blocked:
            first = self.runtime.publish('import-1', confirmation_token=self.token)
            self.assertTrue(entered.wait(1))
            self.assertEqual((first['state'], first['phase']), ('working', 'preparing_publication'))
            with closing(self.runtime.repository.database.connect()) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_records').fetchone()[0], 0)
            second = self.runtime.publish('import-1', confirmation_token=self.token)
            self.assertEqual(second['id'], first['id'])
            with self.assertRaisesRegex(RepositoryError, 'idempotency_conflict'):
                self.runtime.publish('import-1', decisions={'different': 'incoming'}, confirmation_token=self.token)
            self.release.set()
            final = self.runtime.wait('import-1', timeout=5)
        self.assertEqual(final['state'], 'completed')
        self.assertEqual(self.runtime.publish('import-1', confirmation_token=self.token)['result'], final['result'])
        with closing(self.runtime.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_receipts WHERE kind='import'").fetchone()[0], 1)

    def test_cancel_during_preparation_never_publishes(self):
        blocked, entered = self.block_resource()
        with blocked:
            self.runtime.publish('import-1', confirmation_token=self.token)
            self.assertTrue(entered.wait(1))
            self.assertEqual(self.runtime.cancel('import-1')['state'], 'cancelling')
            self.release.set()
            final = self.runtime.wait('import-1', timeout=5)
        self.assertEqual(final['state'], 'cancelled')
        self.assertEqual(self.runtime.repository.list()['notes'], [])

    def test_close_does_not_seal_during_accepted_preparation(self):
        blocked, entered = self.block_resource()
        with blocked:
            self.runtime.publish('import-1', confirmation_token=self.token)
            self.assertTrue(entered.wait(1))
            self.runtime.gate(True)
            with self.assertRaisesRegex(RepositoryError, 'activity_not_settled'):
                self.runtime.seal()
            self.release.set()
            self.assertEqual(self.runtime.wait('import-1', timeout=5)['state'], 'completed')
        self.assertEqual(self.runtime.seal(), {'saved': True})

    def test_restart_marks_unfinished_intent_without_replaying_publication(self):
        self.runtime.operations.update('import-1', state='working', phase='preparing_publication')
        self.runtime.close()
        self.runtime = NoteRuntime(self.root / 'target')
        self.assertEqual(self.runtime.operations.get('import-1')['state'], 'interrupted')
        self.assertEqual(self.runtime.activity()['active_operations'], 0)
        self.assertEqual(self.runtime.repository.list()['notes'], [])
