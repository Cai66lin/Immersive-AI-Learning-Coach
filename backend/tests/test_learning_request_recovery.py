"""精确恢复与每次实际发送证据；模拟模型。"""

from copy import deepcopy
import asyncio
from unittest.mock import patch
from learning_cost_test_support import LearningFixture
from agent import analysis_requests, input_projection
from agent.contracts import AgentError, canonical, identity
from agent.archive import Archive
from agent.graph import Program
from agent.model import Model


class RecoveryTests(LearningFixture):
    async def test_saved_verification_finish_can_fetch_evidence_without_repeating_saved_model(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from agent.note_tasks import NoteTasks
        from agent.model import tool_response
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course['learning_tools'] = {**course['learning_tools'], 'enabled': True, 'web': True, 'memory': False}
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理条件', 'body': '已存课堂证据'}, 'verify-task')
        task = await tasks.begin(course)
        unit = await archive.get('units', task['unit_id'])
        knowledge = unit['concept_ids'][0]
        filename, module = next(iter(task['paths'].items()))
        body = '# 主题\n\n## 1 条件\n\n<a id="' + task['bindings'][module][knowledge] + '"></a>\n### 1.1 条件\n待核对的完整工作稿。\n'
        await tasks.invoke(course, {'note_task': key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': body}, 'verify-write')
        issue = {'id': 'verify-scope', 'question': '实际适用前提是什么？', 'basis': '需取得原始正文。',
                 'knowledge_ids': [knowledge], 'source_refs': unit['source_ids']}
        await tasks.summary.draft(course, unit, [], [], 'verify-issue', [issue])
        selected = await tasks.summary.decide_dispute(course, {'dispute_id': issue['id'], 'decision': 'verify'})
        course['knowledge_verification'] = {'issue': selected, 'request_id': 'user-verify',
            'return': {name: deepcopy(course[name]) for name in ('phase', 'status', 'activity_ref', 'protocol_ref',
                'unit_index', 'unit_activity_count', 'unit_attempt_refs') if name in course}}
        course = await archive.publish(course, 'verify-setup', 'synthetic')
        program = Program(self.services)
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda _: None)
        state = {'course_id': course['id'], 'observation': program.begin_observation(course),
                 **await program.plan_notes(archive, course)}
        arguments = {'title': '核对后的修订', 'body': '实际依据及修订位置',
            'references': unit['source_ids'], 'file_sources': [{'file': filename, 'references': unit['source_ids']}],
            'disputes': []}
        with patch.object(self.services.model, 'complete', new_callable=AsyncMock,
                          return_value=tool_response('collect_summary', arguments)) as model:
            state.update(await program.call(state, runtime))
        self.assertEqual(model.await_count, 1)
        original_response = deepcopy(state['response'])
        original_call = deepcopy(await archive.get('calls', original_response['receipt']))
        frozen = deepcopy(state['job'])
        with patch.object(self.services.model, 'complete', side_effect=AssertionError('禁止重发完整请求')), \
             patch.object(self.services.mcp, 'invoke', side_effect=AssertionError('禁止重做文件操作')):
            state.update(await program.call(state, runtime))
            self.assertEqual(state['response'], original_response)
            state.update(await program.apply(state, runtime))
        self.assertEqual(state['failed'], 'teaching_evidence_required')
        self.assertEqual(state['failure_detail']['signature']['errors'],
                         [canonical({'path': [], 'type': 'teaching_evidence_required'})])
        self.assertEqual(state['failure_detail']['tool_error']['path'], ['file_sources'])
        self.assertEqual(frozen['prepared_request'], state['job']['prepared_request'])
        state.update(await program.correct(state, runtime))
        fetched = {'items': [{'kind': 'web', 'representation': 'body', 'content': '原始正文及完整适用前提。' * 6000,
                             'url': 'https://example.com/official'}]}
        self.services.external_tools = SimpleNamespace(execute=AsyncMock(return_value=fetched))
        with patch.object(self.services.model, 'complete', new_callable=AsyncMock,
                          return_value=tool_response('fetch_web', {'url': 'https://example.com/official'})):
            state.update(await program.call(state, runtime))
        state.update(await program.apply(state, runtime))
        self.assertEqual(self.services.external_tools.execute.await_count, 1)
        saved = await archive.course()
        evidence_id = saved['evidence_refs'][-1]
        self.assertEqual((await archive.get('evidence', evidence_id))['representation'], 'body')
        import json
        projected = json.loads(state['messages'][-1]['content'])['evidence'][0]
        self.assertEqual(projected['content'], fetched['items'][0]['content'][:12000])
        self.assertEqual(projected['next_offset'], 12000)
        self.assertEqual((await archive.get('evidence', evidence_id))['content'], fetched['items'][0]['content'])
        references = [*unit['source_ids'], evidence_id]
        with patch.object(self.services.model, 'complete', new_callable=AsyncMock,
                          return_value=tool_response('collect_summary', {**arguments, 'references': references,
                              'file_sources': [{'file': filename, 'references': references}]})):
            state.update(await program.call(state, runtime))
        state.update(await program.apply(state, runtime))
        result = await tasks.summary.preview(await archive.course())
        self.assertEqual(result['disputes'][0]['status'], 'awaiting_confirmation')
        self.assertEqual(result['disputes'][0]['verified_sources'], [evidence_id])
        self.assertEqual(len(result['documents']), 1)
        self.assertEqual(await archive.get('calls', original_response['receipt']), original_call)
        self.assertEqual(await tasks.summary.note_call('knowledge_notes', course['id']), [])

    async def test_saved_dispute_response_recovers_without_model_or_file_resend(self):
        import json
        from agent.knowledge_summary import KnowledgeSummary
        view = await self.prepare()
        original = self.services.model.complete
        async def complete(*args, **kwargs):
            response = await original(*args, **kwargs)
            function = response['message']['tool_calls'][0]['function']
            if args[3].get('note_task') and function['name'] == 'collect_summary':
                payload = args[3]['note_task']
                arguments = json.loads(function['arguments'])
                arguments['disputes'] = [{'id': 'scope-issue', 'question': '适用条件是否完整？',
                    'basis': '需要本人决定后取得原始依据。', 'knowledge_ids': payload['unit']['concept_ids'],
                    'source_refs': payload['unit']['source_ids']}]
                function['arguments'] = canonical(arguments)
            return response
        with patch.object(self.services.model, 'complete', side_effect=complete), \
             patch.object(KnowledgeSummary, 'draft', side_effect=AgentError('source_denied')):
            for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                           {'action': 'continue'}, {'text': '本人应用'}, {'action': 'continue'}):
                view = await self.resume(view, answer=answer)
        self.assertEqual((view['status'], view['failure']), ('failed', 'source_denied'))
        archive = Archive(self.store, view['id'])
        before = await archive.course()
        prior = {row['receipt']: deepcopy(await archive.get('calls', row['receipt'])) for row in before['usage']}
        with patch.object(self.services.model, 'complete', side_effect=AssertionError('禁止重发模型')), \
             patch.object(self.services.mcp, 'invoke', side_effect=AssertionError('禁止重复文件操作')):
            recovered = await self.resume(view, kind='continue')
        saved = await archive.course()
        self.assertEqual((recovered['status'], recovered['activity']['kind']), ('waiting', 'summary'))
        self.assertEqual(len(recovered['knowledge_summary']['disputes']), 1, canonical({
            'before': {key: before.get(key) for key in ('active_note_task', 'correction_request', 'uncertain_call', 'pending_result_ref')},
            'after': {key: saved.get(key) for key in ('active_note_task', 'correction_request', 'uncertain_call', 'pending_result_ref')},
            'tasks': [row.value.get('status') for row in await self.store.asearch(archive.namespace('note-tasks'), limit=100)]}))
        self.assertEqual(recovered['knowledge_summary']['documents'], [])
        self.assertEqual(saved['usage'], before['usage'])
        self.assertNotIn('correction_request', saved)
        self.assertEqual({key: await archive.get('calls', key) for key in prior}, prior)

    async def test_completed_notes_response_is_reused_after_memory_withdrawal_without_new_send(self):
        from test_learning_agent_graph import GraphTests
        program, runtime, archive, state, memory, key = await GraphTests.notes_memory_fixture(self)
        frozen = deepcopy(state)
        prior = {row.key: deepcopy(row.value) for row in await self.store.asearch(archive.namespace('calls'), limit=100)}
        with patch.object(self.services.model, 'complete', wraps=self.services.model.complete) as complete:
            first = await program.call(state, runtime)
            self.assertEqual(first['route'], 'apply')
            await self.services.memory.change(self.store, 'withdraw-completed-memory', memory_id=memory['id'],
                expected_revision=memory['revision'], delete=True)
            again = await program.call(state, runtime)
        self.assertEqual(complete.await_count, 1)
        self.assertEqual(first['response'], again['response'])
        self.assertEqual(state, frozen)
        receipts = await self.store.asearch(archive.namespace('calls'), limit=100)
        current = {row.key: row.value for row in receipts}
        self.assertEqual(len(current), len(prior) + 1)
        self.assertEqual({key: current[key] for key in prior}, prior)
        self.assertEqual(current[first['response']['receipt']]['status'], 'complete')

    async def feedback_content_fixture(self):
        from types import SimpleNamespace
        import json
        view = await self.prepare()
        view = await self.resume(view, answer={'action': 'continue'})
        view = await self.resume(view, answer={'action': 'continue'})
        archive = Archive(self.store, view['id'])
        original = self.services.model.complete
        sent = []
        async def complete(*args, **kwargs):
            sent.append(deepcopy(args[0]))
            response = await original(*args, **kwargs)
            call = response['message']['tool_calls'][0]['function']
            arguments = json.loads(call['arguments'])
            arguments['body'] = ('你选了 ' + chr(64 + len(sent)) + '，理解正确。' if len(sent) <= 3 else
                                 '你选择的“把输入、步骤与结果对应起来”符合题目条件。')
            call['arguments'] = canonical(arguments)
            return response
        binding = patch.object(self.services.model, 'complete', side_effect=complete)
        binding.start()
        self.addCleanup(binding.stop)
        failed = await self.resume(view, answer={'selected': 'apply'})
        self.assertEqual((failed['status'], failed['failure'], len(sent)), ('paused', 'monitoring_waiting', 3))
        before = await archive.course()
        calls = {row['receipt']: await archive.get('calls', row['receipt']) for row in before['usage']}
        monitor = await self.services.monitor(archive, before)
        self.assertEqual(monitor.status()['correction']['error_count'], 3)
        event = monitor.status()['event']
        await monitor.decision(event['id'], event['revision'], 'continue_observe', 'feedback-observe')
        program = Program(self.services)
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda _: None)
        state = {'course_id': before['id'], 'observation': program.begin_observation(before)}
        state.update(await program.plan(state, runtime))
        self.assertEqual(state['response'], calls[before['uncertain_call']]['response'])
        state.update(await program.apply(state, runtime))
        self.assertEqual((state['route'], state['failed']), ('correct', 'option_content_required'))
        self.assertEqual(state['failure_detail']['tool_error']['path'], ['body'])
        state.update(await program.correct(state, runtime))
        self.assertEqual((len(sent), monitor.status()['correction']['error_count']), (3, 3))
        return program, runtime, archive, state, sent, before, calls

    async def test_feedback_content_monitoring_resume_reuses_original_result_and_preserves_count(self):
        program, runtime, archive, state, sent, before, calls = await self.feedback_content_fixture()
        state.update(await program.call(state, runtime))
        result = await program.apply(state, runtime)
        self.assertEqual((len(sent), result['route']), (4, 'phase_complete'))
        saved = await archive.course()
        self.assertEqual(len(saved['usage']), len(before['usage']) + 1)
        self.assertEqual(saved['attempt_refs'], before['attempt_refs'])
        self.assertEqual(len(saved['activity_refs']), len(before['activity_refs']) + 1)
        self.assertNotIn(before['uncertain_call'], saved['applied_receipts'])
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)
        for key, row in calls.items():
            self.assertEqual(await archive.get('calls', key), row)
        following = await program.plan({'course_id': before['id']}, runtime)
        self.assertNotEqual(following.get('response', {}).get('receipt'), before['uncertain_call'])

    async def test_feedback_content_saved_correction_survives_pause(self):
        program, runtime, archive, state, sent, before, calls = await self.feedback_content_fixture()
        await archive.put('control', 'pause', {'requested': True})
        paused = await program.call(state, runtime)
        self.assertEqual((paused['response']['error'], len(sent)), ('paused', 3))
        await archive.put('control', 'pause', {'requested': False})
        state.update(await program.call(state, runtime))
        complete = deepcopy(state['response'])
        await archive.put('control', 'pause', {'requested': True})
        await program.apply(state, runtime)
        self.assertEqual((await archive.course())['uncertain_call'], before['uncertain_call'])
        await archive.put('control', 'pause', {'requested': False})
        state.update(await program.plan({'course_id': before['id']}, runtime))
        self.assertEqual(state['response'], complete)
        await program.apply(state, runtime)
        self.assertEqual(len(sent), 4)
        self.assertNotIn('correction_request', await archive.course())

    async def test_feedback_content_publish_failure_reuses_complete_correction(self):
        program, runtime, archive, state, sent, before, calls = await self.feedback_content_fixture()
        state.update(await program.call(state, runtime))
        publish = Archive.publish
        async def fail(owner, course, request_id, event, *args, **kwargs):
            if event == 'tool_result_saved':
                raise AgentError('save_failed')
            return await publish(owner, course, request_id, event, *args, **kwargs)
        with patch.object(Archive, 'publish', new=fail):
            result = await program.apply(state, runtime)
        self.assertEqual(result['response']['error'], 'save_failed')
        self.assertEqual((await archive.course())['uncertain_call'], before['uncertain_call'])
        state.update(await program.plan({'course_id': before['id']}, runtime))
        await program.apply(state, runtime)
        saved = await archive.course()
        self.assertEqual((len(sent), len(saved['activity_refs'])), (4, len(before['activity_refs']) + 1))
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)

    async def knowledge_scope_fixture(self, repeat_invalid=False):
        from types import SimpleNamespace
        from agent.model import tool_response
        view = await self.prepare()
        program = Program(self.services)
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda _: None)
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(unit_activity_count=1, activity_ref=None, status='running')
        course = await archive.publish(course, 'scope-reading-complete', '合成阅读继续')
        state = {'course_id': course['id'], 'observation': program.begin_observation(course)}
        state.update(await program.plan(state, runtime))
        unit = state['job']['payload']['unit']
        sent = []
        async def complete(*args, **kwargs):
            sent.append(deepcopy(args[0]))
            ids = [*unit['concept_ids'], f'其他单元知识{len(sent)}'] if len(sent) == 1 or repeat_invalid else unit['concept_ids']
            return tool_response('show_example', {'title': '合成示例', 'body': '只读示例，并未执行。',
                'knowledge_ids': ids, 'references': unit['source_ids']})
        binding = patch.object(self.services.model, 'complete', side_effect=complete)
        binding.start()
        self.addCleanup(binding.stop)
        state.update(await program.call(state, runtime))
        original = deepcopy(state['response'])
        before = await archive.course()
        before.update(status='failed', failure='source_denied', uncertain_call=original['receipt'])
        await archive.publish(before, 'historical-scope-failure', '合成原失败停点')
        recovered = await program.plan({'course_id': course['id']}, runtime)
        self.assertEqual(recovered['response'], original)
        self.assertEqual(len(sent), 1)
        state.update(recovered)
        state.update(await program.apply(state, runtime))
        self.assertEqual((state['route'], state['failed']), ('correct', 'invalid_output'))
        return program, runtime, archive, state, sent, original, before

    async def test_saved_scope_failure_reuses_response_and_retires_parent_only_after_commit(self):
        program, runtime, archive, state, sent, original, before = await self.knowledge_scope_fixture()
        state.update(await program.correct(state, runtime))
        self.assertEqual((await archive.course())['uncertain_call'], original['receipt'])
        state.update(await program.call(state, runtime))
        result = await program.apply(state, runtime)
        self.assertEqual((len(sent), result['route']), (2, 'phase_complete'))
        saved = await archive.course()
        self.assertEqual(len(saved['activity_refs']), len(before['activity_refs']) + 1)
        self.assertEqual(saved['attempt_refs'], before['attempt_refs'])
        self.assertEqual(len(saved['usage']), len(before['usage']) + 2)
        self.assertEqual(len(saved['usage']), len({row['receipt'] for row in saved['usage']}))
        self.assertNotIn(original['receipt'], saved['applied_receipts'])
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)
        self.assertEqual(len((await archive.get('calls', original['receipt']))['attempt_refs']), 1)
        following = await program.plan({'course_id': state['course_id']}, runtime)
        self.assertNotEqual(following.get('response', {}).get('receipt'), original['receipt'])

    async def test_scope_correction_pause_reuses_both_unsent_and_complete_request(self):
        program, runtime, archive, state, sent, original, before = await self.knowledge_scope_fixture()
        state.update(await program.correct(state, runtime))
        await archive.put('control', 'pause', {'requested': True})
        paused = await program.call(state, runtime)
        self.assertEqual((paused['response']['error'], len(sent)), ('paused', 1))
        await archive.put('control', 'pause', {'requested': False})
        state.update(await program.plan({'course_id': state['course_id']}, runtime))
        state.update(await program.call(state, runtime))
        complete = deepcopy(state['response'])
        await archive.put('control', 'pause', {'requested': True})
        await program.apply(state, runtime)
        self.assertEqual((await archive.course())['uncertain_call'], original['receipt'])
        await archive.put('control', 'pause', {'requested': False})
        state.update(await program.plan({'course_id': state['course_id']}, runtime))
        self.assertEqual(state['response'], complete)
        await program.apply(state, runtime)
        self.assertEqual(len(sent), 2)
        self.assertNotIn('correction_request', await archive.course())

    async def test_scope_correction_save_failure_keeps_original_pointer_and_reuses_complete_result(self):
        program, runtime, archive, state, sent, original, before = await self.knowledge_scope_fixture()
        state.update(await program.correct(state, runtime))
        state.update(await program.call(state, runtime))
        publish = Archive.publish
        async def fail(owner, course, request_id, event, *args, **kwargs):
            if event == 'tool_result_saved':
                raise AgentError('save_failed')
            return await publish(owner, course, request_id, event, *args, **kwargs)
        with patch.object(Archive, 'publish', new=fail):
            result = await program.apply(state, runtime)
        self.assertEqual(result['response']['error'], 'save_failed')
        self.assertEqual((await archive.course())['uncertain_call'], original['receipt'])
        state.update(await program.plan({'course_id': state['course_id']}, runtime))
        await program.apply(state, runtime)
        saved = await archive.course()
        self.assertEqual((len(sent), len(saved['activity_refs'])), (2, len(before['activity_refs']) + 1))
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)

    async def test_scope_error_values_do_not_reset_three_error_monitoring(self):
        program, runtime, archive, state, sent, original, before = await self.knowledge_scope_fixture(repeat_invalid=True)
        signatures = [deepcopy(state['failure_detail']['signature'])]
        for _ in range(2):
            state.update(await program.correct(state, runtime))
            state.update(await program.call(state, runtime))
            state.update(await program.apply(state, runtime))
            signatures.append(deepcopy(state['failure_detail']['signature']))
        stopped = await program.correct(state, runtime)
        self.assertEqual((len(sent), stopped['response']['error']), (3, 'monitoring_waiting'))
        self.assertTrue(all(value == signatures[0] for value in signatures))
        saved = await archive.course()
        self.assertEqual(saved['activity_refs'], before['activity_refs'])
        self.assertEqual(saved['attempt_refs'], before['attempt_refs'])
        self.assertEqual(saved['uncertain_call'], original['receipt'])

    async def interrupted_lookup(self, mode, initial_error=True):
        from agent.model import tool_response
        from langgraph.errors import NodeCancelledError
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        source_id = (await archive.course())['sources'][0]['id']
        original_complete, original_publish, original_execute = self.services.model.complete, Archive.publish, Program.execute
        sent, lookups = [], []
        cut = []
        lookup_at = 2 if initial_error else 1
        async def complete(messages, *args, **kwargs):
            sent.append(deepcopy(messages))
            if initial_error and len(sent) == 1:
                return tool_response('assessments', {})
            if len(sent) == lookup_at:
                return tool_response('read_source', {'source_id': source_id})
            return await original_complete(messages, *args, **kwargs)
        async def execute(owner, current_archive, course, name, *args, **kwargs):
            if name == 'read_source':
                lookups.append(name)
            return await original_execute(owner, current_archive, course, name, *args, **kwargs)
        async def publish(owner, course, request_id, event, *args):
            stop_event = 'correction_prepared' if mode == 'intent_save_failed' else 'progress_saved'
            if not cut and len(sent) == lookup_at and event == stop_event:
                cut.append(True)
                if mode != 'checkpoint_gap':
                    raise AgentError('save_failed')
                await original_publish(owner, course, request_id, event, *args)
                raise asyncio.CancelledError()
            return await original_publish(owner, course, request_id, event, *args)
        with patch.object(self.services.model, 'complete', side_effect=complete), \
                patch.object(Archive, 'publish', new=publish), patch.object(Program, 'execute', new=execute):
            if mode == 'checkpoint_gap':
                with self.assertRaises(NodeCancelledError):
                    await self.resume(view, answer={'action': 'continue'})
                result = await self.graph.ainvoke(None, {**self.config, 'recursion_limit': 24})
                restored = result['public']
            else:
                failed = await self.resume(view, answer={'action': 'continue'})
                self.assertEqual(failed['failure'], 'save_failed')
                restored = await self.resume(failed, kind='continue')
        self.assertTrue(cut)
        self.assertEqual((len(sent), len(lookups), restored['status']), (lookup_at + 1, 1, 'waiting'))
        self.assertTrue(any(message.get('role') == 'tool' and 'next_offset' in message.get('content', '')
                            for message in sent[-1]))
        self.assertNotIn('correction_request', await archive.course())

    async def test_lookup_checkpoint_gap_restores_post_tool_messages_without_new_lookup(self):
        await self.interrupted_lookup('checkpoint_gap')

    async def test_lookup_progress_save_failure_restores_post_tool_messages_without_new_lookup(self):
        await self.interrupted_lookup('save_failed')

    async def test_lookup_continuation_intent_save_failure_reuses_original_tool_result(self):
        await self.interrupted_lookup('intent_save_failed')

    async def test_normal_lookup_uses_the_same_durable_continuation_without_a_correction(self):
        await self.interrupted_lookup('checkpoint_gap', initial_error=False)

    async def unknown_response_fixture(self, repeat_invalid=False, invalid_rounds=1):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        state.update(await program.plan(state, runtime))
        original = self.services.model.complete
        sent = []
        async def complete(*args, **kwargs):
            sent.append(1)
            response = await original(*args, **kwargs)
            if len(sent) <= invalid_rounds or repeat_invalid:
                response['message']['tool_calls'][0]['function'].update(name='assessments', arguments='{}')
            return response
        binding = patch.object(self.services.model, 'complete', side_effect=complete)
        binding.start()
        self.addCleanup(binding.stop)
        first = await program.call(state, runtime)
        response = deepcopy(first['response'])
        course = await archive.course()
        course['uncertain_call'] = response['receipt']
        await archive.publish(course, 'synthetic-original-failure', '合成原失败指针')
        receipt = await archive.get('calls', response['receipt'])
        recovered = analysis_requests.recover({}, receipt, response['receipt'], course['model_revision'])
        again = await program.call({**state, **recovered}, runtime)
        self.assertEqual(again['response'], response)
        self.assertEqual(len(sent), 1)
        state.update(recovered)
        state.update(again)
        state.update(await program.apply(state, runtime))
        self.assertEqual(state['failed'], 'unknown_tool')
        return program, runtime, archive, state, sent, response

    async def test_saved_unknown_tool_response_is_reused_before_one_new_correction(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        state.update(await program.correct(state, runtime))
        link = (await archive.course())['correction_request']
        self.assertEqual(link['source_receipt'], response['receipt'])
        state.update(await program.call(state, runtime))
        applied = await program.apply(state, runtime)
        self.assertEqual((len(sent), applied['route']), (2, 'phase_complete'))
        saved = await archive.course()
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)
        self.assertNotIn(response['receipt'], saved['applied_receipts'])
        self.assertEqual((await archive.get('calls', response['receipt']))['response'], response)
        self.assertEqual(len((await archive.get('calls', response['receipt']))['attempt_refs']), 1)
        self.assertEqual(len(saved['usage']), 2)
        following = await program.plan({**state, **applied}, runtime)
        self.assertNotEqual(following.get('response', {}).get('receipt'), response['receipt'])

    async def test_unsent_correction_survives_pause_without_recorrecting(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        state.update(await program.correct(state, runtime))
        link = deepcopy((await archive.course())['correction_request'])
        await archive.put('control', 'pause', {'requested': True})
        paused = await program.call(state, runtime)
        self.assertEqual(paused['response']['error'], 'paused')
        self.assertEqual(len(sent), 1)
        self.assertEqual((await archive.course())['uncertain_call'], response['receipt'])
        await archive.put('control', 'pause', {'requested': False})
        resumed = await program.plan({'course_id': state['course_id']}, runtime)
        self.assertEqual(resumed['job'], state['job'])
        self.assertEqual((await archive.course())['correction_request'], link)
        resumed.update(await program.call({**state, **resumed}, runtime))
        await program.apply({**state, **resumed}, runtime)
        self.assertEqual(len(sent), 2)
        self.assertNotIn('uncertain_call', await archive.course())

    async def test_complete_correction_is_reused_after_pause_before_apply(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        state.update(await program.correct(state, runtime))
        state.update(await program.call(state, runtime))
        await archive.put('control', 'pause', {'requested': True})
        await program.apply(state, runtime)
        paused = await archive.course()
        self.assertEqual(paused['uncertain_call'], response['receipt'])
        self.assertTrue(paused['pending_result_ref'])
        await archive.put('control', 'pause', {'requested': False})
        resumed = await program.plan({'course_id': state['course_id']}, runtime)
        self.assertEqual(resumed['response'], state['response'])
        await program.apply({**state, **resumed}, runtime)
        self.assertEqual(len(sent), 2)
        self.assertNotIn('correction_request', await archive.course())

    async def test_correction_intent_publish_failure_reuses_the_same_context(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        original = Archive.publish
        async def fail(owner, course, request_id, event, *args, **kwargs):
            if event == 'correction_prepared':
                raise AgentError('save_failed')
            return await original(owner, course, request_id, event, *args, **kwargs)
        with patch.object(Archive, 'publish', new=fail):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await program.correct(state, runtime)
        marker = identity([state['job']['operation'], state['job']['targets'][0]])
        context_ref = (await archive.get('corrections', marker))['context_ref']
        self.assertEqual(len(sent), 1)
        self.assertEqual((await archive.course())['uncertain_call'], response['receipt'])
        state.update(await program.correct(state, runtime))
        self.assertEqual((await archive.course())['correction_request']['context_ref'], context_ref)
        state.update(await program.call(state, runtime))
        await program.apply(state, runtime)
        self.assertEqual(len(sent), 2)

    async def test_correction_result_publish_failure_preserves_recovery_evidence(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        state.update(await program.correct(state, runtime))
        state.update(await program.call(state, runtime))
        original = Archive.publish
        async def fail(owner, course, request_id, event, *args, **kwargs):
            if event == 'progress_saved':
                raise AgentError('save_failed')
            return await original(owner, course, request_id, event, *args, **kwargs)
        with patch.object(Archive, 'publish', new=fail):
            failed = await program.apply(state, runtime)
        self.assertEqual(failed['response']['error'], 'save_failed')
        saved = await archive.course()
        self.assertEqual(saved['uncertain_call'], response['receipt'])
        self.assertIn('correction_request', saved)
        resumed = await program.plan({'course_id': state['course_id']}, runtime)
        await program.apply({**state, **resumed}, runtime)
        self.assertEqual(len(sent), 2)
        self.assertNotIn('uncertain_call', await archive.course())

    async def test_invalid_correction_continues_until_three_same_errors(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture(repeat_invalid=True)
        state.update(await program.correct(state, runtime))
        state.update(await program.call(state, runtime))
        state.update(await program.apply(state, runtime))
        state.update(await program.correct(state, runtime))
        self.assertEqual((len(sent), state['route']), (2, 'model'))
        state.update(await program.call(state, runtime))
        state.update(await program.apply(state, runtime))
        stopped = await program.correct(state, runtime)
        self.assertEqual((len(sent), stopped['route']), (3, 'notice'))
        self.assertEqual(stopped['response']['error'], 'monitoring_waiting')
        self.assertIn('correction_request', await archive.course())
        self.assertEqual((await archive.course())['uncertain_call'], response['receipt'])

    async def test_monitored_continue_reuses_three_saved_failures_and_retires_the_whole_chain(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture(invalid_rounds=3)
        failures = [deepcopy(response)]
        for _ in range(2):
            state.update(await program.correct(state, runtime))
            state.update(await program.call(state, runtime))
            failures.append(deepcopy(state['response']))
            state.update(await program.apply(state, runtime))
        stopped = await program.correct(state, runtime)
        self.assertEqual((len(sent), stopped['route']), (3, 'notice'))
        monitor = await self.services.monitor(archive, await archive.course())
        event = monitor.status()['event']
        await monitor.decision(event['id'], event['revision'], 'continue_observe', 'synthetic-continue')
        resumed = await program.correct(state, runtime)
        self.assertEqual(resumed['job']['correction'], 3)
        state.update(resumed)
        state.update(await program.call(state, runtime))
        applied = await program.apply(state, runtime)
        self.assertEqual((len(sent), applied['route']), (4, 'phase_complete'))
        saved = await archive.course()
        self.assertNotIn('uncertain_call', saved)
        self.assertNotIn('correction_request', saved)
        self.assertIsNone(monitor.status()['correction'])
        for failure in failures:
            self.assertEqual((await archive.get('calls', failure['receipt']))['response'], failure)
            self.assertNotIn(failure['receipt'], saved['applied_receipts'])
        self.assertEqual(len(saved['usage']), 4)

    async def test_different_schema_error_can_be_corrected_after_unknown_tool_without_repeating_original(self):
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        complete = self.services.model.complete
        async def malformed_second(*args, **kwargs):
            value = await complete(*args, **kwargs)
            if len(sent) == 2:
                value['message']['tool_calls'][0]['function'].update(arguments='{合成损坏JSON')
            return value
        with patch.object(self.services.model, 'complete', side_effect=malformed_second):
            state.update(await program.correct(state, runtime))
            self.assertIn('assessments', state['messages'][-1]['content'])
            state.update(await program.call(state, runtime))
            state.update(await program.apply(state, runtime))
            self.assertEqual((state['route'], state['failed']), ('correct', 'invalid_output'))
            state.update(await program.correct(state, runtime))
            self.assertIn('{合成损坏JSON', state['messages'][-1]['content'])
            monitor = await self.services.monitor(archive, await archive.course())
            self.assertEqual(monitor.status()['correction']['error_count'], 1)
            state.update(await program.call(state, runtime))
            applied = await program.apply(state, runtime)
        self.assertEqual((len(sent), applied['route']), (3, 'phase_complete'))
        self.assertEqual((await archive.get('calls', response['receipt']))['response'], response)
        self.assertNotIn('uncertain_call', await archive.course())

    async def test_memory_refresh_before_first_send_updates_the_same_correction_link(self):
        from agent.evidence import Evidence
        program, runtime, archive, state, sent, response = await self.unknown_response_fixture()
        course = await archive.course()
        course['learning_tools'] = {'version': 2, 'enabled': True, 'memory': True}
        await archive.publish(course, 'synthetic-memory-scope', '合成记忆授权')
        state.update(await program.correct(state, runtime))
        before = deepcopy((await archive.course())['correction_request'])
        refreshed = [*state['messages'], {'role': 'user', 'content': '仅采用已更正的合成记忆。'}]
        with patch.object(Evidence, 'refresh_messages', return_value=refreshed):
            result = await program.call(state, runtime)
        current = (await archive.course())['correction_request']
        self.assertEqual(current['source_receipt'], before['source_receipt'])
        self.assertNotEqual(current['receipt'], before['receipt'])
        self.assertEqual(current['receipt'], result['response']['receipt'])
        self.assertEqual(len(sent), 2)
        await program.apply({**state, **result}, runtime)
        self.assertNotIn('uncertain_call', await archive.course())
        self.assertNotIn('correction_request', await archive.course())

    async def test_compiled_teaching_recovery_retires_original_failed_pointer(self):
        import agent.graph as graph_module
        view = await self.prepare()
        original = self.services.model.complete
        sent = []
        async def complete(*args, **kwargs):
            sent.append(1)
            result = await original(*args, **kwargs)
            if len(sent) == 1:
                result['message']['tool_calls'][0]['function'].update(name='assessments', arguments='{}')
            return result
        with patch.object(self.services.model, 'complete', side_effect=complete):
            with patch.object(graph_module, 'KNOWN_TOOL_NAMES', graph_module.KNOWN_TOOL_NAMES | {'assessments'}):
                view = await self.resume(view, answer={'action': 'continue'})
            self.assertEqual(view['failure'], 'tool_denied')
            archive = Archive(self.store, view['id'])
            source = (await archive.course())['uncertain_call']
            original_response = deepcopy((await archive.get('calls', source))['response'])
            view = await self.resume(view, kind='continue')
            self.assertEqual((len(sent), view['status']), (2, 'waiting'))
            self.assertNotIn('uncertain_call', await archive.course())
            view = await self.resume(view, answer={'action': 'continue'})
            self.assertEqual((len(sent), view['status']), (3, 'waiting'))
            self.assertEqual((await archive.get('calls', source))['response'], original_response)
            self.assertNotIn(source, (await archive.course())['applied_receipts'])

    async def test_v2_complete_receipt_is_applied_without_second_send(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        state.update(await program.plan(state, runtime))
        first = await program.call(state, runtime)
        again = await program.call(state, runtime)
        self.assertEqual(first['response'], again['response'])
        receipt = await archive.get('calls', first['response']['receipt'])
        self.assertEqual(len(receipt['attempt_refs']), 1)
        self.assertEqual(receipt['resume_context']['job'], state['job'])
        recovered = analysis_requests.recover({}, receipt, first['response']['receipt'], state['course']['model_revision'])
        self.assertEqual(recovered['messages'], state['messages'])
        changed = deepcopy(receipt)
        changed['resume_context']['job']['prepared_request']['evidence']['fingerprint'] = 'changed'
        self.assertIsNone(analysis_requests.recover({}, changed, first['response']['receipt'], state['course']['model_revision']))

    async def test_noncanonical_input_is_rejected(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        job = deepcopy(state['job'])
        job['request_format'] = 'analysis-single-section-v1'
        receipt = {'input': state['messages'], 'request_format': job['request_format'],
            'resume_context': {'job': job, 'model_revision': state['course']['model_revision']}}
        self.assertIsNone(analysis_requests.recover(state, receipt, 'historical', state['course']['model_revision']))
        with self.assertRaisesRegex(AgentError, 'learning_state_invalid'):
            analysis_requests.call_key(job, state['messages'])

    async def test_uncertain_retry_keeps_two_attempts_and_no_implicit_send(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        state.update(await program.plan(state, runtime))
        original = self.services.model.complete
        calls = []
        async def uncertain(*args, **kwargs):
            calls.append(1)
            await kwargs['on_send']()
            raise AgentError('request_uncertain')
        self.services.model.complete = uncertain
        first = await program.call(state, runtime)
        repeated = await program.call(state, runtime)
        self.assertEqual(len(calls), 1)
        self.assertEqual(repeated['response']['error'], 'request_uncertain')
        key = first['response']['receipt']
        receipt = await archive.get('calls', key)
        first_attempt = await archive.get('model-attempts', receipt['attempt_id'])
        from agent.resource_budget import ResourceBudget
        await ResourceBudget(archive, await archive.course()).confirm(receipt['attempt_id'])
        receipt['status'] = 'retry_confirmed'
        await archive.put('calls', key, receipt)
        self.services.model.complete = original
        await program.call(state, runtime)
        final = await archive.get('calls', key)
        self.assertEqual(len(set(final['attempt_refs'])), 2)
        self.assertEqual(await archive.get('model-attempts', first_attempt['attempt_id']), first_attempt)
        self.assertEqual((await archive.get('model-attempt-results', first_attempt['attempt_id']))['status'], 'uncertain')

    async def test_save_failure_before_intent_prevents_send(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        state.update(await program.plan(state, runtime))
        original = self.store.aput
        calls = []
        async def fail(store, namespace, key, value, **kwargs):
            if namespace[-1] == 'model-attempts':
                raise OSError('合成磁盘失败')
            return await original(namespace, key, value, **kwargs)
        async def complete(*args, **kwargs):
            calls.append(1)
        self.services.model.complete = complete
        with patch.object(type(self.store), 'aput', new=fail):
            with self.assertRaises(AgentError):
                await program.call(state, runtime)
        self.assertEqual(calls, [])

    async def test_frozen_request_mismatch_is_rejected(self):
        model = Model(self.settings)
        prepared = model.prepare([], [], 'analyse')
        with self.assertRaises(AgentError):
            await model.complete([{'role': 'user', 'content': '变更'}], [], 'analyse', {}, prepared=prepared)

    async def test_projected_raw_response_is_preserved_while_saved_analysis_restores_images(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        uri = 'https://example.invalid/resources/very-long-original-image-00000.png'
        path = self.root / '合成主题.md'
        path.write_text('# 合成主题\n![图](' + uri + ')', encoding='utf-8')
        course = await archive.course()
        course['sources'] = self.catalogue.snapshot([course['sources'][0]['id']])
        await archive.publish(course, 'synthetic-image', '合成图片来源')
        state.update(await program.plan(state, runtime))
        context = state['job']['input_context']
        marker = next(iter(context['resources']))
        response = await program.call(state, runtime)
        raw = response['response']
        import json
        args = json.loads(raw['message']['tool_calls'][0]['function']['arguments'])
        args['analyses'][0]['concepts'][0]['explanation'] = '合成知识\n![图](' + marker + ')'
        raw['message']['tool_calls'][0]['function']['arguments'] = json.dumps(args, ensure_ascii=False)
        original = deepcopy(raw)
        await program.apply({**state, **response}, runtime)
        saved = await program.concepts(archive, await archive.course())
        self.assertIn(uri, saved[0]['explanation'])
        self.assertEqual(raw, original)

    async def test_unrecoverable_old_failure_routes_to_notice(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(1)
        course = await archive.course()
        course['uncertain_call'] = 'old-failed'
        await archive.publish(course, 'old-failure', '合成失败')
        await archive.put('calls', 'old-failed', {'status': 'failed', 'input': [], 'category': 'provider_rejected'})
        result = await program.plan(state, runtime)
        self.assertEqual(result['route'], 'notice')

    async def test_compiled_graph_recovery_failure_reaches_wait_without_new_call(self):
        program, runtime, archive, state, _ = await self.paused_analysis(1)
        course = await archive.course()
        course.update(failure='provider_rejected', uncertain_call='old-incomplete-evidence')
        await archive.put('calls', 'old-incomplete-evidence', {'status': 'failed', 'input': [], 'category': 'provider_rejected'})
        course = await archive.publish(course, 'old-incomplete-pointer', '合成旧失败证据')
        from langgraph.types import Command
        result = await self.graph.ainvoke(Command(resume={'kind': 'continue', 'request_id': 'synthetic-recovery',
            'expected_revision': course['revision']}), self.config)
        self.assertEqual(result['public']['status'], 'uncertain')
        self.assertEqual((await archive.course())['analysis_done'], [])
        self.assertEqual((await archive.get('calls', 'old-incomplete-evidence'))['status'], 'retry_confirmed')
