"""真实图内模型方案、等待切换与失败保护；模拟供应商，不联网。"""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / 'app/services/learning'))
from bilinote_runtime.model_registry import ModelRegistry
from agent.settings import Settings
from agent.model import Model, synthetic_completion
from agent.shared import shared_module
from agent.model_plan import protocol_complete, request_switch, activate_pending
from agent.contracts import AgentError, identity
from agent.archive import Archive
from test_model_registry import SyntheticProtector
import test_learning_agent_graph as fixtures


class ModelPlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_pending_runs_without_another_model_send(self):
        from agent.graph import Program, build_graph
        from agent.runtime import Services
        from langgraph.checkpoint.memory import InMemorySaver
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(phase='analyse', status='running', activity_ref=None, protocol_ref=None,
                      body_authorized=True, analysis_chunk_chars=0)
        await archive.publish(course, 'synthetic-pending-start', 'synthetic')
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda _: None)
        program = Program(self.services)
        state = {'course_id': view['id'], 'observation': self.services.observer.begin(),
                 **await program.plan({'course_id': view['id']}, runtime)}
        state.update(await program.call(state, runtime))
        course = await archive.course()
        pending = await archive.artifact('pending-results',
            {key: deepcopy(state[key]) for key in ('job', 'messages', 'response')})
        course.update(status='paused', pending_result_ref=pending)
        course = await archive.publish(course, 'synthetic-pending-stop', 'paused_after_save')
        count = len(self.calls)
        original_calls = {row.key: deepcopy(row.value) for row in
            await self.store.asearch(('bilinote-learning-v4', view['id'], 'calls'), limit=1000)}
        self.registry.save_provider('a', api_key='synthetic-retired-key-revision')
        with self.assertRaises(AgentError):
            self.settings.fingerprint(course)
        restored = build_graph(self.services, InMemorySaver(), self.store)
        result = await restored.ainvoke({'course_id': view['id'], 'command': {
            'kind': 'continue', 'request_id': 'synthetic-recover',
            'expected_revision': course['revision']}}, self.config)
        self.assertEqual(result['public']['preparation']['analysed'], 1)
        self.assertEqual(result['public']['status'], 'paused')
        self.assertIsNone(result['public']['failure'])
        self.assertTrue(result['public']['model_switch_available'])
        self.assertEqual(len(self.calls), count)
        for key, raw in original_calls.items():
            self.assertEqual(await archive.get('calls', key), raw)

    async def test_retired_current_tool_group_cannot_stage_a_new_plan(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        self.registry.save_provider('a', api_key='synthetic-new-key')
        with self.assertRaises(AgentError):
            await request_switch(archive, course, self.settings, {'confirm_model_plan': True,
                'expected_plan_revision': identity(self.settings.learning_plan())})
        self.assertNotIn('pending_model_plan', course)
        self.assertEqual(await archive.course(), course)

    async def test_retired_binding_switches_in_real_graph_without_resuming_analysis(self):
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(phase='analyse', status='paused', activity_ref=None, protocol_ref=None,
                      failure='provider_rejected', uncertain_call='retired-rejection')
        rejected = {'status': 'failed', 'category': 'provider_rejected', 'operation': 'analyse',
                    'input': [], 'model_binding': deepcopy(course['model_plan']['roles']['analyse']['binding'])}
        await archive.put('calls', 'retired-rejection', rejected)
        course = await archive.publish(course, 'retired-fixture', 'paused')
        old = deepcopy(course)
        self.registry.set_learning_routes({'analyse': self.first['id'], 'route': self.first['id']})
        self.registry.delete_model(self.second['id'])
        self.registry.save_provider('a', api_key='synthetic-revised-key')
        with self.assertRaises(AgentError):
            self.settings.fingerprint(course)
        before = len(self.calls)
        view = await self.resume({**view, 'revision': course['revision']}, kind='apply_model_plan',
            confirm_model_plan=True, expected_plan_revision=identity(self.settings.learning_plan()))
        saved = await archive.course()
        self.assertEqual(len(self.calls), before)
        self.assertEqual(view['status'], 'paused')
        self.assertFalse(view.get('readonly', False))
        self.assertNotEqual(saved['model_revision'], old['model_revision'])
        for key in ('sources', 'analysis_done', 'usage', 'analysis_refs'):
            self.assertEqual(saved.get(key), old.get(key))
        self.assertEqual(await archive.get('calls', 'retired-rejection'), rejected)
        self.assertEqual(saved['dismissed_calls']['retired-rejection'], identity(rejected))

    async def test_retired_switch_rejects_corrupt_frozen_plan_and_preserves_saved_course(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        original = await archive.course()
        self.registry.select('learning', self.second['id'])
        command = {'confirm_model_plan': True, 'expected_plan_revision': identity(self.settings.learning_plan())}
        for changes in ({'model_revision': 'tampered'}, {'model_plan': {'version': 2, 'roles': {}}}):
            candidate = {**deepcopy(original), **changes}
            with self.assertRaises(AgentError):
                await request_switch(archive, candidate, self.settings, command)
            self.assertEqual(await archive.course(), original)

    async def test_legacy_completed_pointer_uses_latest_bound_rejection_only(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(phase='analyse', status='paused', failure='provider_rejected', activity_ref=None,
                      protocol_ref=None, uncertain_call='synthetic-complete', usage=[{'receipt': 'synthetic-latest'}])
        completed = {'status': 'complete', 'response': {'usage': {}}}
        rejected = {'status': 'failed', 'category': 'provider_rejected', 'operation': 'analyse',
                    'model_binding': self.settings.model_config(course, 'analyse')['binding'], 'input': []}
        await archive.put('calls', 'synthetic-complete', completed)
        await archive.put('calls', 'synthetic-latest', rejected)
        self.registry.set_learning_routes({'analyse': self.first['id'], 'route': self.first['id']})
        before_calls = len(self.calls)
        self.assertTrue(await request_switch(archive, course, self.settings, {'confirm_model_plan': True,
            'expected_plan_revision': identity(self.settings.learning_plan())}))
        self.assertEqual(course['dismissed_calls'], {'synthetic-latest': identity(rejected)})
        self.assertEqual(await archive.get('calls', 'synthetic-complete'), completed)
        self.assertEqual(await archive.get('calls', 'synthetic-latest'), rejected)
        self.assertEqual(len(self.calls), before_calls)

    async def test_legacy_pointer_cannot_hide_unsettled_or_wrong_latest_evidence(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(phase='analyse', status='paused', failure='provider_rejected', activity_ref=None,
                      protocol_ref=None, uncertain_call='synthetic-complete', usage=[{'receipt': 'synthetic-latest'}])
        rejected = {'status': 'failed', 'category': 'provider_rejected', 'operation': 'analyse', 'input': [],
                    'model_binding': self.settings.model_config(course, 'analyse')['binding']}
        command = {'confirm_model_plan': True, 'expected_plan_revision': identity(self.settings.learning_plan())}
        for changes in ({'status': 'started'}, {'status': 'uncertain'}, {'status': 'retry_confirmed'},
                        {'model_binding': {'revision': 'changed'}}, {'operation': 'teach'},
                        {'resume_context': {'model_revision': 'changed'}}, {'input': None}):
            with self.subTest(changes=changes):
                await archive.put('calls', 'synthetic-complete', {'status': 'complete'})
                await archive.put('calls', 'synthetic-latest', {**rejected, **changes})
                with self.assertRaises(AgentError):
                    await request_switch(archive, deepcopy(course), self.settings, command)
        for pointed in ('started', 'uncertain', 'retry_confirmed'):
            await archive.put('calls', 'synthetic-complete', {'status': pointed})
            await archive.put('calls', 'synthetic-latest', rejected)
            with self.assertRaises(AgentError):
                await request_switch(archive, deepcopy(course), self.settings, command)
        await archive.put('calls', 'synthetic-complete', {'status': 'complete'})
        with self.assertRaises(AgentError):
            await request_switch(archive, {**course, 'usage': [{'receipt': 'missing'}]}, self.settings, command)

    async def test_explicit_switch_after_known_rejection_preserves_old_receipt(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(phase='analyse', status='paused', failure='provider_rejected', activity_ref=None,
                      protocol_ref=None, uncertain_call='synthetic-rejected')
        binding = self.settings.model_config(course, 'analyse')['binding']
        rejected = {'status': 'failed', 'category': 'provider_rejected', 'operation': 'analyse',
                    'input': [{'role': 'user', 'content': '合成原请求'}], 'model_binding': binding}
        await archive.put('calls', 'synthetic-rejected', rejected)
        before_plan = course['model_revision']
        self.registry.set_learning_routes({'analyse': self.first['id'], 'route': self.first['id']})
        command = {'confirm_model_plan': True, 'expected_plan_revision': identity(self.settings.learning_plan())}
        self.assertTrue(await request_switch(archive, course, self.settings, command))
        self.assertNotEqual(course['model_revision'], before_plan)
        self.assertEqual(await archive.get('calls', 'synthetic-rejected'), rejected)
        self.assertEqual(course['dismissed_calls']['synthetic-rejected'], identity(rejected))
        self.assertIsNone(course['failure'])
        self.assertNotIn('uncertain_call', course)

    async def test_pending_or_unknown_charge_cannot_be_switched(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        original = await archive.course()
        for status in ('started', 'uncertain', 'retry_confirmed'):
            course = deepcopy(original)
            course.update(phase='analyse', status='paused', failure='provider_rejected', activity_ref=None,
                          protocol_ref=None, uncertain_call='synthetic-pending')
            await archive.put('calls', 'synthetic-pending', {'status': status, 'category': 'provider_rejected'})
            with self.assertRaises(AgentError):
                await request_switch(archive, course, self.settings, {'confirm_model_plan': True,
                    'expected_plan_revision': identity(self.settings.learning_plan())})

    create = fixtures.GraphTests.create
    resume = fixtures.GraphTests.resume
    prepare = fixtures.GraphTests.prepare
    asyncTearDown = fixtures.GraphTests.asyncTearDown

    async def asyncSetUp(self):
        await fixtures.GraphTests.asyncSetUp(self)
        self.registry = ModelRegistry(self.root / 'registry', protector=SyntheticProtector())
        self.registry.save_provider('a', name='合成A', base_url='https://api.deepseek.com', api_key='synthetic-key-a')
        self.registry.save_provider('b', name='合成B', base_url='https://api.deepseek.com', api_key='synthetic-key-b')
        self.first = self.registry.save_model('a', 'deepseek-flash')
        self.second = self.registry.save_model('b', 'deepseek-flash')
        self.registry.select('learning', self.first['id'])
        self.registry.set_learning_routes({'analyse': self.second['id'], 'route': self.second['id']})
        self.settings = Settings(self.root / 'settings', self.root, SyntheticProtector(), registry=self.registry)
        self.services.settings = self.settings
        self.calls = []
        owner = self
        class RoutingModel:
            def prepare(inner, messages, tools, operation, course=None):
                return Model(owner.settings).prepare(messages, tools, operation, course)
            async def complete(inner, messages, tools, operation, payload, course=None, prepared=None, **controls):
                if controls.get('on_send'):
                    await controls['on_send']()
                value = owner.settings.model_config(course, operation)
                owner.calls.append((operation, value['provider_id'], deepcopy(messages)))
                return {**synthetic_completion(operation, payload, messages), 'operation': operation,
                        'model_binding': value['binding']}
        self.services.model = RoutingModel()
        self.services.observer.settings = self.settings

    async def test_roles_bound_defaults_do_not_implicitly_change_old_course(self):
        view = await self.prepare()
        self.assertEqual({operation: provider for operation, provider, _ in self.calls},
                         {'guide': 'a', 'analyse': 'b', 'route': 'b', 'teach': 'a'})
        self.assertEqual(view['model_plan']['roles']['analyse']['provider_id'], 'b')
        self.registry.select('learning', self.second['id'])
        view = await self.resume(view, answer={'action': 'continue'})
        self.assertEqual(self.calls[-1][1], 'a')
        archive = Archive(self.store, view['id'])
        saved = await archive.course()
        receipts = [await archive.get('calls', row['receipt']) for row in saved['usage']]
        self.assertTrue(all(row.get('operation') and row.get('model_binding') for row in receipts))

    async def test_bound_capabilities_are_not_recomputed_from_later_presets(self):
        view = await self.create()
        saved = await Archive(self.store, view['id']).course()
        with patch.object(shared_module('model_capabilities'), 'resolve_capabilities',
                          side_effect=AssertionError('不得重新解释已绑定的能力快照')):
            current = self.settings.model_config(saved, 'guide')
        self.assertEqual(current['capabilities'], saved['model_plan']['roles']['guide']['capabilities'])

    async def test_explicit_pending_switch_waits_current_group_then_does_not_replay_private(self):
        view = await self.create()
        old_activity = view['activity']['id']
        before = len(self.calls)
        self.registry.select('learning', self.second['id'])
        view = await self.resume(view, kind='apply_model_plan', confirm_model_plan=True,
                                 expected_plan_revision=identity(self.settings.learning_plan()))
        self.assertEqual(len(self.calls), before)
        self.assertEqual(view['activity']['id'], old_activity)
        self.assertTrue(view['model_plan_pending'])
        self.assertEqual(view['model_plan']['roles']['guide']['provider_id'], 'a')
        archive = Archive(self.store, view['id'])
        old_course = await archive.course()
        old_receipt = await archive.get('calls', old_course['usage'][0]['receipt'])
        view = await self.resume(view, answer={'selected': 'practice'})
        self.assertEqual(self.calls[-1][1], 'b')
        self.assertFalse(any(row.get('role') in ('assistant', 'tool') for row in self.calls[-1][2]))
        self.assertFalse(view['model_plan_pending'])
        self.assertEqual(old_receipt, await archive.get('calls', old_course['usage'][0]['receipt']))

    async def test_await_prepare_switch_has_no_model_call_and_failure_keeps_saved_plan(self):
        view = await self.create()
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        self.registry.select('learning', self.second['id'])
        before = len(self.calls)
        archive = Archive(self.store, view['id'])
        original = await archive.course()
        candidate = deepcopy(original)
        await request_switch(archive, candidate, self.settings, {'confirm_model_plan': True,
            'expected_plan_revision': identity(self.settings.learning_plan())})
        with patch.object(type(self.store), 'aput', new=AsyncMock(side_effect=OSError())):
            with self.assertRaises(AgentError):
                await archive.publish(candidate, 'synthetic-failed', 'model_plan_applied')
        self.assertEqual(original, await archive.course())
        view = await self.resume(view, kind='apply_model_plan', confirm_model_plan=True,
                                 expected_plan_revision=identity(self.settings.learning_plan()))
        self.assertEqual(len(self.calls), before)
        self.assertEqual(view['model_plan']['roles']['guide']['provider_id'], 'b')

    async def test_unsafe_or_stale_plan_does_not_change_course(self):
        view = await self.create()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        for changes in ({'status': 'uncertain'}, {'pending_result_ref': 'synthetic'}, {'failure': 'invalid_output'}):
            candidate = {**deepcopy(course), **changes}
            before = deepcopy(candidate)
            with self.assertRaises(AgentError):
                await request_switch(archive, candidate, self.settings, {'confirm_model_plan': True})
            self.assertEqual(candidate, before)
        with self.assertRaises(AgentError):
            await request_switch(archive, deepcopy(course), self.settings,
                                 {'confirm_model_plan': True, 'expected_plan_revision': 'stale'})
        await archive.put('calls', 'synthetic-uncertain', {'status': 'uncertain'})
        candidate = {**deepcopy(course), 'status': 'paused', 'failure': None, 'uncertain_call': 'synthetic-uncertain'}
        before = deepcopy(candidate)
        with self.assertRaisesRegex(AgentError, 'model_switch_unsafe'):
            await request_switch(archive, candidate, self.settings, {'confirm_model_plan': True,
                'expected_plan_revision': identity(self.settings.learning_plan())})
        self.assertEqual(before, candidate)
        self.registry.save_provider('a', api_key='synthetic-key-changed')
        with self.assertRaises(AgentError):
            self.settings.fingerprint(course)

    def test_protocol_completeness_is_not_guessed(self):
        start = [{'role': 'assistant', 'tool_calls': [{'id': 'a'}, {'id': 'b'}]}]
        self.assertFalse(protocol_complete(start))
        self.assertFalse(protocol_complete(start + [{'role': 'tool', 'tool_call_id': 'a'}]))
        self.assertTrue(protocol_complete(start + [{'role': 'tool', 'tool_call_id': 'a'},
                                                  {'role': 'tool', 'tool_call_id': 'b'}]))


if __name__ == '__main__':
    unittest.main()
