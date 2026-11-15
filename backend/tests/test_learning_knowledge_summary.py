"""MD确认保留真实作答评估和跨日复习规则。"""
from copy import deepcopy
from datetime import datetime, timedelta
from learning_teaching_test_support import KnowledgeFixture
from agent.contracts import AgentError
from agent.knowledge_summary import evaluate


class KnowledgeSummaryTests(KnowledgeFixture):
    async def test_dispute_save_failure_keeps_old_input_and_replays_same_operation(self):
        from unittest.mock import patch
        before = await self.draft()
        row = await self.proposal(body='需核对但已保存的工作内容。')
        issue = {'id': 'scope-issue', 'question': '前提是否完整？', 'basis': '原资料缺少限定。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        original = self.archive.put
        async def interrupted(kind, key, value):
            if kind == 'knowledge-disputes':
                raise OSError('合成疑点保存失败')
            return await original(kind, key, value)
        with patch.object(self.archive, 'put', new=interrupted):
            with self.assertRaises(OSError):
                await self.summary.draft(self.course, self.unit, self.concepts, [row], 'same-dispute', [issue])
        self.assertEqual((await self.summary.preview(self.course))['documents'], before['documents'])
        operation = await self.archive.get('knowledge-proposal-operations', 'same-dispute')
        self.assertEqual(operation['status'], 'pending')
        self.assertEqual(operation['held_documents'][0]['markdown'], row['markdown'])
        result = await self.summary.draft(self.course, self.unit, self.concepts, [row], 'same-dispute', [issue])
        self.assertEqual(len(result['disputes']), 1)
        for decision in ('later', 'omit'):
            await self.summary.decide_dispute(self.course, {'dispute_id': 'scope-issue', 'decision': decision})
            self.assertEqual((await self.summary.preview(self.course))['blocked_modules'], [row['module_id']])

    async def test_reliable_document_and_dependency_are_separated_from_dispute(self):
        prior = await self.draft()
        row = await self.proposal(body='待核对的推论。')
        self.unit['concept_ids'].append('safe-k')
        outline = deepcopy(prior['outline'])
        outline.append({**deepcopy(outline[0]), 'module_id': 'safe-module', 'note_id': 'knowledge-safe'})
        await self.archive.put('knowledge-layout', 'current', {'documents': outline})
        safe = {**deepcopy(row), 'module_id': 'safe-module', 'note_id': 'knowledge-safe',
            'expected_proposal': None, 'markdown': '# 独立主题\n\n## 1 条件\n\n<a id="k-safe"></a>\n### 1.1 已知条件\n有独立依据的原文。\n',
            'bindings': [{'knowledge_id': 'safe-k', 'anchor': 'k-safe'}]}
        issue = {'id': 'scope-issue', 'question': '范围是否明确？', 'basis': '这段说明缺少前提。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        result = await self.summary.draft(self.course, self.unit, self.concepts, [row, safe], 'mixed', [issue])
        self.assertEqual(set(result['blocked_modules']), {row['module_id']})
        self.assertEqual({item['module_id'] for item in result['documents']}, {row['module_id'], 'safe-module'})
        current = next(item for item in result['documents'] if item['module_id'] == 'safe-module')
        dependent = {**safe, 'expected_proposal': current['revision'],
            'markdown': safe['markdown'] + '\n[共同基础](bilinote://note/' + row['note_id'] + '#k-wait)\n'}
        await self.summary.draft(self.course, self.unit, self.concepts, [dependent], 'dependent')
        operation = await self.archive.get('knowledge-proposal-operations', 'dependent')
        self.assertEqual(operation['documents'], [])
        self.assertEqual(operation['held_documents'][0]['module_id'], 'safe-module')

    async def test_invalid_dispute_identity_has_parameter_feedback_and_unauthorized_source_stops(self):
        issue = {'id': 'issue', 'question': '待核对', 'basis': '依据', 'knowledge_ids': ['not-allowed'], 'source_refs': ['s']}
        with self.assertRaisesRegex(AgentError, 'invalid_output') as caught:
            await self.summary.draft(self.course, self.unit, self.concepts, [], 'bad-id', [issue])
        self.assertEqual(caught.exception.details[0]['path'], ['disputes', 0, 'knowledge_ids'])
        row = await self.proposal(source_refs=['not-authorized'])
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await self.summary.draft(self.course, self.unit, self.concepts, [row], 'bad-source')
        self.assertIsNone(await self.archive.get('knowledge-proposal-operations', 'bad-source'))

    async def test_disputed_candidate_is_held_and_old_proposal_cannot_publish(self):
        prior = await self.draft()
        row = await self.proposal(body='尚待核对的范围推论。')
        issue = {'id': 'scope-issue', 'question': '适用范围是否有依据？', 'basis': '原资料未说明该前提。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        result = await self.summary.draft(self.course, self.unit, self.concepts, [row], 'held-response', [issue])
        self.assertEqual(result['documents'], prior['documents'])
        self.assertEqual(result['disputes'][0]['status'], 'awaiting_choice')
        self.assertEqual(result['blocked_modules'], [row['module_id']])
        saved = await self.archive.get('knowledge-proposal-operations', 'held-response')
        self.assertEqual(saved['documents'], [])
        self.assertEqual(saved['held_documents'][0]['markdown'], row['markdown'])
        self.assertEqual(saved['status'], 'complete')
        self.assertEqual(await self.summary.draft(self.course, self.unit, self.concepts,
            [row], 'held-response', [issue]), result)
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])

    async def test_split_keeps_human_marker_on_moved_knowledge(self):
        view = await self.draft()
        first = view['documents'][0]
        await self.summary.save_reading_draft(self.course, first['module_id'], {'operation_id': 'human-before-split',
            'expected_revision': first['revision'], 'markdown': first['markdown'] + '\n本人补充的适用前提。\n'})
        view = await self.summary.preview(self.course)
        outline = deepcopy(view['outline'])
        outline.append({**deepcopy(outline[0]), 'module_id': 'split-module', 'note_id': 'knowledge-split', 'title': '独立知识'})
        await self.archive.put('knowledge-layout', 'current', {'documents': outline})
        old = await self.proposal(markdown='# 原主题\n\n## 1 知识入口\n\n[读取等待](bilinote://note/knowledge-split#k-wait)\n', bindings=[])
        moved = {**deepcopy(old), 'module_id': 'split-module', 'note_id': 'knowledge-split', 'expected_proposal': None,
            'markdown': '# 独立知识\n\n## 1 读取\n\n<a id="k-wait"></a>\n### 1.1 读取等待\n本人补充的适用前提。\n',
            'bindings': [{'knowledge_id': 'k', 'anchor': 'k-wait'}]}
        await self.summary.draft(self.course, self.unit, self.concepts, [old, moved], 'split-proposal')
        pending = (await self.summary.preview(self.course))['documents']
        self.assertTrue(next(row for row in pending if row['module_id'] == 'split-module').get('human_edited'))
        self.assertTrue(next(row for row in pending if row['module_id'] == first['module_id']).get('human_edited'))

    async def test_model_update_keeps_human_edit_marker(self):
        view = await self.draft()
        prior = view['documents'][0]
        await self.summary.save_reading_draft(self.course, prior['module_id'], {'operation_id': 'human-marker',
            'expected_revision': prior['revision'], 'markdown': prior['markdown'] + '\n本人补充的适用条件。\n'})
        proposal = await self.proposal(body='读取等待约束两次数据之间的间隔。\n本人补充的适用条件。\n模型补充独立示例。')
        await self.summary.draft(self.course, self.unit, self.concepts, [proposal], 'next-model')
        current = (await self.summary.preview(self.course))['documents'][0]
        self.assertTrue(current.get('human_edited'))
        self.assertIn('本人补充的适用条件。', current['markdown'])
        await self.summary.draft(self.course, self.unit, self.concepts, [proposal], 'next-model')
        self.assertEqual((await self.summary.preview(self.course))['documents'][0], current)

    async def test_first_correct_application_starts_at_three_days_and_confirmation_keeps_it(self):
        await self.summary.feedback(self.course, self.unit, {'evidence_kind': 'application'}, 'first-correct',
            [{'knowledge_id': 'k', 'outcome': 'correct'}], 'feedback', at=self.day)
        key = self.summary.key(self.course, 'k')
        first = await self.summary.progress(key)
        self.assertEqual(first['interval_days'], 3)
        self.assertEqual(datetime.fromisoformat(first['due_at']), self.day + timedelta(days=3))
        await self.summary.confirm(self.course, self.unit, self.concepts, await self.command())
        self.assertEqual((await self.summary.progress(key))['due_at'], first['due_at'])
        same_day = evaluate(first, 'another-same-day', 'correct', at=self.day + timedelta(hours=2))
        self.assertEqual(same_day['due_at'], first['due_at'])
        later = evaluate(first, 'later-application', 'correct', at=self.day + timedelta(days=3))
        self.assertEqual(later['interval_days'], 7)
        old = evaluate(later, 'recovered-old-application', 'correct', at=self.day - timedelta(days=1))
        self.assertEqual(old['due_at'], later['due_at'])
        self.assertNotIn((self.day - timedelta(days=1)).date().isoformat(), old['correct_days'])

    async def test_two_later_dates_reduce_emphasis_and_same_day_does_not_accelerate(self):
        row = evaluate({}, 'wrong', 'incorrect', at=self.day)
        row = evaluate(row, 'same-day', 'correct', at=self.day + timedelta(hours=2))
        self.assertTrue(row['emphasized'])
        self.assertEqual(row['correct_days'], [])
        row = evaluate(row, 'next-day', 'correct', at=self.day + timedelta(days=1))
        due = row['due_at']
        row = evaluate(row, 'same-learning-day', 'correct', at=self.day + timedelta(days=1, hours=2))
        self.assertEqual(row['correct_days'], ['2026-01-02'])
        self.assertEqual(row['due_at'], due)
        row = evaluate(row, 'later-day', 'correct', at=self.day + timedelta(days=4))
        self.assertFalse(row['emphasized'])
        self.assertEqual(row['interval_days'], 7)
        row = evaluate(row, 'wrong-again', 'incorrect', at=self.day + timedelta(days=5))
        self.assertTrue(row['emphasized'])
        self.assertEqual(row['interval_days'], 1)
        self.assertEqual(row['correct_days'], [])

    async def test_same_attempt_is_idempotent_and_changed_assessment_conflicts(self):
        row = evaluate({}, 'one', 'correct', at=self.day)
        self.assertEqual(evaluate(row, 'one', 'correct', at=self.day + timedelta(days=3)), row)
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            evaluate(row, 'one', 'incorrect', at=self.day)
        for n in range(2, 10):
            row = evaluate(row, str(n), 'correct', at=self.day + timedelta(days=n))
        self.assertEqual(row['interval_days'], 21)

    async def test_recognition_and_help_do_not_count_as_independent_success(self):
        wrong = [{'knowledge_id': 'k', 'outcome': 'incorrect', 'misconception': '总跨度与间隔混淆',
                  'correct_rule': '逐段读取与总时限分开'}]
        await self.summary.feedback(self.course, self.unit, {'evidence_kind': 'recognition'}, 'choice', wrong, 'f1', at=self.day)
        key = self.summary.key(self.course, 'k')
        self.assertTrue((await self.summary.progress(key))['emphasized'])
        for evidence in ('recognition', 'reading', 'help_requested'):
            await self.summary.feedback(self.course, self.unit, {'evidence_kind': evidence}, evidence,
                [{'knowledge_id': 'k', 'outcome': 'correct'}], 'f2', at=self.day + timedelta(days=1))
        self.assertEqual((await self.summary.progress(key))['correct_days'], [])

    async def test_draft_has_no_memory_and_confirmation_uses_actual_md(self):
        view = await self.draft()
        self.assertEqual((await self.memory.list(self.store))['items'], [])
        self.assertIn('读取等待', view['documents'][0]['markdown'])
        result = await self.summary.confirm(self.course, self.unit, self.concepts, await self.command())
        records = (await self.memory.list(self.store))['items']
        self.assertEqual(len(records), 1)
        self.assertIn('两次数据之间', records[0]['body'])
        self.assertEqual(records[0]['summary_ref']['anchor'], 'k-wait')
        self.assertEqual(records[0]['scope']['versions'], {'python': '3.12'})
        self.assertEqual(len(self.course['review_refs']), 1)
        self.assertTrue(result['saved'])

    async def test_fabricated_personal_error_and_foreign_binding_are_rejected(self):
        for change, category in [({'personal_errors': [{'knowledge_id': 'k', 'attempt_id': 'never-wrong'}]}, 'assessment_required'),
             ({'bindings': [{'knowledge_id': 'foreign', 'anchor': 'k-wait'}]}, 'source_denied')]:
            with self.assertRaisesRegex(AgentError, category):
                await self.draft(**change)
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])

    async def test_actual_incorrect_evidence_is_kept_and_not_invented(self):
        await self.summary.feedback(self.course, self.unit, {'evidence_kind': 'application'}, 'wrong-one',
            [{'knowledge_id': 'k', 'outcome': 'incorrect', 'misconception': '误当总时长', 'correct_rule': '约束读取间隔'}], 'feedback')
        view = await self.draft(personal_errors=[{'knowledge_id': 'k', 'attempt_id': 'wrong-one'}])
        self.assertEqual(view['documents'][0]['personal_errors'][0]['attempt_id'], 'wrong-one')
        self.assertEqual(len((await self.summary.context(self.course))['actual_errors']), 1)

    async def test_confirm_requires_authority_receipt_and_idempotent_memory(self):
        await self.draft()
        with self.assertRaisesRegex(AgentError, 'summary_save_pending'):
            await self.summary.confirm(self.course, self.unit, self.concepts,
                {'request_id': 'forged', 'receipt_id': 'not-saved', 'proposal_revision': 'fake'})
        command = await self.command()
        result = await self.summary.confirm(self.course, self.unit, self.concepts, command)
        self.assertEqual(await self.summary.confirm(self.course, self.unit, self.concepts, command), result)
        self.assertEqual(len((await self.memory.list(self.store))['items']), 1)

    async def test_memory_index_failure_resumes_exact_confirmation(self):
        command = await self.command()
        self.memory.retrieval.fail = True
        with self.assertRaisesRegex(AgentError, 'memory_index_failed'):
            await self.summary.confirm(self.course, self.unit, self.concepts, command)
        self.assertEqual(await self.memory.search(self.store, '读取', version={'python': '3.12'}), [])
        self.memory.retrieval.fail = False
        await self.summary.confirm(self.course, self.unit, self.concepts, command)
        self.assertEqual(len((await self.memory.list(self.store))['items']), 1)

    async def test_failed_review_write_reuses_already_saved_memory(self):
        command = await self.command()
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'reviews'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.summary.confirm(self.course, self.unit, self.concepts, command)
        records = (await self.memory.list(self.store))['items']
        self.store.fail = None
        await self.summary.confirm(self.course, self.unit, self.concepts, command)
        self.assertEqual((await self.memory.list(self.store))['items'], records)
        self.assertEqual(len(self.course['review_refs']), 1)

    async def test_draft_save_failure_never_publishes_note_or_memory(self):
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'knowledge-proposals'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.draft()
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        self.assertEqual((await self.memory.list(self.store))['items'], [])
        self.store.fail = None
        await self.draft()
        self.assertEqual(len((await self.summary.preview(self.course))['documents']), 1)
