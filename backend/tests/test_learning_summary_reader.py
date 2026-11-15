"""共用MD正文、待审稿与修订同步的故障恢复。"""
from copy import deepcopy
from importlib.util import find_spec
from unittest import skipUnless
from unittest.mock import patch
from learning_teaching_test_support import KnowledgeFixture
from agent.contracts import AgentError
from agent.knowledge_summary import KnowledgeSummary
from agent.review import ReviewRound


class SummaryReaderTests(KnowledgeFixture):
    async def test_verification_missing_body_explains_repair_without_saving_proposal(self):
        issue = {'id': 'scope-issue', 'question': '适用前提是否完整？', 'basis': '需要原始来源。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        await self.summary.draft(self.course, self.unit, self.concepts, [], 'issue-only', [issue])
        selected = await self.summary.decide_dispute(self.course, {'dispute_id': issue['id'], 'decision': 'verify'})
        self.course['knowledge_verification'] = {'issue': selected}
        before = deepcopy(await self.summary.preview(self.course))
        for label, evidence in (('no-body', None), ('summary-only', {'kind': 'web',
                'representation': 'search_summary', 'content': '搜索摘要不能冒充原始正文。'}),
                ('unbound-body', {'kind': 'web', 'representation': 'body', 'content': '已取得的原始正文。'})):
            with self.subTest(label=label):
                if evidence:
                    self.course['evidence_refs'] = ['official']
                    await self.archive.put('evidence', 'official', evidence)
                with self.assertRaisesRegex(AgentError, 'teaching_evidence_required') as failed:
                    await self.draft(reference=label)
                self.assertFalse(failed.exception.details)
                self.assertEqual(failed.exception.model_feedback['path'], ['file_sources'])
                self.assertIn('正文', failed.exception.model_feedback['expected'])
                self.assertIn('fetch_web', failed.exception.model_feedback['instruction'])
                self.assertIsNone(await self.archive.get('knowledge-proposal-operations', label))
                self.assertEqual((await self.summary.preview(self.course))['documents'], before['documents'])
                self.assertEqual((await self.summary.preview(self.course))['disputes'], before['disputes'])
        await self.draft(reference='actual-body', source_refs=['s', 'official'])
        result = await self.summary.preview(self.course)
        self.assertEqual(result['disputes'][0]['status'], 'awaiting_confirmation')
        self.assertEqual(result['disputes'][0]['verified_sources'], ['official'])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])

    async def confirmed(self):
        command = await self.command()
        await self.summary.confirm(self.course, self.unit, self.concepts, command)
        return self.notes.knowledge_notes(self.course['id'])[0]

    async def test_repeat_reads_reuse_same_authority_without_course_mutation(self):
        note = await self.confirmed()
        before = deepcopy(self.course)
        for _ in range(3):
            current = await self.summary.reading(self.course, note['module_id'])
            self.assertEqual(current['revision_id'], note['revision_id'])
        self.assertEqual(self.course, before)
        self.assertEqual(len(self.notes.repository.get(note['note_id'])['revisions']), 1)

    async def test_edit_keeps_history_and_revert_creates_new_revision(self):
        note = await self.confirmed()
        two = self.notes.repository.revise(note['note_id'], note['markdown'] + '\n本人补充\n',
            expected_head=note['revision_id'], operation_id='edit')
        back = self.notes.repository.revise(note['note_id'], None, expected_head=two['revision_id'],
            restore_revision=note['revision_id'], operation_id='restore')
        self.assertNotEqual(back['revision_id'], note['revision_id'])
        self.assertEqual(len(self.notes.repository.get(note['note_id'])['revisions']), 3)
        self.assertEqual((await self.summary.reading(self.course, note['module_id']))['markdown'], note['markdown'])

    async def test_unknown_module_and_old_revision_are_rejected(self):
        note = await self.confirmed()
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await self.summary.reading(self.course, 'other-unit')
        with self.assertRaisesRegex(AgentError, 'knowledge_reference_changed'):
            await self.summary.reading(self.course, note['module_id'], 'other-revision')

    async def test_saved_proposal_edit_keeps_original_and_same_id_is_idempotent(self):
        view = await self.draft()
        row = view['documents'][0]
        value = {'operation_id': 'edit-proposal', 'expected_revision': row['revision'],
                 'markdown': row['markdown'] + '\n本人保留的条件。\n'}
        one = await self.summary.save_reading_draft(self.course, row['module_id'], value)
        self.assertEqual(await self.summary.save_reading_draft(self.course, row['module_id'], value), one)
        self.assertEqual((await self.archive.get('knowledge-proposal-history', row['revision']))['markdown'], row['markdown'])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await self.summary.save_reading_draft(self.course, row['module_id'], {**value, 'markdown': row['markdown']})

    async def test_partial_proposal_write_restores_exact_saved_intent(self):
        view = await self.draft(); row = view['documents'][0]
        value = {'operation_id': 'recover-edit', 'expected_revision': row['revision'], 'markdown': row['markdown'] + '\n本人修改\n'}
        self.store.fail = lambda namespace, key, data: namespace[-1] == 'knowledge-proposals'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.summary.save_reading_draft(self.course, row['module_id'], value)
        saved = await self.archive.get('knowledge-proposal-edits', value['operation_id'])
        self.assertEqual(saved['command'], value)
        self.store.fail = None
        recreated = KnowledgeSummary(self.archive, self.memory)
        self.assertEqual((await recreated.preview(self.course))['edit_recoveries'],
                         [{'module_id': row['module_id'], 'command': value}])
        await recreated.save_reading_draft(self.course, row['module_id'], value)
        self.assertIn('本人修改', (await recreated.preview(self.course))['documents'][0]['markdown'])
        self.assertEqual((await recreated.preview(self.course))['edit_recoveries'], [])

    async def test_original_proposal_history_survives_failure_before_history_write(self):
        view = await self.draft(); row = view['documents'][0]
        value = {'operation_id': 'history-failure', 'expected_revision': row['revision'], 'markdown': row['markdown'] + '\n本人修改\n'}
        self.store.fail = lambda namespace, key, data: namespace[-1] == 'knowledge-proposal-history'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.summary.save_reading_draft(self.course, row['module_id'], value)
        self.store.fail = None
        await self.summary.save_reading_draft(self.course, row['module_id'], value)
        self.assertEqual((await self.archive.get('knowledge-proposal-history', row['revision']))['markdown'], row['markdown'])

    async def test_old_proposal_needs_explicit_head_rebase_after_manual_edit(self):
        note = await self.confirmed()
        view = await self.draft(reference='response-two', body='新内容')
        row = view['documents'][0]
        manual = self.notes.repository.revise(note['note_id'], note['markdown'] + '\n本人独有说明\n',
            expected_head=note['revision_id'], operation_id='human')
        from bilinote_runtime.note_repository.contracts import RepositoryError
        with self.assertRaisesRegex(RepositoryError, 'revision_changed'):
            self.notes.publish_proposal(self.course, view, 'stale-publish')
        value = {'operation_id': 'rebase', 'expected_revision': row['revision'], 'note_head': manual['revision_id'],
                 'markdown': row['markdown'] + '\n本人独有说明\n'}
        await self.summary.save_reading_draft(self.course, row['module_id'], value)
        new = (await self.summary.preview(self.course))['documents'][0]
        self.assertIn('本人独有说明', new['base_markdown'])
        self.assertEqual(new['expected_head'], manual['revision_id'])

    async def test_manual_edit_refreshes_memory_scope_and_deleted_memory_stays_deleted(self):
        note = await self.confirmed()
        record = (await self.memory.list(self.store))['items'][0]
        updated = await self.memory.change(self.store, 'scope', memory_id=record['id'], expected_revision=record['revision'],
            body=record['body'], scope={'kind': 'general', 'versions': {}})
        self.notes.repository.revise(note['note_id'], note['markdown'] + '\n新的有效知识\n',
            expected_head=note['revision_id'], operation_id='edit-body')
        results = await self.memory.search(self.store, '读取')
        self.assertEqual(results[0]['scope'], updated['scope'])
        self.assertIn('新的有效知识', results[0]['body'])
        await self.memory.change(self.store, 'delete', memory_id=results[0]['id'], expected_revision=results[0]['revision'], delete=True)
        self.assertEqual(await self.memory.search(self.store, '读取'), [])
        await self.draft(reference='response-two', body='再补充')
        await self.summary.confirm(self.course, self.unit, self.concepts, await self.command('confirm-two'))
        self.assertEqual((await self.memory.list(self.store))['items'], [])

    async def test_old_review_cannot_restore_after_shared_note_revision_changes(self):
        note = await self.confirmed()
        review_id = self.course['review_refs'][0]
        self.notes.repository.revise(note['note_id'], note['markdown'] + '\n修订\n',
            expected_head=note['revision_id'], operation_id='edit-before-review')
        with self.assertRaisesRegex(AgentError, 'memory_context_changed'):
            await ReviewRound(self.archive, self.memory).current(self.course, review_id)
        self.assertEqual((await self.summary.suggestions(self.course))[0]['status'], 'withdrawn')

    async def test_removed_knowledge_anchor_withdraws_memory_without_blocking_next_search(self):
        note = await self.confirmed()
        anchor = note['bindings'][0]['anchor']
        self.notes.repository.revise(note['note_id'], note['markdown'].replace(anchor, 'k-replacement'),
            expected_head=note['revision_id'], operation_id='remove-knowledge')
        self.assertEqual(await self.memory.search(self.store, '读取'), [])
        self.assertEqual((await self.summary.suggestions(self.course))[0]['status'], 'withdrawn')

    async def test_disputes_stay_outside_markdown_until_choice_and_verified_body(self):
        issue = {'id': 'issue', 'question': '版本是否适用？', 'basis': '原资料缺少版本', 'knowledge_ids': ['k'], 'source_refs': ['s']}
        await self.summary.draft(self.course, self.unit, self.concepts, [], 'dispute-response', [issue])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        await self.summary.decide_dispute(self.course, {'dispute_id': 'issue', 'decision': 'later'})
        waiting = await self.draft(reference='unverified')
        self.assertEqual(waiting['documents'], [])
        self.assertEqual(waiting['disputes'][0]['status'], 'later')
        self.assertEqual(len((await self.archive.get('knowledge-proposal-operations', 'unverified'))['held_documents']), 1)
        selected = await self.summary.decide_dispute(self.course, {'dispute_id': 'issue', 'decision': 'verify'})
        self.course['knowledge_verification'] = {'issue': selected}
        with self.assertRaisesRegex(AgentError, 'teaching_evidence_required'):
            await self.draft(reference='no-body')
        self.course['evidence_refs'] = ['official']
        await self.archive.put('evidence', 'official', {'kind': 'web', 'representation': 'body', 'content': '官方完整依据', 'url': 'https://example.com'})
        await self.draft(reference='verified', source_refs=['s', 'official'])
        del self.course['knowledge_verification']
        self.assertEqual((await self.summary.preview(self.course))['disputes'][0]['status'], 'awaiting_confirmation')
        self.assertEqual((await self.summary.preview(self.course))['blocked_modules'], [])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])

    async def test_missing_index_never_uses_old_confirmed_memory(self):
        note = await self.confirmed()
        self.notes.repository.revise(note['note_id'], note['markdown'] + '\n新修订\n',
            expected_head=note['revision_id'], operation_id='new-body')
        self.memory.retrieval.fail = True
        with self.assertRaisesRegex(AgentError, 'memory_index_failed'):
            await self.memory.search(self.store, '读取', version={'python': '3.12'})

    @skipUnless(find_spec('langgraph'), '当前环境未安装图SDK，Agent环境覆盖')
    async def test_pending_authority_commit_stops_unrelated_send_but_allows_same_operation(self):
        from agent.graph import Program
        await self.archive.put('knowledge-review-intents', 'operation', {'status': 'pending', 'command': {'request_id': 'operation'}})
        with self.assertRaisesRegex(AgentError, 'summary_save_pending'):
            await Program.notes_gate(self.archive)
        await Program.notes_gate(self.archive, {'request_id': 'operation'})
        await Program.notes_gate(self.archive, {'kind': 'pause'})
