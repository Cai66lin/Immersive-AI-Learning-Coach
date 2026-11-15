"""共享正文编辑的真实事务、冲突和恢复保护。"""

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository


class EditingTests(RepositoryCase):
    def test_manual_save_has_immutable_revision_and_no_fabricated_model_run(self):
        self.repository.create_note(note_id='manual')
        first = self.repository.revise('manual', '# 原文\n\n术语 ReAct', expected_head=None, operation_id='edit-1')
        second = self.repository.revise('manual', '# 已编辑', expected_head=first['revision_id'], operation_id='edit-2')
        detail = self.repository.get('manual')
        self.assertIsNone(detail['run'])
        self.assertEqual(detail['head'], second['revision_id'])
        self.assertEqual(detail['revisions'][1]['payload']['markdown'], '# 原文\n\n术语 ReAct')
        self.assertTrue(all(row['run_id'] is None for row in detail['revisions']))

    def test_restore_creates_new_revision_and_same_operation_reuses_result(self):
        self.note_run()
        first = self.publish()
        second = self.repository.revise('note-1', '本人修改', expected_head=first['revision_id'], operation_id='edit')
        arguments = dict(expected_head=second['revision_id'], operation_id='restore', restore_revision=first['revision_id'])
        result = self.repository.revise('note-1', None, **arguments)
        self.assertEqual(result, self.repository.revise('note-1', None, **arguments))
        self.assertNotEqual(result['revision_id'], first['revision_id'])
        self.assertEqual(len(self.repository.get('note-1')['revisions']), 3)

    def test_edit_conflict_keeps_both_original_and_saved_work(self):
        self.note_run()
        first = self.publish()
        self.repository.revise('note-1', '本人已保存', expected_head=first['revision_id'], operation_id='edit-1')
        with self.assertRaisesRegex(RepositoryError, 'revision_changed'):
            self.repository.revise('note-1', '过期草稿', expected_head=first['revision_id'], operation_id='edit-2')
        self.assertEqual(self.repository.get('note-1')['revisions'][0]['payload']['markdown'], '本人已保存')

    def test_late_generation_cannot_overwrite_manual_save(self):
        self.note_run()
        first = self.publish()
        self.repository.start_run('note-1', {}, run_id='next-run')
        self.repository.revise('note-1', '本人正在使用的知识', expected_head=first['revision_id'], operation_id='edit')
        with self.assertRaisesRegex(RepositoryError, 'revision_changed'):
            self.repository.publish('next-run', {'markdown': '迟到生成'})

    def test_before_commit_failure_and_response_loss_keep_retry_identity(self):
        self.repository.create_note(note_id='manual')
        def fail_before(point):
            if point == 'revise_before_commit':
                raise OSError('合成落盘失败')
        self.repository.fault = fail_before
        with self.assertRaises(OSError):
            self.repository.revise('manual', '内容', expected_head=None, operation_id='edit')
        self.assertIsNone(self.repository.get('manual')['head'])
        def fail_after(point):
            if point == 'revise_after_commit':
                raise ConnectionError('合成响应丢失')
        self.repository.fault = fail_after
        with self.assertRaises(ConnectionError):
            self.repository.revise('manual', '内容', expected_head=None, operation_id='edit')
        reopened = NoteRepository(self.root)
        saved = reopened.revise('manual', '内容', expected_head=None, operation_id='edit')
        self.assertTrue(saved['saved'])
        self.assertEqual(len(reopened.get('manual')['revisions']), 1)
        with self.assertRaisesRegex(RepositoryError, 'idempotency_conflict'):
            reopened.revise('manual', '另一内容', expected_head=None, operation_id='edit')
