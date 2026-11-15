"""原隔离FastAPI环境的薄适配契约；上游完全模拟。"""

import importlib.util
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock
from pathlib import Path
import unittest
import uuid
import json
import tempfile
from types import SimpleNamespace

import httpx

spec = importlib.util.spec_from_file_location('agent_test_launcher', Path(__file__).with_name('learning_agent_server.py'))
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_disputed_old_proposal_stops_before_repository_publication(self):
        repository, notes, command = self.knowledge_fixture()
        module = self.summary_reply['documents'][0]['module_id']
        self.summary_reply['blocked_modules'] = [module]
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions', json=command)
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(response.json()['error'], 'knowledge_structure_invalid')
        self.assertEqual(response.json()['details'][0]['type'], 'knowledge_dispute_pending')
        self.assertIsNone(notes.receipt(self.identifier, command['request_id']))
        from bilinote_runtime.note_repository.contracts import RepositoryError
        with self.assertRaisesRegex(RepositoryError, 'note_unavailable'):
            repository.get('knowledge')
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))

    async def test_prepared_decision_restarts_only_after_saved_run_is_known_failed(self):
        operation = 'prepared-operation'
        command = {'kind': 'organize_notes', 'request_id': operation, 'expected_revision': 2, 'task_id': 'task'}
        failed_id = '12345678-1234-4234-8234-123456789012'
        self.records[operation] = {'command': command, 'status': 'pending', 'dispatched': True, 'run_id': failed_id}
        self.decisions = {operation: {'command': command, 'status': 'prepared', 'course': deepcopy(self.course)}}
        self.transport_status = 'error'
        path = '/api/learning-agent/courses/' + self.identifier
        self.failed_run_status = 'running'
        first = await self.client.post(path + '/actions', json=command)
        self.assertEqual(first.status_code, 200, first.json())
        self.assertEqual(first.json()['run_id'], failed_id)
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))
        self.failed_run_status = 'error'
        self.assertEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)

    async def test_committed_note_decision_requires_intent_finalization_without_another_run(self):
        operation = 'saved-note-decision'
        command = {'kind': 'organize_notes', 'request_id': operation, 'expected_revision': 2, 'task_id': 'task'}
        self.records[operation] = {'command': command, 'status': 'pending', 'dispatched': True, 'run_id': 'old-run'}
        self.course['last_commit'] = operation
        path = '/api/learning-agent/courses/' + self.identifier
        status = (await self.client.get(path + '/knowledge-notes/operations/' + operation)).json()
        self.assertEqual(status['status'], 'pending')
        self.assertEqual(status['reason'], 'summary_save_pending')
        self.assertNotIn('run_id', status)
        self.assertEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertEqual(self.records[operation]['status'], 'complete')
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))

    def knowledge_fixture(self):
        from bilinote_runtime.note_repository import NoteRepository
        from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
        temporary = tempfile.TemporaryDirectory(prefix='synthetic-knowledge-route-')
        self.addCleanup(temporary.cleanup)
        repository = NoteRepository(Path(temporary.name), free_bytes=lambda: 20 * 1024 ** 3)
        repository.create_note(note_id='source')
        repository.start_run('source', {'model_name': 'synthetic'}, run_id='source-run')
        source = repository.publish('source-run', {'markdown': '原文完整说明'})
        body = '# 恢复\n\n## 1 中断\n\n<a id="k-interrupt"></a>\n### 1.1 恢复位置\n原文完整说明\n'
        self.summary_reply = {'revision': 'proposal-view', 'documents': [{'module_id': 'a' * 64, 'note_id': 'knowledge',
            'revision': 'proposal-one', 'expected_head': None, 'markdown': body, 'source_refs': ['s'], 'bindings': []}],
            'source_bindings': {'s': {'note_id': 'source', 'revision_id': source['revision_id']}}, 'evidence': []}
        self.app.state.note_repository_runtime = SimpleNamespace(repository=repository, closed=False,
            activity=lambda: {'save_sealed': False, 'accepting': True})
        return repository, KnowledgeNotes(repository), {'kind': 'review_notes', 'request_id': 'notes-operation',
            'expected_revision': 2, 'proposal_revision': 'proposal-view', 'documents': [{'module_id': 'a' * 64, 'markdown': body}]}

    async def test_reader_decision_is_durable_and_repeated_command_does_not_restart_run(self):
        operation = 'reader-decision'
        command = {'kind': 'decide_note_dispute', 'request_id': operation,
            'expected_revision': 2, 'dispute_id': 'issue', 'decision': 'verify'}
        path = '/api/learning-agent/courses/' + self.identifier
        first = await self.client.post(path + '/actions', json=command)
        self.assertEqual(first.status_code, 200)
        intent = self.records.get(operation)
        self.assertIsNotNone(intent)
        self.assertEqual(intent['command'], command)
        self.assertTrue(intent['dispatched'])
        state = (await self.client.get(path + '/knowledge-notes/operations/' + operation)).json()
        self.assertEqual(state['run_id'], first.json()['run_id'])
        repeated = await self.client.post(path + '/actions', json=command)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json()['run_id'], first.json()['run_id'])
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)
        changed = {**command, 'decision': 'later'}
        self.assertNotEqual((await self.client.post(path + '/actions', json=changed)).status_code, 200)

    async def test_uncertain_reader_acceptance_never_dispatches_again(self):
        command = {'kind': 'decide_note_dispute', 'request_id': 'uncertain-reader',
            'expected_revision': 2, 'dispute_id': 'issue', 'decision': 'verify'}
        self.records[command['request_id']] = {'command': command, 'status': 'pending', 'dispatched': True}
        path = '/api/learning-agent/courses/' + self.identifier
        self.assertNotEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))

    async def test_knowledge_publish_uses_authority_and_durable_graph_with_fixed_operation(self):
        repository, notes, payload = self.knowledge_fixture()
        path = '/api/learning-agent/courses/' + self.identifier + '/actions'
        response = await self.client.post(path, json=payload)
        self.assertEqual(response.status_code, 200)
        command = self.run_body['command']['resume']
        self.assertEqual(command['kind'], 'review_notes')
        self.assertEqual(command['request_id'], payload['request_id'])
        self.assertEqual(command['receipt_id'], payload['request_id'])
        self.assertEqual(command['expected_revision'], 2)
        self.assertEqual(self.run_body['durability'], 'sync')
        self.assertEqual(self.app.state.bridge.pending_starts, 0)
        self.assertTrue(notes.receipt(self.identifier, payload['request_id'])['saved'])
        self.assertEqual(len(repository.get('knowledge')['revisions']), 1)
        self.course.update(status='complete', phase='complete')
        self.public.update(status='complete', phase='complete')
        self.assertEqual((await self.client.post(path, json=payload)).status_code, 200)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)
        self.assertEqual(len(repository.get('knowledge')['revisions']), 1)

    async def test_knowledge_response_loss_reuses_receipt_and_rejects_changed_input(self):
        repository, notes, payload = self.knowledge_fixture()
        self.transport_status = 'error'
        path = '/api/learning-agent/courses/' + self.identifier + '/actions'
        def failed(point):
            if point == 'knowledge_after_commit': raise OSError('合成提交后丢失响应')
        repository.fault = failed
        self.assertNotEqual((await self.client.post(path, json=payload)).status_code, 200)
        self.assertIsNotNone(notes.receipt(self.identifier, payload['request_id']))
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))
        repository.fault = lambda point: None
        self.assertEqual((await self.client.post(path, json=payload)).status_code, 200)
        self.assertEqual(self.run_body['input']['command']['request_id'], payload['request_id'])
        changed = {**payload, 'documents': [{**payload['documents'][0], 'markdown': '异内容'}]}
        self.assertNotEqual((await self.client.post(path, json=changed)).status_code, 200)
        self.assertEqual(len(repository.get('knowledge')['revisions']), 1)

    async def test_knowledge_draft_read_close_and_failure_keep_pending_counter_balanced(self):
        path = '/api/learning-agent/courses/' + self.identifier + '/knowledge-notes/' + 'a' * 64
        self.summary_reply = {'saved': True}
        self.assertEqual((await self.client.get(path)).status_code, 200)
        self.assertEqual((await self.client.put(path, json={'entries': []})).status_code, 200)
        self.app.state.bridge.closing = True
        self.assertNotEqual((await self.client.put(path, json={'entries': []})).status_code, 200)
        self.assertEqual(self.app.state.bridge.pending_starts, 0)
        self.app.state.bridge.closing = False
        self.summary_failure = True
        self.assertNotEqual((await self.client.put(path, json={'entries': []})).status_code, 200)
        self.assertEqual(self.app.state.bridge.pending_starts, 0)

    async def test_withdrawn_memory_cannot_be_committed_as_current_knowledge(self):
        _, notes, payload = self.knowledge_fixture()
        self.course.update(learning_tools={'enabled': True, 'memory': True}, evidence_refs=['memory-evidence'])
        self.summary_reply['documents'][0]['source_refs'].append('memory-evidence')
        self.summary_reply['evidence'] = [{'id': 'memory-evidence', 'kind': 'memory',
            'memory_id': 'deleted-memory', 'memory_revision': 'old'}]
        self.records['deleted-memory'] = {'status': 'deleted', 'revision': 'old'}
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions', json=payload)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()['error'], 'source_denied')
        self.assertIsNone(notes.receipt(self.identifier, payload['request_id']))
        self.assertFalse(any(method == 'POST' and path.endswith('/runs') for method, path in self.calls))
    async def test_retired_binding_allows_only_verified_complete_result_recovery(self):
        self.managed, self.binding_valid = True, False
        self.course.update(status='paused', phase='analyse', activity_ref=None, learning_tools={})
        path = '/api/learning-agent/courses/' + self.identifier
        command = {'kind': 'continue', 'expected_revision': 2, 'request_id': str(uuid.uuid4())}
        self.assertNotEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.resources = {'saved_result_available': True}
        self.assertTrue((await self.client.get(path)).json()['saved_result_available'])
        self.assertEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertNotEqual((await self.client.post(path + '/actions', json={**command, 'kind': 'answer'})).status_code, 200)

    async def test_learning_projection_recovers_saved_scope_and_display_order(self):
        self.course.update(revision=3, knowledge_environment={'python': '3.12'}, tools_revision='frozen-scope', unit_boundary=True)
        self.records['synthetic-activity'] = {'kind': 'choice', 'title': '合成题', 'body': '选出条件',
            'options': [{'id': 'right', 'label': '正确内容'}, {'id': 'wrong', 'label': '错误内容'}],
            'display_options': [{'id': 'wrong', 'label': 'A. 错误内容'}, {'id': 'right', 'label': 'B. 正确内容'}],
            'correct_option_id': 'right', 'protocol_ref': 'private-protocol'}
        self.resources = {'knowledge_summary': {'revision': 'draft', 'entries': []},
            'review_suggestions': [{'id': 'r', 'due': True}], 'unit_completed': True,
            'next_unit_title': '冻结路线的下一单元', 'private_protocol': 'forbidden-private'}
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertEqual(response.status_code, 200)
        public = response.json()
        self.assertEqual(public['knowledge_environment'], {'python': '3.12'})
        self.assertEqual(public['tools_revision'], 'frozen-scope')
        self.assertEqual(public['knowledge_summary']['revision'], 'draft')
        self.assertEqual([row['id'] for row in public['activity']['options']], ['wrong', 'right'])
        self.assertNotIn('correct_option_id', str(public))
        self.assertNotIn('forbidden-private', response.text)
        self.assertNotIn('private-protocol', response.text)

    async def test_completed_course_accepts_explicit_scope_application_but_rejects_stale_revision(self):
        self.course.update(status='complete', phase='complete')
        self.public.update(status='complete', phase='complete')
        path = '/api/learning-agent/courses/' + self.identifier + '/actions'
        command = {'kind': 'apply_learning_tools', 'expected_revision': 2, 'request_id': str(uuid.uuid4()),
                   'knowledge_environment': {'python': '3.12'}}
        self.assertNotEqual((await self.client.post(path, json={**command, 'expected_revision': 1})).status_code, 200)
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))
        self.assertEqual((await self.client.post(path, json=command)).status_code, 200)
        self.assertEqual(self.run_body['input']['command'], command)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)

    async def test_creation_forwards_explicit_budget_revision_in_the_single_create_command(self):
        consent = {'confirmed': True, 'configuration_revision': 'synthetic-tools'}
        value = {'course_id': self.identifier, 'request_id': str(uuid.uuid4()),
                 'source_ids': ['synthetic-source'], 'consent_catalogue': True, 'learning_tools': consent}
        response = await self.client.post('/api/learning-agent/courses', json=value)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.run_body['input']['command']['learning_tools'], consent)
        self.assertEqual(self.run_body['input']['command']['kind'], 'create')
        self.assertEqual(sum(method == 'POST' and path.endswith('/runs') for method, path in self.calls), 1)

    async def test_review_history_hides_saved_protocol_and_exposes_resume_state(self):
        self.course['review_refs'] = ['review-one']
        self.records['review-one'] = {'body': '合成方法卡', 'status': 'due_later',
            'paused_round': {'protocol_ref': 'synthetic-private-only', 'round': {'attempt_ref': 'private-ref'}}}
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier + '/history?kind=reviews')
        self.assertTrue(response.json()['items'][0]['resume_available'])
        self.assertNotIn('synthetic-private-only', response.text)
        self.assertNotIn('private-ref', response.text)

    async def test_retired_binding_allows_only_confirmed_safe_plan_command(self):
        self.managed, self.binding_valid = True, False
        self.course.update(status='paused', phase='analyse', activity_ref=None)
        path = '/api/learning-agent/courses/' + self.identifier
        self.assertTrue((await self.client.get(path)).json()['readonly'])
        command = {'kind': 'apply_model_plan', 'expected_revision': 2,
                   'request_id': str(uuid.uuid4()), 'confirm_model_plan': True,
                   'expected_plan_revision': 'synthetic-new'}
        for value in ({**command, 'kind': 'continue'}, {**command, 'confirm_model_plan': False},
                      {**command, 'expected_revision': 1}):
            self.assertNotEqual((await self.client.post(path + '/actions', json=value)).status_code, 200)
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))
        response = await self.client.post(path + '/actions', json=command)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)
        self.course.update(status='paused', activity_ref='unfinished-tool-group')
        self.assertFalse((await self.client.get(path)).json()['model_switch_available'])
        self.assertNotEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)
        self.course['status'] = 'uncertain'
        self.assertNotEqual((await self.client.post(path + '/actions', json=command)).status_code, 200)
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 1)

    async def asyncSetUp(self):
        self.identifier = str(uuid.uuid4())
        self.calls = []
        self.managed = False
        self.binding_valid = True
        self.records = {}
        self.course = {'id': self.identifier, 'protocol': 4, 'state_version': 1, 'revision': 2, 'status': 'waiting',
                       'phase': 'guide', 'model_revision': 'synthetic', 'activity_ref': 'synthetic-activity',
                       'sources': [], 'event_refs': [], 'unit_refs': [], 'activity_refs': ['synthetic-activity']}
        self.public = {'id': self.identifier, 'protocol': 4, 'revision': 2, 'status': 'waiting',
                       'phase': 'guide', 'activity': {'id': 'synthetic-activity', 'kind': 'choice'},
                       'reasoning_content': 'synthetic-private-only', 'api_key': 'synthetic-secret-only'}

        def upstream(request):
            self.calls.append((request.method, request.url.path))
            path = request.url.path
            if '/knowledge-notes' in path:
                if getattr(self, 'summary_failure', False):
                    raise httpx.ConnectError('synthetic')
                return httpx.Response(200, json=getattr(self, 'summary_reply', {}))
            if path == '/learning/health':
                return httpx.Response(200, json={'service': 'bilinote-learning-agent', 'protocol': 4,
                                                'instance': 'validation', 'active_courses': 0, 'mode': 'mock'})
            if path == '/learning/settings':
                return httpx.Response(200, json={'configuration_revision': 'synthetic', 'model_managed': self.managed})
            if path.endswith('/resources'):
                return httpx.Response(200, json=getattr(self, 'resources', {}))
            if path == '/learning/binding':
                self.binding_body = json.loads(request.content)
                return httpx.Response(200, json={'valid': self.binding_valid, 'model_plan': self.course.get('model_plan')})
            if path.endswith('/state'):
                return httpx.Response(200, json={'values': {'public': self.public,
                    'course': self.course, 'messages': [{'reasoning_content': 'synthetic-private-only'}]}})
            if path == '/store/items':
                if request.method == 'PUT':
                    item = json.loads(request.content)
                    self.records[item['key']] = item['value']
                    return httpx.Response(200, json={})
                key = request.url.params.get('key')
                if 'note-task-decisions' in request.url.params.get('namespace', ''):
                    value = getattr(self, 'decisions', {}).get(key)
                    return httpx.Response(200, json={'value': value}) if value else httpx.Response(404, json={'error': 'not_found'})
                if key in self.records:
                    return httpx.Response(200, json={'value': self.records[key]})
                if any(name in request.url.params.get('namespace', '') for name in ('knowledge-review-intents', 'note-task-decisions')):
                    return httpx.Response(404, json={'error': 'not_found'})
                value = self.course if key == 'current' else {'kind': 'choice', 'title': '合成题', 'body': '合成内容',
                    'correct_option_id': 'a', 'protocol_ref': 'synthetic-private-only', 'options': []}
                return httpx.Response(200, json={'value': value})
            if path.endswith('/runs') and request.method == 'POST':
                self.run_body = json.loads(request.content)
                return httpx.Response(200, json={'run_id': str(uuid.uuid4())})
            if path.endswith('/runs/12345678-1234-4234-8234-123456789012'):
                return httpx.Response(200, json={'run_id': '12345678-1234-4234-8234-123456789012', 'status': self.failed_run_status})
            if path.endswith('/stream'):
                return httpx.Response(200, content=b'event: updates\ndata: {"node":{"public":{"revision":3},"messages":["synthetic-private-only"]}}\n\n', headers={'content-type': 'text/event-stream'})
            if path == '/threads' or path.startswith('/threads/'):
                return httpx.Response(200, json={'thread_id': self.identifier, 'status': getattr(self, 'transport_status', 'interrupted'),
                                                'metadata': {'learning_protocol': 4}})
            return httpx.Response(404, json={'error': 'synthetic-only'})

        self.app = launcher.create_adapter('validation', httpx.MockTransport(upstream))
        self.context = self.app.router.lifespan_context(self.app)
        await self.context.__aenter__()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url='http://testserver')

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.context.__aexit__(None, None, None)

    async def test_local_identity_and_no_production_routes(self):
        self.assertEqual((await self.client.get('/api/learning-agent/health')).json()['instance'], 'validation')
        before = len(self.calls)
        self.assertEqual((await self.client.get('/api/task_status/synthetic')).status_code, 404)
        self.assertEqual((await self.client.get('/api/learning-agent/health', headers={'origin': 'https://example.invalid'})).status_code, 403)
        self.assertEqual(len(self.calls), before)

    async def test_legacy_completed_pointer_exposes_only_verified_model_switch(self):
        self.managed = True
        binding = {'model_id': 1, 'revision': 'synthetic-binding'}
        self.course.update(phase='analyse', status='paused', failure='provider_rejected', activity_ref=None,
            uncertain_call='synthetic-completed', usage=[{'receipt': 'synthetic-rejected'}],
            model_plan={'version': 1, 'roles': {'analyse': {'binding': binding}}})
        self.records['synthetic-completed'] = {'status': 'complete'}
        rejected = {'status': 'failed', 'category': 'provider_rejected', 'operation': 'analyse',
                    'model_binding': binding, 'input': []}
        self.records['synthetic-rejected'] = rejected
        path = '/api/learning-agent/courses/' + self.identifier
        response = await self.client.get(path)
        self.assertTrue(response.json()['model_switch_available'])
        for changes in ({'status': 'started'}, {'status': 'uncertain'}, {'status': 'retry_confirmed'},
                        {'operation': 'teach'}, {'model_binding': {'revision': 'wrong'}},
                        {'resume_context': {'model_revision': 'wrong'}}, {'input': None}):
            with self.subTest(changes=changes):
                self.records['synthetic-rejected'] = {**rejected, **changes}
                self.assertFalse((await self.client.get(path)).json()['model_switch_available'])
        self.records['synthetic-rejected'] = rejected
        for state in ('started', 'uncertain', 'retry_confirmed'):
            self.records['synthetic-completed'] = {'status': state}
            self.assertFalse((await self.client.get(path)).json()['model_switch_available'])
        self.records['synthetic-completed'] = {'status': 'complete'}
        self.course['usage'] = [{'receipt': 'missing'}]
        self.assertFalse((await self.client.get(path)).json()['model_switch_available'])
        self.assertEqual(sum(method == 'POST' and url.endswith('/runs') for method, url in self.calls), 0)

    async def test_snapshot_never_returns_private_state(self):
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('synthetic-private-only', response.text)
        self.assertNotIn('synthetic-secret-only', response.text)

    async def test_framework_projection_recovers_store_commit_without_private_state(self):
        import sys
        before = {name for name in sys.modules if name == 'app' or name.startswith(('app.downloaders', 'app.transcriber'))}
        self.course.update(workflow_version=2, revision=3, phase='await_framework', framework_revision=2,
                           covered_concepts=['synthetic-concept'])
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertEqual(response.status_code, 200)
        frame = response.json()['framework']
        self.assertEqual(frame['revision'], 2)
        self.assertTrue(frame['awaiting_confirmation'])
        self.assertNotIn('synthetic-private-only', response.text)
        self.assertNotIn('synthetic-secret-only', response.text)
        after = {name for name in sys.modules if name == 'app' or name.startswith(('app.downloaders', 'app.transcriber'))}
        self.assertEqual(after, before)

    async def test_framework_confirmation_only_proxies_one_explicit_run(self):
        self.public.update(phase='await_framework', framework={'revision': 2})
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions', json={
            'kind': 'confirm_framework', 'expected_revision': 2, 'framework_revision': 2,
            'request_id': str(uuid.uuid4())})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sum(method == 'POST' and path.endswith('/runs') for method, path in self.calls), 1)

    async def test_managed_plan_verified_and_action_only_proxies_explicit_graph_command(self):
        self.managed = True
        self.course['model_plan'] = {'version': 1, 'roles': {'guide': {'model': 'synthetic-model',
            'provider_name': '合成供应商', 'binding': {'model_id': 1, 'revision': 'synthetic'}}}}
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertEqual(self.binding_body['model_plan'], self.course['model_plan'])
        self.assertEqual(response.json()['model_plan']['roles']['guide']['model'], 'synthetic-model')
        self.assertTrue(response.json()['model_switch_available'])
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions', json={
            'kind': 'apply_model_plan', 'expected_revision': 2, 'request_id': str(uuid.uuid4()),
            'expected_plan_revision': 'synthetic-new-plan', 'confirm_model_plan': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len([item for item in self.calls if item[0] == 'POST' and item[1].endswith('/runs')]), 1)

    async def test_stale_answer_does_not_start_run(self):
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions',
            json={'kind': 'answer', 'expected_revision': 1, 'request_id': str(uuid.uuid4())})
        self.assertNotEqual(response.status_code, 200)
        self.assertFalse(any(method == 'POST' and path.endswith('/runs') for method, path in self.calls))

    async def test_closing_rejects_course_before_creating_thread(self):
        self.app.state.bridge.closing = True
        response = await self.client.post('/api/learning-agent/courses', json={'course_id': self.identifier})
        self.assertEqual(response.json()['error'], 'desktop_closing')
        self.assertFalse(any(method == 'POST' and path.startswith('/threads') for method, path in self.calls))

    async def test_changed_binding_blocks_model_actions_but_allows_exact_draft_and_pause(self):
        self.managed, self.binding_valid = True, False
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertTrue(response.json()['readonly'])
        response = await self.client.put('/api/learning-agent/courses/' + self.identifier + '/draft',
            json={'expected_revision': 2, 'activity_id': 'synthetic-activity', 'answer': {'text': '合成草稿'}})
        self.assertTrue(response.json()['saved'])
        before = len(self.calls)
        response = await self.client.put('/api/learning-agent/courses/' + self.identifier + '/draft',
            json={'expected_revision': 1, 'activity_id': 'synthetic-activity', 'answer': {'text': '不能保存过期草稿'}})
        self.assertEqual(response.json()['error'], 'stale_activity')
        self.assertFalse(any(method == 'PUT' for method, _ in self.calls[before:]))
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions',
            json={'expected_revision': 2, 'kind': 'answer', 'request_id': str(uuid.uuid4())})
        self.assertEqual(response.json()['error'], 'readonly_course')
        self.assertFalse(any(method == 'POST' and path.endswith('/runs') for method, path in self.calls))
        response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions',
            json={'expected_revision': 2, 'kind': 'pause', 'request_id': str(uuid.uuid4())})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sum(method == 'POST' and path.endswith('/runs') for method, path in self.calls), 1)

    async def test_managed_course_validates_own_binding_not_current_default(self):
        self.managed = True
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier)
        self.assertFalse(response.json().get('readonly', False))
        self.assertIn(('POST', '/learning/binding'), self.calls)

    async def test_validation_does_not_echo_form_secrets(self):
        response = await self.client.post('/api/learning-agent/settings/model', json=['synthetic-secret-only'])
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('synthetic-secret-only', response.text)

    async def test_history_filters_private_protocol_and_correct_answer(self):
        response = await self.client.get('/api/learning-agent/courses/' + self.identifier + '/history?kind=activities')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('protocol_ref', response.text)
        self.assertNotIn('correct_option_id', response.text)

    async def test_stream_never_relays_raw_graph_updates(self):
        response = await self.client.get(f'/api/learning-agent/courses/{self.identifier}/events?run_id={uuid.uuid4()}')
        self.assertEqual(response.status_code, 200)
        self.assertIn('event: view', response.text)
        self.assertNotIn('synthetic-private-only', response.text)
        self.assertNotIn('messages', response.text)

    async def test_retired_batch_command_cannot_start_sdk_run(self):
        for kind in ('analyse_batch', 'review_complete', 'create', 'unknown', [], {}, None, 1):
            response = await self.client.post('/api/learning-agent/courses/' + self.identifier + '/actions',
                json={'kind': kind, 'expected_revision': 2, 'request_id': str(uuid.uuid4())})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()['error'], 'invalid_input')
        self.assertFalse(any(method == 'POST' and url.endswith('/runs') for method, url in self.calls))
