"""独立整理与正式正文隔离、来源、版本及恢复的合成检查。"""
from copy import deepcopy
from importlib.util import find_spec
from types import SimpleNamespace
from unittest import skipUnless

from agent.contracts import AgentError
from agent.note_tasks import NoteTasks
from learning_teaching_test_support import KnowledgeFixture, SyntheticMCP


class TaskTests(KnowledgeFixture):
    @skipUnless(find_spec('langgraph'), '主后端环境不安装独立Agent图依赖')
    async def test_verification_fetch_failure_preserves_working_draft_and_selected_issue(self):
        from unittest.mock import AsyncMock
        from agent.graph import Program
        await self.working()
        task = deepcopy(await self.tasks.get(self.key))
        selected = {'id': 'scope-issue', 'unit_id': self.unit_id, 'status': 'verification_requested'}
        self.course['knowledge_verification'] = {'issue': deepcopy(selected)}
        self.services.external_tools = SimpleNamespace(execute=AsyncMock(side_effect=AgentError('source_denied')))
        job = {'note_task': self.key, 'payload': {'note_task': {'unit': deepcopy(self.unit)}}, 'base_key': 'verify-fetch'}
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await Program(self.services).apply_tool(self.archive, self.course, 'fetch_web',
                {'url': 'https://example.com/reference'}, 'fetch', [], job, None)
        self.assertEqual(self.services.external_tools.execute.await_count, 1)
        self.assertEqual(await self.tasks.get(self.key), task)
        self.assertEqual(self.course['knowledge_verification']['issue'], selected)
        self.assertEqual(self.course['evidence_refs'], [])
        self.assertEqual((await self.summary.preview(self.course))['documents'], [])
        for name, body in task['drafts'].items():
            self.assertEqual((self.services.mcp.workspace(task) / name).read_text(encoding='utf-8'), body)

    async def test_verification_payload_carries_selected_issue_and_reusable_body(self):
        await self.working()
        issue = {'id': 'scope-issue', 'question': '读取间隔还是任务总时长？',
                 'basis': '需核对原始接口约束。', 'knowledge_ids': ['k'], 'source_refs': ['s'],
                 'unit_id': self.unit_id, 'status': 'verification_requested', 'verified_sources': ['official']}
        self.course['knowledge_verification'] = {'issue': deepcopy(issue), 'request_id': 'user-verify'}
        self.course['evidence_refs'] = ['official']
        await self.archive.put('evidence', 'official', {'kind': 'web', 'representation': 'body',
            'content': '官方正文中的完整前提。', 'url': 'https://example.com/reference'})
        before = deepcopy(self.course)
        _, payload = await self.tasks.payload(self.course)
        self.assertEqual(payload['knowledge_verification'], issue)
        self.assertEqual(payload['source_evidence'][0]['id'], 'official')
        self.assertEqual(payload['source_evidence'][0]['representation'], 'body')
        payload['knowledge_verification']['question'] = '模型输入的修改不能回写本人决定'
        self.assertEqual(self.course, before)
        self.course['knowledge_verification']['issue']['source_refs'] = ['not-authorized']
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await self.tasks.payload(self.course)

    async def test_finish_view_failure_keeps_active_task_for_cached_response_recovery(self):
        from unittest.mock import patch
        await self.working()
        issue = {'id': 'scope-issue', 'question': '范围是否完整？', 'basis': '待核对。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        arguments = {'body': '待本人决定', 'disputes': [issue]}
        original = self.tasks.summary.preview
        async def interrupted(course):
            saved = await self.tasks.get(self.key)
            if saved['status'] == 'deferred':
                raise OSError('合成收尾投影失败')
            return await original(course)
        with patch.object(self.tasks.summary, 'preview', new=interrupted):
            with self.assertRaises(OSError):
                await self.finish(self.course, {'note_task': self.key}, arguments, 'held-view-failure')
        self.assertEqual(self.course.get('active_note_task'), self.key)
        result = await self.finish(self.course, {'note_task': self.key}, arguments, 'held-view-failure')
        self.assertEqual(len(result['disputes']), 1)
        self.assertNotIn('active_note_task', self.course)

    async def test_held_restart_rejects_later_human_edit_without_losing_either_draft(self):
        prior = await self.draft()
        await self.working()
        issue = {'id': 'scope-issue', 'question': '前提是否完整？', 'basis': '待核对。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        await self.finish(self.course, {'note_task': self.key}, {'body': '保留待核工作稿', 'disputes': [issue]}, 'held')
        held = deepcopy(await self.tasks.get(self.key))
        old = prior['documents'][0]
        body = old['markdown'] + '\n本人在等待期间补充的内容。\n'
        await self.summary.save_reading_draft(self.course, old['module_id'], {'operation_id': 'later-human',
            'expected_revision': old['revision'], 'markdown': body})
        with self.assertRaisesRegex(AgentError, 'stale_summary'):
            await self.tasks.restart(self.course, deepcopy(held), 'restart-after-edit')
        self.assertEqual(await self.tasks.get(self.key), held)
        self.assertEqual((await self.summary.preview(self.course))['documents'][0]['markdown'], body)

    async def test_restarting_held_task_keeps_working_draft_in_new_workspace(self):
        await self.test_finish_saves_dispute_and_holds_working_text_for_user_decision()
        task = deepcopy(await self.tasks.get(self.key))
        old_root = self.services.mcp.workspace(task)
        await self.tasks.restart(self.course, task, 'user-verify')
        resumed, payload = await self.tasks.payload(self.course)
        self.assertNotEqual(resumed['generation'], task['generations'][0]['generation'])
        self.assertEqual(payload['drafts'], task['generations'][0]['drafts'])
        self.assertEqual(payload['knowledge_notes']['disputes'][0]['id'], 'scope-issue')
        for name, body in payload['drafts'].items():
            self.assertEqual((old_root / name).read_text(encoding='utf-8'), body)
            self.assertEqual((self.services.mcp.workspace(resumed) / name).read_text(encoding='utf-8'), body)

    async def test_finish_saves_dispute_and_holds_working_text_for_user_decision(self):
        await self.working()
        original = deepcopy(await self.tasks.get(self.key))
        issue = {'id': 'scope-issue', 'question': '适用条件是否完整？', 'basis': '需先核对原始来源。',
                 'knowledge_ids': ['k'], 'source_refs': ['s']}
        result = await self.finish(self.course, {'note_task': self.key},
            {'title': '待核对', 'body': '需要本人决定的疑点', 'disputes': [issue]}, 'held-task-response')
        saved = await self.tasks.get(self.key)
        self.assertEqual(result['documents'], [])
        self.assertEqual(result['disputes'][0]['id'], 'scope-issue')
        self.assertEqual(saved['status'], 'deferred')
        self.assertEqual(saved['drafts'], original['drafts'])
        self.assertEqual(saved['dispute_ids'], ['scope-issue'])
        self.assertNotIn('active_note_task', self.course)
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        self.assertEqual(await self.finish(self.course, {'note_task': self.key},
            {'title': '待核对', 'body': '需要本人决定的疑点', 'disputes': [issue]}, 'held-task-response'), result)

    async def test_file_states_separate_confirmed_model_human_and_outline(self):
        from pathlib import Path
        await self.archive.put('units', 'future-unit', {'title': '未来知识', 'theme': '另一主题',
            'concept_ids': ['future-k'], 'source_ids': ['s']})
        self.course['unit_refs'].append('future-unit')
        await self.working()
        _, written = await self.tasks.payload(self.course)
        self.assertEqual({row['content_state'] for row in written['documents']}, {'unconfirmed_model', 'outline_only'})
        await self.finish(self.course, {'note_task': self.key}, {'body': '保留原文'}, 'pending-model')
        await self.tasks.create(self.course, {'title': '重整', 'body': '原收尾记录保留'}, 'model-round')
        _, payload = await self.tasks.payload(self.course)
        self.assertEqual({row['content_state'] for row in payload['documents']}, {'unconfirmed_model', 'outline_only'})
        self.assertFalse(any(row['has_confirmed_version'] for row in payload['documents']))
        view = await self.summary.preview(self.course)
        row = view['documents'][0]
        await self.summary.save_reading_draft(self.course, row['module_id'], {'operation_id': 'human-round',
            'expected_revision': row['revision'], 'markdown': row['markdown'] + '\n本人补充的限定条件。\n'})
        await self.tasks.create(self.course, {'title': '保留本人输入', 'body': '原记录'}, 'human-round')
        _, payload = await self.tasks.payload(self.course)
        self.assertEqual({row['content_state'] for row in payload['documents']}, {'unconfirmed_human_edited', 'outline_only'})
        self.assertTrue(any('本人补充的限定条件。' in body for body in payload['drafts'].values()))
        await self.summary.confirm(self.course, self.unit, self.concepts, await self.command())
        await self.tasks.create(self.course, {'title': '继续整理', 'body': '原记录'}, 'published-round')
        _, payload = await self.tasks.payload(self.course)
        self.assertEqual({row['content_state'] for row in payload['documents']}, {'confirmed', 'outline_only'})
        confirmed = next(row for row in payload['documents'] if row['content_state'] == 'confirmed')
        self.assertTrue(confirmed['has_confirmed_version'])
        task = await self.tasks.get(self.course['active_note_task'])
        path = confirmed['path']
        body = task['drafts'][Path(path).name] + '\n模型补充，仍待本人审阅。\n'
        await self.tasks.invoke(self.course, {'note_task': task['id']}, 'write_file',
            {'path': path, 'content': body}, 'pending-change')
        _, edited = await self.tasks.payload(self.course)
        current = next(row for row in edited['documents'] if row['module_id'] == confirmed['module_id'])
        self.assertEqual(current['content_state'], 'unconfirmed_model')
        self.assertTrue(current['has_confirmed_version'])
        self.assertNotIn('模型补充，仍待本人审阅。', edited['knowledge_notes']['published'][0]['markdown'])

    async def test_handoff_omits_teaching_body_and_preserves_validated_scope(self):
        from agent.contracts import canonical
        task = await self.tasks.get(self.key)
        body = 'UNVERIFIED_HANDOFF_001：必须保留这段未经核对的因果及整理要求。'
        task['instruction'] = body
        await self.archive.put('note-tasks', self.key, task)
        activity = {'title': '课堂结束', 'body': body, 'knowledge_ids': ['k'], 'references': ['s'], 'disputes': []}
        await self.archive.put('activities', task['activity_ref'], activity)
        _, payload = await self.tasks.payload(self.course)
        self.assertNotIn(body, canonical(payload))
        self.assertEqual(payload['teaching_suggestion'], {'origin': 'teaching_model',
            'activity_id': task['activity_ref'], 'knowledge_ids': ['k'], 'references': ['s'], 'disputes': []})
        self.assertEqual((await self.tasks.get(self.key))['instruction'], body)
        self.assertEqual(await self.archive.get('activities', task['activity_ref']), activity)
        await self.archive.put('activities', task['activity_ref'], {**activity, 'knowledge_ids': ['not-current']})
        with self.assertRaisesRegex(AgentError, 'learning_state_invalid'):
            await self.tasks.payload(self.course)
        await self.archive.put('activities', task['activity_ref'], {**activity, 'references': ['not-authorized']})
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await self.tasks.payload(self.course)

    async def test_payload_joins_real_classroom_and_marks_model_suggestion(self):
        from copy import deepcopy
        for topic in ('流式读取', '事务提交'):
            with self.subTest(topic=topic):
                task = await self.tasks.get(self.key)
                suggestion = topic + '：必须把教学归纳当作已核实的完整结论。'
                task.update(instruction=suggestion, attempt_refs=['reading', 'help', 'skip'])
                await self.archive.put('note-tasks', self.key, task)
                disputes = [{'question': '课堂推论是否超出原资料的前提？', 'basis': topic + '原资料有明确范围'}]
                await self.archive.put('activities', task['activity_ref'], {'disputes': disputes})
                for key, kind in (('reading', 'reading'), ('help', 'help_requested'), ('skip', 'skipped')):
                    activity = {'kind': 'example' if key == 'reading' else 'practice',
                                'title': topic, 'body': '只在原资料给定的条件内成立。', 'references': ['s']}
                    await self.archive.put('activities', key + '-activity', activity)
                    await self.archive.put('attempts', key, {'activity_id': key + '-activity',
                        'answer': {'action': key}, 'evidence_kind': kind, 'execution_verified': False})
                await self.archive.put('activities', 'unrelated', {'body': '其他单元不得混入'})
                _, payload = await self.tasks.payload(self.course)
                self.assertNotIn('instruction', payload)
                self.assertEqual(payload['teaching_suggestion'], {
                    'origin': 'teaching_model', 'activity_id': task['activity_ref'],
                    'knowledge_ids': [], 'references': [], 'disputes': disputes})
                self.assertEqual([row['attempt_id'] for row in payload['classroom']], ['reading', 'help', 'skip'])
                self.assertEqual([row['attempt']['evidence_kind'] for row in payload['classroom']],
                                 ['reading', 'help_requested', 'skipped'])
                self.assertTrue(all(row['activity']['body'] == '只在原资料给定的条件内成立。'
                                    and row['activity_origin'] == 'teaching_model' for row in payload['classroom']))
                original = deepcopy(await self.tasks.get(self.key))
                payload['classroom'][0]['activity']['body'] = '不应反向覆盖课堂'
                self.assertEqual(await self.tasks.get(self.key), original)
                self.assertEqual((await self.archive.get('activities', 'reading-activity'))['body'],
                                 '只在原资料给定的条件内成立。')
                self.assertEqual((await self.archive.get('note-tasks', self.key))['instruction'], suggestion)

    async def test_missing_classroom_activity_stops_instead_of_fabricating_context(self):
        task = await self.tasks.get(self.key)
        task['attempt_refs'] = ['missing-activity']
        await self.archive.put('note-tasks', self.key, task)
        await self.archive.put('attempts', 'missing-activity', {'activity_id': 'missing', 'answer': {'action': 'skip'}})
        with self.assertRaisesRegex(AgentError, 'learning_state_invalid'):
            await self.tasks.payload(self.course)

    async def test_payload_keeps_original_source_representation_and_pagination(self):
        from agent.evidence import Evidence
        rows = await Evidence(self.archive, self.services).register(self.course, [
            {'kind': 'web', 'content': '原文条件' * 4000, 'url': 'https://synthetic.invalid/original'},
            {'kind': 'web', 'summary': '检索摘要不能当作取得全文', 'url': 'https://synthetic.invalid/search'}], 'source-read')
        await self.archive.put('activities', 'example', {'kind': 'example', 'body': '课堂解释',
            'references': [row['id'] for row in rows]})
        await self.archive.put('attempts', 'read-example', {'activity_id': 'example', 'evidence_kind': 'reading'})
        task = await self.tasks.get(self.key)
        task['attempt_refs'] = ['read-example']
        await self.archive.put('note-tasks', self.key, task)
        _, payload = await self.tasks.payload(self.course)
        body, search = payload['source_evidence']
        self.assertEqual((body['representation'], body['next_offset'], len(body['content'])), ('body', 12000, 12000))
        self.assertEqual((search['representation'], search['next_offset']), ('search_summary', None))
        self.assertEqual([item['id'] for item in payload['source_evidence']], [row['id'] for row in rows])
        self.course['evidence_refs'] = []
        with self.assertRaisesRegex(AgentError, 'source_denied'):
            await self.tasks.payload(self.course)

    async def test_edited_pending_task_is_repairable_until_published(self):
        await self.working()
        await self.finish(self.course, {'note_task': self.key}, {'body': '保留原文及条件'}, 'saved-proposal')
        view = await self.summary.preview(self.course)
        self.assertTrue(view['tasks'][0]['repairable'])
        row = view['documents'][0]
        await self.summary.save_reading_draft(self.course, row['module_id'], {
            'operation_id': 'personal-input', 'expected_revision': row['revision'],
            'markdown': row['markdown'] + '\n本人补充的适用前提。\n'})
        edited = await self.summary.preview(self.course)
        self.assertTrue(edited['tasks'][0]['repairable'])
        self.assertIn('本人补充的适用前提', edited['documents'][0]['markdown'])
        await self.summary.confirm(self.course, self.unit, self.concepts, await self.command())
        published = await self.summary.preview(self.course)
        self.assertEqual(published['documents'], [])
        self.assertFalse(published['tasks'][0]['repairable'])

    async def test_network_guard_allows_only_the_standard_library_local_pair(self):
        import socket
        with socket.socket() as client:
            with self.assertRaises(AssertionError):
                client.connect(('127.0.0.1', 9))
        first, second = socket.socketpair()
        first.close()
        second.close()

    async def test_missing_anchor_can_be_fixed_without_losing_the_original_draft(self):
        task = await self.working()
        task = await self.tasks.get(self.key)
        filename, body = next(iter(task['drafts'].items()))
        module = task['paths'][filename]
        note_id = next(row['note_id'] for row in task['context']['outline'] if row['module_id'] == module)
        broken = body + '\n[本节](bilinote://note/' + note_id + '#k-missing)\n'
        path = str(self.services.mcp.workspace(task) / filename)
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file', {'path': path, 'content': broken}, 'bad-anchor')
        arguments = {'title': '完成', 'body': '保留原文并核对引用。', 'references': ['s']}
        with self.assertRaisesRegex(AgentError, 'invalid_output') as caught:
            await self.finish(self.course, {'note_task': self.key}, arguments, 'bad-anchor-finish')
        self.assertEqual(caught.exception.details[0]['type'], 'knowledge_anchor_missing')
        self.assertEqual((await self.tasks.get(self.key))['drafts'][filename], broken)
        if isinstance(self.services.mcp, SyntheticMCP):
            name, edit_arguments = 'write_file', {'path': path, 'content': broken.replace('#k-missing', '#' + task['bindings'][module]['k'])}
        else:
            name, edit_arguments = 'edit_file', {'path': path, 'edits': [{'oldText': '#k-missing', 'newText': '#' + task['bindings'][module]['k']}]}
        await self.tasks.invoke(self.course, {'note_task': self.key}, name, edit_arguments, 'fixed-anchor')
        view = await self.finish(self.course, {'note_task': self.key}, arguments, 'fixed-finish')
        self.assertFalse(view['reference_issues'])
        self.assertIn('Read Timeout', view['documents'][0]['markdown'])

    async def test_only_valid_active_memory_allows_a_cross_course_target(self):
        from learning_teaching_test_support import memory_record
        sources = self.notes.repository_sources(self.course['sources'])
        self.notes.core.publish('foreign-course', [{'module_id': 'foreign-module', 'note_id': 'foreign-note',
            'expected_head': None, 'markdown': '# 相关知识\n\n## 1 机制\n\n<a id="k-foreign"></a>\n### 1.1 条件\n原文条件。\n',
            'sources': [sources['s']], 'bindings': [{'knowledge_id': 'foreign-k', 'anchor': 'k-foreign'}]}],
            operation_id='foreign-publish', allowed_sources={row['note_id']: row['revision_id'] for row in sources.values()})
        note = self.notes.knowledge_note('foreign-note')
        record = await self.memory.change(self.store, 'foreign-memory', record=memory_record(kind='knowledge',
            origin_course_id='foreign-course', scope={'kind': 'general', 'versions': {}}, summary_ref={
                'course_id': 'foreign-course', 'note_id': 'foreign-note', 'revision': note['revision_id'],
                'knowledge_id': 'foreign-k', 'anchor': 'k-foreign'}))
        await self.archive.put('evidence', 'foreign-evidence', {'kind': 'memory', 'memory_id': record['id'], 'memory_revision': record['revision']})
        self.course['active_memory_refs'] = ['foreign-evidence']
        task = await self.working()
        task = await self.tasks.get(self.key)
        filename, body = next(iter(task['drafts'].items()))
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': body + '\n[条件](bilinote://note/foreign-note#k-foreign)\n'}, 'foreign-link')
        view = await self.finish(self.course, {'note_task': self.key}, {'title': '完成', 'body': '引用已确认知识', 'references': ['s']}, 'foreign-finish')
        self.assertFalse(view['reference_issues'])
        await self.memory.change(self.store, 'withdraw-memory', memory_id=record['id'], expected_revision=record['revision'], delete=True)
        changed = await self.summary.preview(self.course)
        self.assertEqual(changed['reference_issues'][0]['note_id'], 'foreign-note')
        self.assertNotEqual(changed['revision'], view['revision'])
        self.assertTrue(next(row for row in changed['tasks'] if row['id'] == self.key)['repairable'])

    async def test_missing_target_is_correction_feedback_before_proposal(self):
        task = await self.working()
        filename = next(iter(task['drafts']))
        task = await self.tasks.get(self.key)
        original = task['drafts'][filename] + '\n[后续机制](bilinote://note/future-module#k-future)\n'
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': original}, 'missing-target')
        with self.assertRaisesRegex(AgentError, 'invalid_output') as caught:
            await self.finish(self.course, {'note_task': self.key},
                {'title': '整理完成', 'body': '保留已有内容。', 'references': ['s']}, 'missing-finish')
        self.assertEqual(caught.exception.details[0]['type'], 'knowledge_target_missing')
        self.assertGreater(caught.exception.details[0]['line'], 0)
        self.assertEqual((await self.tasks.get(self.key))['drafts'][filename], original)
        self.assertIsNone(await self.archive.get('note-task-finishes', 'missing-finish'))
        self.assertFalse((await self.summary.preview(self.course))['documents'])

    async def published_pair(self):
        from agent.contracts import identity
        self.course['sources'].append({'id': 's2', 'title': '另一来源', 'revision': 'v2'})
        self.notes.source_bodies['s2'] = '# 另一来源\n关联概念的完整限定。'
        sources = self.notes.repository_sources(self.course['sources'])
        plans = await self.summary.outline(self.course)
        first = plans[0]
        second = {'module_id': identity('related-module'), 'note_id': 'related-note', 'title': '关联模块', 'chapters': []}
        await self.archive.put('knowledge-layout', 'current', {'documents': [first, second]})
        a = '# 机制\n\n## 1 原理\n\n<a id="k-first"></a>\n### 1.1 读取等待\n原资料完整表述。\n\n<a id="k-second"></a>\n### 1.2 后续机制\n独有示例。\n'
        link = 'bilinote://note/' + first['note_id'] + '#k-first'
        z = '# 关联\n\n## 1 相关知识\n\n<a id="k-related"></a>\n### 1.1 适用条件\n另一来源表述。具体见[1.1 读取等待](' + link + ')。\n'
        rows = [{'module_id': plan['module_id'], 'note_id': plan['note_id'], 'expected_head': None,
                 'markdown': body, 'sources': [sources[source]], 'bindings': [{'knowledge_id': key, 'anchor': anchor}]}
                for plan, body, source, key, anchor in [(first, a, 's', 'k', 'k-first'), (second, z, 's2', 'k-related', 'k-related')]]
        self.notes.core.publish(self.course['id'], rows, operation_id='published-pair',
            allowed_sources={row['note_id']: row['revision_id'] for row in sources.values()})
        return first, second, a, z

    async def test_reordering_collects_published_dependency_and_keeps_its_actual_sources(self):
        first, second, body, untouched = await self.published_pair()
        task = await self.tasks.begin(self.course)
        filename = next(name for name, module in task['paths'].items() if module == first['module_id'])
        head, tail = body.split('<a id="k-first"></a>')
        original, after = tail.split('<a id="k-second"></a>')
        reordered = head + '<a id="k-second"></a>' + after + '\n<a id="k-first"></a>' + original
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': reordered}, 'reorder-existing')
        result = await self.tasks.finish(self.course, {'note_task': self.key}, {'title': '重排', 'body': '原理先后顺序调整，相关引用一起更新。',
            'references': ['s'], 'file_sources': [{'file': filename, 'references': ['s']}]}, 'reorder-proposal')
        by_module = {row['module_id']: row for row in result['documents']}
        self.assertEqual(by_module[first['module_id']]['source_refs'], ['s'])
        self.assertEqual(by_module[second['module_id']]['source_refs'], ['s2'])
        self.assertIn('[1.2 读取等待]', by_module[second['module_id']]['markdown'])
        self.assertEqual(next(row for row in self.notes.knowledge_notes(self.course['id']) if row['note_id'] == second['note_id'])['markdown'], untouched)

    async def test_published_source_version_or_ambiguous_binding_stops_before_file_work(self):
        from unittest.mock import patch
        await self.published_pair()
        bindings = self.notes.repository_sources(self.course['sources'])
        self.course['sources'].append({'id': 'alias', 'title': '合成别名', 'revision': 'v1'})
        with patch.object(self.notes, 'repository_sources', return_value={**bindings, 'alias': bindings['s']}):
            with self.assertRaisesRegex(AgentError, 'knowledge_reference_changed'):
                await self.tasks.begin(self.course)
        self.course['sources'].pop()
        self.course['sources'][0]['revision'] = 'changed-version'
        with self.assertRaisesRegex(AgentError, 'knowledge_reference_changed'):
            await self.tasks.begin(self.course)
        self.assertEqual((await self.tasks.get(self.key))['status'], 'queued')

    async def test_published_body_evidence_keeps_exact_reference_and_rejects_changed_evidence(self):
        plan = (await self.summary.outline(self.course))[0]
        record = {'kind': 'web', 'representation': 'body', 'content': '官方正文的完整限定。'}
        await self.archive.put('evidence', 'web-body', record)
        self.course['evidence_refs'] = ['web-body']
        self.notes.core.publish(self.course['id'], [{'note_id': plan['note_id'], 'module_id': plan['module_id'],
            'expected_head': None, 'markdown': '# 网页机制\n\n## 1 机制\n\n<a id="k-web"></a>\n### 1.1 限定\n官方正文的完整限定。\n',
            'sources': [], 'bindings': [{'knowledge_id': 'k', 'anchor': 'k-web'}], 'evidence': [{'id': 'web-body', **record}]}],
            operation_id='web-published', allowed_sources={})
        context = await self.summary.context(self.course)
        self.assertEqual(context['published'][0]['source_refs'], ['web-body'])
        self.assertNotIn('source_refs', self.notes.knowledge_notes(self.course['id'])[0])
        await self.archive.put('evidence', 'web-body', {**record, 'content': '变化正文'})
        with self.assertRaisesRegex(AgentError, 'knowledge_reference_changed'):
            await self.summary.context(self.course)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.course.update(completed_units=[], analysis_refs={'s': ['analysis']}, unit_attempt_refs=[])
        await self.archive.put('analyses', 'analysis', {'concepts': self.concepts})
        self.services = SimpleNamespace(memory=self.memory, mcp=SyntheticMCP(self.root / 'mcp'))
        self.tasks = NoteTasks(self.archive, self.services)
        await self.tasks.create(self.course, {'title': '整理读取等待', 'body': '保留前提与示例。'}, 'activity')
        self.key = self.course['active_note_task']

    async def finish(self, course, job, arguments, reference):
        task = await self.tasks.get(self.key)
        arguments = {**arguments, 'file_sources': [
            {'file': filename, 'references': ['s']} for filename in task['drafts']
            if task['drafts'][filename] != task['bases'].get(task['paths'][filename])]}
        return await self.tasks.finish(course, job, arguments, reference)

    async def working(self):
        task = await self.tasks.begin(self.course)
        filename = next(iter(task['paths']))
        module = task['paths'][filename]
        body = '# 等待与恢复\n\n## 目录\n\n## 1 读取等待\n\n上位说明。\n\n<a id="' + task['bindings'][module]['k'] + '"></a>\n### 1.1 读取间隔\n\n保留原文中的Read Timeout及完整限定条件。\n'
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': body}, 'write')
        return task

    async def test_teaching_complete_and_deferred_task_do_not_publish_or_create_memory(self):
        self.assertEqual(self.course['completed_units'], [self.unit_id])
        await self.tasks.defer(self.course)
        self.assertNotIn('active_note_task', self.course)
        self.assertEqual((await self.tasks.listing(self.course))[0]['status'], 'deferred')
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        self.assertEqual((await self.summary.preview(self.course))['documents'], [])

    async def test_new_module_moves_existing_knowledge_and_keeps_per_file_sources(self):
        await self.working()
        self.course['sources'].append({'id': 's2', 'title': '另一原资料', 'revision': 'v2'})
        self.notes.source_bodies['s2'] = '# 另一原文\n另一个来源的明确表述。'
        task = await self.tasks.get(self.key)
        old_file, old_module = next(iter(task['paths'].items()))
        anchor = task['bindings'][old_module]['k']
        workspace = self.services.mcp.workspace(task)
        new_body = '# 独立机制模块\n\n## 1 机制\n\n<a id="' + anchor + '"></a>\n### 1.1 读取等待\n\n另一原资料完整表述。\n'
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(workspace / 'mechanism.md'), 'content': new_body}, 'new-file')
        task = await self.tasks.get(self.key)
        new_module = task['paths']['mechanism.md']
        with self.assertRaisesRegex(AgentError, 'invalid_output'):
            await self.finish(self.course, {'note_task': self.key}, {'title': '重复锚点', 'body': '归属待明确', 'references': ['s']}, 'ambiguous-owner')
        self.assertFalse((await self.summary.preview(self.course))['documents'])
        stub = '# 原模块\n\n## 1 知识关联\n\n[1.1 读取等待](bilinote://note/knowledge-' + new_module + '#' + anchor + ')\n'
        await self.tasks.invoke(self.course, {'note_task': self.key}, 'write_file',
            {'path': str(workspace / old_file), 'content': stub}, 'old-link')
        result = await self.tasks.finish(self.course, {'note_task': self.key}, {'title': '按主题拆分', 'body': '保留原模块关联，机制独立成篇。',
            'references': ['s', 's2'], 'file_sources': [{'file': old_file, 'references': ['s']},
                                                     {'file': 'mechanism.md', 'references': ['s2']}]}, 'split')
        self.assertEqual(len(result['documents']), 2)
        by_module = {row['module_id']: row for row in result['documents']}
        self.assertEqual(by_module[old_module]['source_refs'], ['s'])
        self.assertEqual(by_module[new_module]['source_refs'], ['s2'])
        self.assertEqual(by_module[new_module]['bindings'], [{'knowledge_id': 'k', 'anchor': anchor}])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])

    async def test_mcp_output_becomes_proposal_and_repeated_read_never_invokes_model(self):
        await self.working()
        result = await self.finish(self.course, {'note_task': self.key},
            {'title': '整理完成', 'body': '新知识位于读取等待章，示例重心保持。', 'references': ['s']}, 'finish')
        self.assertEqual(len(result['documents']), 1)
        self.assertIn('Read Timeout', result['documents'][0]['markdown'])
        self.assertEqual(self.notes.knowledge_notes(self.course['id']), [])
        self.assertEqual((await self.tasks.get(self.key))['status'], 'proposed')

    async def test_a_newer_proposal_prevents_overwriting_the_original_baseline(self):
        await self.working()
        await self.draft()
        with self.assertRaisesRegex(AgentError, 'stale_summary'):
            await self.finish(self.course, {'note_task': self.key}, {'title': '完成', 'body': '变更', 'references': ['s']}, 'finish')
        self.assertIn('读取等待约束', (await self.summary.preview(self.course))['documents'][0]['markdown'])

    async def test_fabricated_personal_error_is_rejected_and_draft_survives(self):
        await self.working()
        with self.assertRaisesRegex(AgentError, 'assessment_required'):
            await self.finish(self.course, {'note_task': self.key}, {'title': '完成', 'body': '变更', 'references': ['s'],
                'personal_errors': [{'knowledge_id': 'k', 'attempt_id': 'not-a-real-error'}]}, 'finish')
        self.assertTrue((await self.tasks.get(self.key))['drafts'])

    async def test_an_uncertain_file_operation_blocks_deferral(self):
        await self.archive.put('mcp-operations', 'uncertain', {'status': 'uncertain', 'task_id': self.key})
        with self.assertRaisesRegex(AgentError, 'mcp_operation_uncertain'):
            await self.tasks.defer(self.course)
        self.assertEqual(self.course['active_note_task'], self.key)

    async def test_saved_operation_recovers_drafts_when_task_save_was_interrupted(self):
        await self.working()
        task = await self.tasks.get(self.key)
        task['drafts'] = {}
        await self.archive.put('note-tasks', self.key, task)
        self.assertTrue((await self.tasks.get(self.key))['drafts'])

    async def test_proposal_saved_before_task_marker_can_finish_without_overwriting_a_newer_edit(self):
        await self.working()
        arguments = {'title': '完成', 'body': '保留条件和示例。', 'references': ['s']}
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'note-tasks' and value['status'] == 'proposed'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.finish(self.course, {'note_task': self.key}, arguments, 'finish')
        saved = await self.summary.preview(self.course)
        self.assertEqual(len(saved['documents']), 1)
        self.store.fail = None
        result = await self.finish(self.course, {'note_task': self.key}, arguments, 'finish')
        self.assertEqual(result['documents'][0]['revision'], saved['documents'][0]['revision'])
        self.assertEqual((await self.tasks.get(self.key))['status'], 'proposed')
