from copy import deepcopy
import uuid

from importlib.util import find_spec
from learning_teaching_test_support import TeachingTest
if find_spec('langgraph') is not None:
    from learning_cost_test_support import LearningFixture
else:
    LearningFixture = TeachingTest
from learning_teaching_test_support import Index, policy
from agent.archive import Archive
from agent.contracts import canonical
from agent.memory import Memory
from learning_teaching_test_support import TeachingTest, gateway_module, memory_record
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
import unittest
from importlib.util import find_spec


@unittest.skipUnless(find_spec('fastapi') is not None, '主后端ASGI验收使用既有主后端环境')
class TeachingGatewayTests(TeachingTest):
    async def test_monitoring_http_reads_same_instance_masks_details_and_guards_decisions(self):
        monitor = await self.services.monitor(self.archive, self.course)
        await monitor.before_send('synthetic-stream', 'teach', {'input': 'synthetic-secret正文'}, run_id='run-one')
        monitor.begin('synthetic-stream', secrets=('synthetic-secret',))
        monitor.fragment('synthetic-stream', reasoning='synthetic-secret片段')
        monitor._last -= 121
        monitor.check()
        event = monitor.status()['event']
        self.remote.snapshot = AsyncMock(return_value={'id': self.identifier, 'revision': 1, 'phase': 'learn',
            'status': 'running', 'active_run_id': 'sdk-distinct-run', 'activity': None})
        self.remote.start = AsyncMock()
        before = await self.archive.course()
        status = await self.client.get(self.path + '/monitoring')
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()['monitoring']['event']['id'], event['id'])
        self.assertEqual(status.json()['monitoring']['run_id'], 'run-one')
        self.assertEqual(status.json()['monitoring']['active_run_id'], 'sdk-distinct-run')
        self.assertNotIn('片段', status.text)
        details = await self.client.get(self.path + '/monitoring/details')
        self.assertIn('[已遮蔽]片段', details.json()['details']['partial']['reasoning'])
        self.assertNotIn('synthetic-secret', details.text)
        body = {'event_id': event['id'], 'expected_revision': event['revision'], 'request_id': 'choose-once',
                'action': 'continue_observe', 'run_id': 'wrong-run'}
        rejected = await self.client.post(self.path + '/monitoring/decision', json=body)
        self.assertEqual(rejected.status_code, 409)
        response = await self.client.post(self.path + '/monitoring/decision', json={**body, 'run_id': 'run-one'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['monitoring']['event']['state'], 'observing')
        self.assertEqual(await self.archive.course(), before)
        self.remote.start.assert_not_awaited()
        monitor.reading_complete('synthetic-stream')
        monitor.finish('synthetic-stream', progress=True)
        await monitor.close()

    async def test_money_continuation_http_changes_only_the_existing_ledger(self):
        from agent.resource_budget import ResourceBudget, validate_policy
        self.course['learning_tools'] = validate_policy({'money_budget': {'enabled': True, 'amount': '1'}})
        await self.archive.put('course', 'current', self.course)
        budget = ResourceBudget(self.archive, self.course)
        await budget.reserve('known-result', {'model_requests': 1}, {})
        await budget.sent('known-result')
        await budget.settle('known-result', {'model_requests': 1, 'model_input_tokens': None, 'model_output_tokens': None})
        status = await budget.status()
        self.remote.snapshot = AsyncMock(return_value={'id': self.identifier, 'revision': 1, 'phase': 'learn',
                                                      'status': 'paused', 'activity': None})
        response = await self.client.post(self.path + '/monitoring/decision', json={
            'action': 'continue_budget', 'event_id': status['money']['event_id'],
            'expected_revision': status['revision'], 'request_id': 'allow-once'})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['budget']['money']['continue_until_boundary'])
        self.assertEqual((await budget.status())['used']['model_requests'], 1)
        self.assertEqual(await self.archive.course(), self.course)

    async def asyncSetUp(self):
        await super().asyncSetUp()
        from fastapi import FastAPI
        from agent.server import create_app
        from agent.resource_budget import ResourceBudget
        self.identifier = str(uuid.uuid4())
        self.archive = Archive(self.store, self.identifier)
        self.source = {'id': 's', 'revision': 'v1', 'title': '合成课程'}
        self.media = {**self.source, 'url': 'https://example.com/video', 'platform': 'synthetic'}
        self.course = {'id': self.identifier, 'revision': 1, 'sources': [self.source], 'body_authorized': True,
            'state_version': 1,
            'learning_tools': {'enabled': True, 'transcript': True, 'memory': True, 'web': True,
                'transcriber': {'transcriber_type': 'synthetic'},
                'version': 2}}
        await self.archive.put('course', 'current', self.course)
        self.services = SimpleNamespace(store=self.store, busy_courses=set(), memory=Memory(Index()),
            observer=SimpleNamespace(failed=False), settings=SimpleNamespace(_model={}, registry=None),
            catalogue=SimpleNamespace(media_source=lambda source: self.media))
        from agent.monitoring import Monitor
        self.monitors = {}
        async def monitor(archive, course):
            if course['id'] not in self.monitors:
                self.monitors[course['id']] = Monitor(archive, course)
            result = self.monitors[course['id']]
            await result.load()
            return result
        self.services.monitor = monitor
        self.diagnostics = patch('agent.server.emit')
        self.diagnostics.start(); self.addCleanup(self.diagnostics.stop)
        self.agent_app = create_app(self.services, 'synthetic')
        self.agent_transport = httpx.ASGITransport(app=self.agent_app)
        self.gateway = gateway_module()
        self.remote = self.gateway.Bridge('synthetic')
        await self.remote.http.aclose()
        self.remote.http = httpx.AsyncClient(transport=self.agent_transport, base_url='http://127.0.0.1:2024')
        self.remote.item = lambda identifier, kind, key: Archive(self.store, identifier).get(kind, key)
        self.remote.client.threads = SimpleNamespace(search=AsyncMock(return_value=[]))
        self.addAsyncCleanup(self.remote.close)
        app = FastAPI(); app.include_router(self.gateway.router); app.state.bridge = self.remote
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://local')
        self.addAsyncCleanup(self.client.aclose)
        self.path = '/api/learning-agent/courses/' + self.identifier

    async def test_memory_gateway_correction_resume_and_forged_create_rejection(self):
        row = await self.services.memory.change(self.store, 'save', record=memory_record())
        response = await self.client.get('/api/learning-agent/memories')
        self.assertEqual(response.json()['items'][0]['body'], row['body'])
        forged = await self.client.post('/api/learning-agent/memories', json={'operation_id': 'forged', 'record': memory_record()})
        self.assertEqual(forged.status_code, 422)
        self.services.memory.retrieval.fail = True
        value = {'operation_id': 'edit', 'memory_id': row['id'], 'expected_revision': row['revision'], 'body': '合成更正',
                 'scope': {'kind': 'versions', 'versions': {'Python': '3.12'}}}
        failed = await self.client.post('/api/learning-agent/memories', json=value)
        self.assertEqual(failed.json()['error'], 'memory_index_failed')
        self.assertEqual(await self.services.memory.search(self.store, '方法'), [])
        self.services.memory.retrieval.fail = False
        saved = await self.client.post('/api/learning-agent/memories', json={'operation_id': 'edit', 'resume': True})
        self.assertEqual(saved.json()['body'], '合成更正')
        self.assertEqual(saved.json()['scope'], {'kind': 'versions', 'versions': {'python': '3.12'}})
        self.assertEqual(await self.services.memory.search(self.store, '方法'), [])
        self.assertTrue(await self.services.memory.search(self.store, '方法', version={'python': '3.12'}))
        self.remote.closing = True
        rejected = await self.client.post('/api/learning-agent/memories', json=value)
        self.assertEqual(rejected.json()['error'], 'desktop_closing')
        self.assertNotEqual(rejected.status_code, 200)
        self.assertEqual(self.remote.pending_starts, 0)

    async def test_evidence_is_course_scoped_and_projection_tracks_source_status(self):
        from agent.evidence import Evidence
        refs = await Evidence(self.archive, self.services).register(self.course,
            [{'kind': 'web', 'content': '合成网页正文', 'title': '公开来源', 'url': 'https://example.com'}], 'web-one')
        await self.archive.put('course', 'current', self.course)
        await self.archive.put('transcript_checks', 's', {'status': 'failed', 'reason': 'transcriber_not_ready'})
        response = await self.client.get(self.path + '/evidence/' + refs[0]['id'])
        self.assertEqual(response.json()['content'], '合成网页正文')
        other = await self.client.get(self.path.replace(self.identifier, str(uuid.uuid4())) + '/evidence/' + refs[0]['id'])
        self.assertEqual(other.status_code, 422)
        async with httpx.AsyncClient(transport=self.agent_transport, base_url='http://local') as agent:
            projected = await agent.get('/learning/courses/' + self.identifier + '/resources')
        self.assertEqual(projected.json()['source_tasks'][0]['reason'], 'transcriber_not_ready')
        self.assertNotIn('合成网页正文', projected.text)

    async def test_transcript_gateway_requires_frozen_intent_and_exit_flushes_saved_result(self):
        from test_learning_transcript_completion import TranscriptCompletion
        from agent.contracts import identity
        from agent.resource_budget import ResourceBudget
        from agent.transcripts import Transcripts
        calls = []
        class Downloader:
            def download_subtitles(self, *args, **kwargs):
                calls.append('subtitles'); return {'text': '主后端字幕证据'}
        service = TranscriptCompletion(self.root / 'transcripts', lambda _: Downloader(), lambda _: None,
                                       lambda _: 0, lambda _: False)
        self.remote.transcript_service = service
        denied = await self.client.post(self.path + '/transcript', json={'source_id': 's', 'source_revision': 'v1', 'operation_id': 'unreserved'})
        self.assertNotEqual(denied.status_code, 200)
        self.assertEqual(calls, [])
        agent = Transcripts(lambda **kwargs: httpx.AsyncClient(transport=self.client._transport, **kwargs))
        result = await agent.read(self.archive, self.course, 's', 'one')
        self.assertEqual(result['transcript']['text'], '主后端字幕证据')
        ledger = await self.archive.get('resource_budget', 'current')
        self.assertEqual(ledger['used'], {'transcript_requests': 1, 'transcript_seconds': 0})
        await self.archive.put('transcript_results', 'one', result)
        ledger['operations']['one']['status'] = 'uncertain'
        await self.archive.put('resource_budget', 'current', ledger)
        self.assertEqual(await agent.read(self.archive, self.course, 's', 'one'), result)
        self.assertFalse((await ResourceBudget(self.archive, self.course).status())['uncertain'])
        self.assertEqual(calls, ['subtitles'])
        service.active.add('synthetic-active')
        self.assertFalse(await self.remote.idle())
        service.active.clear()
        with patch.object(service, 'flush', side_effect=OSError('合成保存故障')):
            self.assertFalse(await self.remote.idle())
        self.assertTrue(await self.remote.idle())

    async def test_remote_store_wire_format_and_namespace_guard(self):
        from agent.memory import RemoteStore, NAMESPACE
        seen = []
        def upstream(request):
            import json
            seen.append(request)
            if request.method == 'PUT': return httpx.Response(204)
            if request.method == 'POST':
                payload = json.loads(request.content)
                self.assertEqual(payload['namespace_prefix'], [*NAMESPACE, 'records'])
                return httpx.Response(200, json={'items': [{'value': {'id': 'm'}}]})
            self.assertEqual(request.url.params['namespace'], '.'.join((*NAMESPACE, 'records')))
            return httpx.Response(200, json={'value': {'id': 'm'}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), base_url='http://local') as client:
            store = RemoteStore(client)
            await store.aput((*NAMESPACE, 'records'), 'm', {'id': 'm'})
            self.assertEqual((await store.aget((*NAMESPACE, 'records'), 'm')).value['id'], 'm')
            self.assertEqual(len(await store.asearch((*NAMESPACE, 'records'))), 1)
            with self.assertRaisesRegex(Exception, 'source_denied'):
                await store.aget(('bilinote-learning-v4', 'other-course', 'course'), 'current')
        self.assertEqual(len(seen), 3)


@unittest.skipUnless(find_spec('langgraph') is not None, '整图验收使用既有Agent环境')
class TeachingLoopTests(LearningFixture):
    async def test_prepared_review_request_is_stopped_before_sdk_after_memory_revision_changes(self):
        from agent.evidence import Evidence
        from agent.graph import Program
        from agent.review import ReviewRound
        view = await self.prepared()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        original_activity = course['activity_ref']
        record = await self.services.memory.change(self.store, 'related-before-send', record=memory_record(
            scope={'kind': 'general', 'versions': {}}))
        refs = await Evidence(archive, self.services).register(course, [{'kind': 'memory',
            'memory_id': record['id'], 'memory_revision': record['revision'], 'content': record['body']}], 'related-send')
        course['active_memory_refs'] = [row['id'] for row in refs]
        await ReviewRound(archive).start(course, None, record['id'])
        await ReviewRound(archive).accept(course, {'activity_id': course['activity_ref'],
            'answer': {'text': '本人的合成应用', 'action': 'continue'}})
        await archive.publish(course, 'prepare-review-send', 'review_response_saved')
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda *args: None)
        program = Program(self.services)
        planned = await program.plan({'course_id': view['id']}, runtime)
        self.assertEqual(planned['route'], 'model')
        self.assertEqual(planned['job']['input_context']['review_memory_bindings'],
                         [{'id': record['id'], 'revision': record['revision']}])
        count = len(self.sent)
        await self.services.memory.change(self.store, 'edit-before-send', memory_id=record['id'],
                                          expected_revision=record['revision'], body='新的有效方法内容')
        state = {'course_id': view['id'], **planned}
        result = await program.call(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'paused')
        final = await program.notice({**state, **result}, runtime)
        self.assertEqual(final['public']['activity']['id'], original_activity)
        self.assertFalse(final['public']['review_round'])
        self.assertEqual(len(self.sent), count)

    async def test_deleted_related_review_returns_to_original_activity_without_model_resend(self):
        from agent.evidence import Evidence
        view = await self.prepared()
        original_activity = view['activity']['id']
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        record = await self.services.memory.change(self.store, 'related-for-loop', record=memory_record(
            scope={'kind': 'general', 'versions': {}}))
        refs = await Evidence(archive, self.services).register(course, [{'kind': 'memory',
            'memory_id': record['id'], 'memory_revision': record['revision'], 'content': record['body']}], 'related-loop')
        course['active_memory_refs'] = [row['id'] for row in refs]
        await archive.put('course', 'current', course)
        view = await self.resume(view, kind='start_review', memory_id=record['id'])
        self.assertTrue(view['review_round'])
        count = len(self.sent)
        await self.services.memory.change(self.store, 'delete-during-review', memory_id=record['id'],
                                          expected_revision=record['revision'], delete=True)
        view = await self.resume(view, answer={'text': '保留本次合成回答', 'action': 'continue'})
        self.assertEqual(view['status'], 'paused')
        self.assertFalse(view['review_round'])
        self.assertEqual(view['activity']['id'], original_activity)
        self.assertEqual(len(self.sent), count)
        saved = await archive.course()
        old = await archive.get('reviews', saved['review_refs'][-1])
        self.assertTrue(old['paused_round']['source_withdrawn'])
        self.assertEqual(view['review_suggestions'][-1]['status'], 'withdrawn')

    async def test_legacy_saved_command_does_not_replace_current_interrupt_answer(self):
        program, runtime, archive, state, _ = await self.paused_analysis()
        current = await archive.course()
        state['command'] = {'kind': 'pause', 'request_id': 'old-command', 'expected_revision': 0}
        command = {'kind': 'continue', 'request_id': str(uuid.uuid4()), 'expected_revision': current['revision']}
        with patch('agent.graph.interrupt', return_value=command) as interrupt:
            result = await program.wait(state, runtime)
        self.assertTrue(interrupt.called)
        self.assertEqual(result['course']['status'], 'running')
        self.assertIsNone(result['command'])

    async def test_whole_graph_entry_reconciles_saved_response_after_settlement_write_failure(self):
        from agent.contracts import AgentError
        view = await self.create()
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        archive = Archive(self.store, view['id']); course = await archive.course()
        original = type(self.store).aput; failed = False
        async def save(store, namespace, key, value, **kwargs):
            nonlocal failed
            if namespace[-1] == 'resource_budget' and any(row['status'] == 'complete' and row.get('actual', {}).get('model_requests') == 1 and any('"operation":"analyse"' in item.get('content', '') for item in row.get('request', {}).get('messages', []))
                    for row in value.get('operations', {}).values()) and not failed:
                failed = True; raise OSError('合成结算写入失败')
            return await original(store, namespace, key, value, **kwargs)
        with patch.object(type(self.store), 'aput', new=save):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await self.resume(view, kind='prepare', consent_body=True,
                    learning_tools={'confirmed': True, 'configuration_revision': 'synthetic'})
        count = len([row for row in self.sent if row['operation'] == 'analyse'])
        self.assertEqual(count, 1)
        result = await self.graph.ainvoke({'command': {'kind': 'continue', 'request_id': str(uuid.uuid4()),
            'expected_revision': (await archive.course())['revision']}}, self.config)
        self.assertEqual(result['public']['status'], 'waiting')
        self.assertEqual(result['public']['phase'], 'await_framework')
        self.assertEqual(result['public']['preparation']['analysed'], result['public']['preparation']['total'])
        self.assertEqual(len([row for row in self.sent if row['operation'] == 'analyse']), result['public']['preparation']['total'])
        self.assertFalse(result['public']['resource_budget']['uncertain'])

    async def test_resource_recovery_reads_only_then_one_confirmed_retry_uses_saved_model_response(self):
        from agent.external_tools import ExternalTools
        from agent.model import tool_response
        from test_learning_web_tools import WebTests
        self.policy.update(web=True, memory=False)
        self.settings.search_key = lambda _: 'synthetic-key'
        fixture = WebTests()
        timeout, first_calls = fixture.client(error=TimeoutError('合成超时'))
        self.services.external_tools = ExternalTools(self.settings, timeout)
        original = self.services.model.complete; requested = False
        async def model(messages, tools, operation, payload, **kwargs):
            nonlocal requested
            if operation == 'teach' and not requested:
                requested = True; self.sent.append({'operation': 'teach', 'messages': deepcopy(messages)})
                return tool_response('search_web', {'query': '合成补课'})
            return await original(messages, tools, operation, payload, **kwargs)
        self.services.model.complete = model
        view = await self.prepared()
        self.assertTrue(view['resource_uncertain'])
        count = len(self.sent)
        view = await self.resume(view, kind='recover_resource')
        self.assertEqual(len(self.sent), count)
        self.assertEqual(len(first_calls), 2)
        old = view['resource_budget']['pending'][0]
        success, next_calls = fixture.client(value={'results': [{'title': '合成来源', 'url': 'https://example.com/doc#chapter',
            'summary': '摘要', 'content': '补课正文'}]})
        self.services.external_tools = ExternalTools(self.settings, success)
        original_put = type(self.store).aput; failed = False
        async def save(store, namespace, key, value, **kwargs):
            nonlocal failed
            if namespace[-1] == 'course' and value.get('status') == 'running' and not failed:
                failed = True; raise OSError('合成确认后课程保存失败')
            return await original_put(store, namespace, key, value, **kwargs)
        from agent.contracts import AgentError
        with patch.object(type(self.store), 'aput', new=save):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await self.resume(view, kind='confirm_resource', operation_id=old['id'],
                    expected_receipt=old['receipt'], confirm_possible_charge=True)
        self.assertEqual(next_calls, [])
        archive = Archive(self.store, view['id'])
        from agent.graph import Program
        view = await Program(self.services).view(archive, await archive.course())
        granted = view['resource_budget']['pending'][0]
        self.assertTrue(granted['confirmed'])
        resumed = await self.graph.ainvoke({'command': {'kind': 'confirm_resource', 'request_id': str(uuid.uuid4()),
            'expected_revision': view['revision'], 'operation_id': granted['id'],
            'expected_receipt': granted['receipt'], 'confirmation_id': granted['confirmation_id'], 'confirm_possible_charge': True}}, self.config)
        view = resumed['public']
        self.assertEqual(view['activity']['kind'], 'lesson')
        self.assertEqual(len(next_calls), 2)
        self.assertEqual(view['resource_budget']['used']['search_requests'], 2)
        self.assertTrue(view['resource_budget']['unknown_usage'])
        archive = Archive(self.store, view['id'])
        self.assertEqual((await archive.get('external_calls', old['id']))['status'], 'uncertain')
        saved_course = await archive.course()
        evidence = [await archive.get('evidence', key) for key in saved_course['evidence_refs']]
        self.assertTrue(any(row.get('url') == 'https://example.com/doc#chapter' for row in evidence))

    async def test_saved_model_result_recovers_failed_receipt_write_without_new_send(self):
        from agent.contracts import AgentError
        program, runtime, archive, state, _ = await self.paused_analysis()
        course = await archive.course()
        course['learning_tools'] = policy()['learning_tools']
        await archive.put('course', 'current', course)
        original = type(self.store).aput
        failed = False
        async def save(store, namespace, key, value, **kwargs):
            nonlocal failed
            if namespace[-1] == 'calls' and value.get('status') == 'complete' and not failed:
                failed = True
                raise OSError('合成回执保存失败')
            return await original(store, namespace, key, value, **kwargs)
        before = len(self.sent)
        with patch.object(type(self.store), 'aput', new=save):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await program.call(state, runtime)
        recovered = await program.call(state, runtime)
        self.assertEqual(recovered['route'], 'apply')
        self.assertEqual(len(self.sent) - before, 1)
        from agent.resource_budget import ResourceBudget
        status = await ResourceBudget(archive, course).status()
        self.assertEqual(status['used']['model_requests'], 2)
        self.assertFalse(status['uncertain'])

    async def asyncSetUp(self):
        await super().asyncSetUp()
        catalogue = self.catalogue
        class Retrieval(Index):
            def prepare(self, snapshot, progress=None):
                return {'chunks': len(snapshot)}
            def search(self, snapshot, query, source_ids, count=6):
                return [{'source_id': source['id'], 'revision': source['revision'],
                         'text': catalogue.read(source), 'start': 0, 'end': 22}
                        for source in snapshot if source['id'] in source_ids]
        self.services.retrieval = Retrieval()
        self.services.memory = Memory(self.services.retrieval)
        self.services.memory.notes = self.notes
        self.policy = policy()['learning_tools']
        self.policy.update(web=False, transcript=False)
        self.settings.freeze_tools = lambda consent: deepcopy(self.policy)
        self.sent = []
        original = self.services.model.complete
        async def capture(messages, tools, operation, payload, **kwargs):
            self.sent.append({'messages': deepcopy(messages), 'operation': operation})
            return await original(messages, tools, operation, payload, **kwargs)
        self.services.model.complete = capture

    async def prepared(self, environment=None):
        view = await self.create()
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        view = await self.resume(view, kind='prepare', consent_body=True,
                                 learning_tools={'confirmed': True, 'configuration_revision': 'synthetic'},
                                 **({'knowledge_environment': environment} if environment is not None else {}))
        return await self.resume(view, kind='confirm_framework', framework_revision=view['framework']['revision'])

    async def test_confirmed_course_environment_is_frozen_and_reaches_teaching_request(self):
        view = await self.prepared({'Python': '3.12'})
        course = await Archive(self.store, view['id']).course()
        self.assertEqual(course['knowledge_environment'], {'python': '3.12'})
        self.assertEqual(view['knowledge_environment'], {'python': '3.12'})
        import json
        payloads = [json.loads(message['content']) for row in self.sent if row['operation'] == 'teach'
                    for message in row['messages'] if message['role'] == 'user']
        self.assertTrue(any(payload.get('teaching_evidence', {}).get('environment') == {'python': '3.12'} for payload in payloads))

    async def test_teaching_user_summary_actual_review_and_second_course_recall(self):
        view = await self.prepared()
        for _ in range(20):
            if view['status'] == 'complete':
                break
            activity = view['activity']
            answer = {'action': 'continue'}
            if activity['kind'] == 'choice':
                answer['selected'] = activity['options'][0]['id']
            if activity['kind'] == 'practice':
                answer['text'] = '合成个人方法：先核对输入再检验输出。'
            if activity['kind'] == 'summary':
                view = await self.confirm_notes(view)
                continue
            elif activity['kind'] == 'unit_boundary':
                answer = {'action': 'complete_course'}
            view = await self.resume(view, answer=answer)
        self.assertEqual(view['status'], 'complete')
        archive = Archive(self.store, view['id'])
        before_review = await archive.course()
        review_id = before_review['review_refs'][0]
        from agent.contracts import AgentError
        with self.assertRaisesRegex(AgentError, 'invalid_input'):
            await self.graph.ainvoke({'command': {'kind': 'review_complete', 'request_id': str(uuid.uuid4()),
                'expected_revision': view['revision'], 'review_id': review_id}}, self.config)
        self.assertNotEqual((await archive.get('reviews', review_id))['status'], 'reviewed')
        state = await self.graph.ainvoke({'command': {'kind': 'start_review', 'request_id': str(uuid.uuid4()),
            'expected_revision': view['revision'], 'review_id': review_id}}, self.config)
        view = state['public']
        view = await self.resume(view, answer={'text': '我用一个新例子复习。', 'action': 'continue'})
        self.assertEqual(view['activity']['kind'], 'feedback')
        view = await self.resume(view, answer={'action': 'continue'})
        self.assertEqual(view['status'], 'complete')
        review = await archive.get('reviews', review_id)
        self.assertTrue(review['review_attempt_refs'])
        self.assertFalse(review['mastery_claimed'])
        self.assertEqual((await archive.course())['analysis_refs'], before_review['analysis_refs'])
        self.config['configurable']['thread_id'] = str(uuid.uuid4())
        count = len(self.sent)
        second = await self.prepared()
        self.assertNotEqual(second['id'], before_review['id'])
        self.assertIn('合成个人方法', canonical([row for row in self.sent[count:] if row['operation'] == 'teach']))
        self.assertEqual((await archive.course())['analysis_refs'], before_review['analysis_refs'])
