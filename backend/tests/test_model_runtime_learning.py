"""实际配置、ASGI活性与分析请求恢复的合成闭环。"""

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

import httpx

from model_runtime_test_support import Protector, registry, temporary
from bilinote_runtime.model_runtime_policy import runtime_for

ROOT = Path(__file__).resolve().parents[1] / 'app/services/learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from agent.contracts import identity
from agent.settings import Settings
from agent.server import create_app
from agent import analysis_requests


class LearningRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_roles_use_the_frozen_runtime_in_actual_sdk_arguments(self):
        from agent.model import Model
        calls = []
        class SDK:
            def __init__(self, **options):
                calls.append(('options', options))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def create(self, **options):
                calls.append(('request', options))
                message = SimpleNamespace(model_dump=lambda **_: {'role': 'assistant', 'content': '合成输出'})
                return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='stop')], usage=None, model='synthetic-model')
        with temporary() as root:
            store, _ = registry(root)
            settings = Settings(Path(root) / 'agent', Path(root), Protector(), store)
            plan = settings.learning_plan()
            course = {'model_plan': deepcopy(plan), 'model_revision': identity(plan)}
            store.set_runtime_defaults({'request_output_tokens': 2048, 'read_timeout_seconds': 30})
            for role in ('guide', 'analyse', 'route', 'teach'):
                result = await Model(settings, SDK).complete([{'role': 'user', 'content': '合成输入'}], [], role, {}, course)
                self.assertEqual(result['request_parameters']['max_tokens'], 8192)
                self.assertIsNone(result['request_parameters']['read_timeout_seconds'])
            self.assertEqual(len([item for item in calls if item[0] == 'request']), 4)
            for kind, value in calls:
                if kind == 'options':
                    self.assertEqual(value['max_retries'], 0)
                    self.assertIsNone(value['timeout'].read)
                    self.assertEqual(value['timeout'].connect, 300)
                else:
                    self.assertEqual(value['max_tokens'], 8192)
                    self.assertNotIn('runtime_profile', value)

    async def test_health_does_not_resolve_broken_model_settings(self):
        class BadSettings:
            registry = object()
            def status(self):
                raise AssertionError('健康不能读取完整模型设置')
        async def close():
            pass
        services = SimpleNamespace(settings=BadSettings(), busy_courses=set(),
            observer=SimpleNamespace(failed=False), close=close)
        app = create_app(services, 'development')
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
            result = await client.get('/learning/health')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()['service'], 'bilinote-learning-agent')
        self.assertEqual(result.json()['active_courses'], 0)

    async def test_new_unknown_model_needs_no_manual_capability_filling(self):
        with temporary() as root:
            store, _ = registry(root)
            settings = Settings(Path(root) / 'agent', Path(root), Protector(), store)
            status = settings.status()
            self.assertTrue(status['model_ready'])
            self.assertEqual(status['model'], 'synthetic-model')
            self.assertIsNone(status['runtime_profile']['limits']['max_output_tokens'])
            self.assertEqual(status['runtime_profile']['runtime']['request_output_tokens'], 8192)

    async def test_default_change_does_not_reinterpret_course_runtime(self):
        with temporary() as root:
            store, _ = registry(root)
            settings = Settings(Path(root) / 'agent', Path(root), Protector(), store)
            plan = settings.learning_plan()
            course = {'model_plan': deepcopy(plan), 'model_revision': identity(plan)}
            store.set_runtime_defaults({'request_output_tokens': 4096, 'read_timeout_seconds': 30})
            self.assertEqual(runtime_for(settings.model_config(course))['runtime']['request_output_tokens'], 8192)
            self.assertEqual(runtime_for(settings.model_config(course))['runtime']['read_timeout_seconds'], 300)
            self.assertEqual(settings.fingerprint(course), course['model_revision'])

    async def test_course_without_frozen_runtime_is_rejected(self):
        with temporary() as root:
            store, _ = registry(root)
            settings = Settings(Path(root) / 'agent', Path(root), Protector(), store)
            plan = settings.learning_plan()
            caps = {'context_tokens': 1000000, 'max_output_tokens': 131072,
                'request_output_tokens': 65536, 'read_timeout_seconds': 300, 'thinking': True}
            for row in plan['roles'].values():
                row.pop('runtime_profile')
                row['capabilities'] = deepcopy(caps)
            course = {'model_plan': plan, 'model_revision': identity(plan)}
            store.set_runtime_defaults({'request_output_tokens': 4096})
            from agent.contracts import AgentError
            with self.assertRaisesRegex(AgentError, 'learning_state_invalid'):
                settings.model_config(course)

    async def test_missing_model_is_configuration_state_instead_of_server_failure(self):
        with temporary() as root:
            store, row = registry(root)
            store.delete_model(row['id'])
            settings = Settings(Path(root) / 'agent', Path(root), Protector(), store)
            value = settings.status()
            self.assertFalse(value['model_ready'])
            self.assertEqual(value['model_error'], 'model_not_configured')
            self.assertIsNone(value['learning_plan'])

    async def test_analysis_prefix_is_stable_across_pages(self):
        payload = {'goal': {'purpose': '合成目标'}, 'sections': [
            {'section_id': 'section-a', 'text': '完整合成正文', 'remaining_cursor': ''}]}
        first = analysis_requests.messages('合成系统提示', payload, 10000)
        following = deepcopy(payload)
        following['sections'][0]['remaining_cursor'] = '下一页'
        second = analysis_requests.messages('合成系统提示', following, 10000)
        self.assertEqual(first[:-1], second[:-1])
        self.assertNotEqual(first[-1], second[-1])
        self.assertEqual(payload['sections'][0]['remaining_cursor'], '')

    async def test_uncertain_receipt_recovers_exact_input_and_revision(self):
        job = {'base_key': 'synthetic-key', 'operation': 'analyse', 'correction': 0,
            'targets': ['section-a|'], 'payload': {'sections': [{'section_id': 'section-a'}]},
            'request_format': analysis_requests.FORMAT}
        messages = [{'role': 'user', 'content': '合成输入'}]
        from agent.cost_evidence import request_evidence
        job['prepared_request'] = {'evidence': request_evidence(messages, [], None, {})}
        key = analysis_requests.call_key(job, messages)
        receipt = {'status': 'uncertain', 'input': messages, **analysis_requests.receipt_context(job, 'revision-a')}
        restored = analysis_requests.recover({'course_id': 'synthetic'}, receipt, key, 'revision-a')
        self.assertEqual(restored, {'job': job, 'messages': messages})
        self.assertIsNone(analysis_requests.recover({'course_id': 'synthetic'}, receipt, key, 'revision-b'))
        changed = deepcopy(receipt)
        changed['input'][0]['content'] += '被改变'
        self.assertIsNone(analysis_requests.recover({'course_id': 'synthetic'}, changed, key, 'revision-a'))


if __name__ == '__main__':
    unittest.main()
