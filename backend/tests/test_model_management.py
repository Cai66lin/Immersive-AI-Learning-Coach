"""统一模型管理只使用合成配置；不加载主应用或真实凭据。"""

from pathlib import Path
import importlib.util
import importlib
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from bilinote_runtime.model_registry import ModelRegistry, RegistryError
from test_model_registry import SyntheticProtector


def management_module():
    name = 'isolated_model_management'
    if name not in sys.modules:
        package = ModuleType(name)
        package.__path__ = [str(BACKEND / 'app/services')]
        sys.modules[name] = package
    return importlib.import_module(name + '.model_management')


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.registry = ModelRegistry(Path(self.temporary.name), protector=SyntheticProtector())

    def test_public_templates_are_local_and_do_not_create_credentials(self):
        rows = self.registry.providers()
        self.assertEqual({row['id'] for row in rows}, {'openai', 'deepseek', 'qwen', 'Claude', 'gemini', 'groq', 'ollama'})
        self.assertFalse(any(row['key_configured'] for row in rows))
        self.assertFalse(self.registry.path.exists())

    def test_verified_legacy_owner_keeps_identity_and_binding_without_duplicate(self):
        self.registry.save_provider('migrated-learning-provider', name='迁移的学习供应商',
            base_url='https://api.deepseek.com/v1', api_key='synthetic-secret')
        model = self.registry.save_model('migrated-learning-provider', '合成型号')
        rows = self.registry.providers()
        owned = [row for row in rows if row['name'] == 'DeepSeek']
        self.assertEqual(len(owned), 1)
        self.assertEqual(owned[0]['id'], 'migrated-learning-provider')
        self.assertNotIn('迁移的学习供应商', str(rows))
        bound = {'model_id': model['id'], 'revision': model['revision']}
        self.assertEqual(self.registry.resolve(binding=bound, secret=True)['api_key'], 'synthetic-secret')

    def test_ownership_conflict_or_unknown_address_never_guesses(self):
        for address in ('https://proxy.invalid/v1', 'https://api.deepseek.com'):
            with self.subTest(address=address):
                registry = ModelRegistry(Path(self.temporary.name) / address.split('//')[1].split('/')[0],
                    protector=SyntheticProtector())
                registry.save_provider('migrated-learning-provider', name='迁移的学习供应商', base_url=address)
                if 'deepseek' in address:
                    registry.save_provider('deepseek', name='DeepSeek', base_url=address)
                before = registry.path.read_bytes()
                with self.assertRaises(RegistryError):
                    registry.providers()
                self.assertEqual(registry.path.read_bytes(), before)

    def test_four_roles_inherit_and_overrides_are_atomic(self):
        self.registry.save_provider('a', name='合成A', base_url='https://a.invalid', api_key='synthetic-a')
        self.registry.save_provider('b', name='合成B', base_url='https://b.invalid', api_key='synthetic-b')
        first = self.registry.save_model('a', '同名模型')
        second = self.registry.save_model('b', '同名模型')
        self.registry.select('learning', first['id'])
        self.registry.set_learning_routes({'analyse': second['id']})
        plan = self.registry.learning_plan()
        self.assertEqual(set(plan['roles']), {'guide', 'analyse', 'route', 'teach'})
        self.assertEqual(plan['roles']['analyse']['provider_id'], 'b')
        self.assertEqual(plan['roles']['teach']['provider_id'], 'a')
        self.assertTrue(plan['roles']['teach']['inherited'])
        self.assertFalse(plan['roles']['analyse']['inherited'])
        self.assertNotIn('synthetic-', str(plan))
        before = self.registry.path.read_bytes()
        with self.assertRaises(RegistryError):
            self.registry.set_learning_routes({'analyse': 999})
        self.assertEqual(self.registry.path.read_bytes(), before)
        with patch('bilinote_runtime.model_registry.os.replace', side_effect=OSError()):
            with self.assertRaises(RegistryError):
                self.registry.set_learning_routes({'route': second['id']})
        self.assertEqual(self.registry.path.read_bytes(), before)
        self.registry.set_learning_routes({'analyse': None})
        self.assertTrue(self.registry.learning_plan()['roles']['analyse']['inherited'])

    def test_custom_record_conflict_is_not_merged_by_name_or_address(self):
        self.registry.save_provider('migrated-learning-provider', name='迁移的学习供应商',
            base_url='https://api.deepseek.com:443/v1', api_key='synthetic-a')
        self.registry.save_provider('custom-other', name='另一个配置',
            base_url='https://api.deepseek.com', api_key='synthetic-b')
        before = self.registry.path.read_bytes()
        with self.assertRaisesRegex(RegistryError, 'provider_ownership_conflict'):
            self.registry.public()
        self.assertEqual(before, self.registry.path.read_bytes())


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.module = management_module()
        self.saved = {'api_key': 'synthetic-saved', 'base_url': 'https://api.deepseek.com'}
        self.value = {'id': 'synthetic', 'model': 'deepseek-flash', 'base_url': self.saved['base_url'],
                      'api_key': 'synthetic-form', 'acknowledged': True}

    def sdk(self, calls, *, tools=True, finish='tool_calls', error=None, arguments='{"ok":true}'):
        class SDK:
            def __init__(inner, **kwargs):
                calls.append(kwargs)
                inner.chat = SimpleNamespace(completions=SimpleNamespace(create=inner.create))
            def __enter__(inner):
                return inner
            def __exit__(inner, *args):
                pass
            def create(inner, **kwargs):
                calls.append(kwargs)
                if error:
                    raise error
                call = SimpleNamespace(function=SimpleNamespace(name='learning_connection_probe', arguments=arguments))
                message = SimpleNamespace(role='assistant', content='合成响应', tool_calls=[call] if tools else [])
                return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)])
        return SDK

    def test_single_request_current_form_and_explicit_model_without_save(self):
        calls = []
        before = dict(self.saved)
        result = self.module.probe(self.value, lambda _: self.saved, self.sdk(calls))
        self.assertTrue(result['passed'])
        self.assertEqual(result['requests'], 1)
        self.assertEqual(calls[0]['api_key'], 'synthetic-form')
        self.assertEqual(calls[0]['max_retries'], 0)
        self.assertEqual(calls[0]['timeout'].read, 30)
        self.assertEqual(calls[1]['model'], 'deepseek-flash')
        self.assertEqual(calls[1]['max_tokens'], 256)
        self.assertEqual(calls[1]['extra_body']['thinking']['type'], 'disabled')
        self.assertEqual(self.saved, before)
        self.assertNotIn('synthetic-', str(result))

    def test_text_or_truncation_is_partial_not_network_failure(self):
        for options in ({'tools': False}, {'finish': 'length'}):
            calls = []
            result = self.module.probe(self.value, lambda _: self.saved, self.sdk(calls, **options))
            self.assertFalse(result['passed'])
            self.assertEqual(result['response'], 'passed')
            self.assertEqual(result['tools'], 'failed')
            self.assertEqual(len(calls), 2)

    def test_http_rejection_keeps_tool_unverified_and_never_retries(self):
        import httpx
        from openai import BadRequestError
        response = httpx.Response(400, request=httpx.Request('POST', 'https://synthetic.invalid'))
        error = BadRequestError('合成错误不得透传', response=response, body={})
        calls = []
        result = self.module.probe(self.value, lambda _: self.saved, self.sdk(calls, error=error))
        self.assertEqual(result['http_status'], 400)
        self.assertEqual(result['tools'], 'unverified')
        self.assertEqual(result['reason'], 'model_request_rejected')
        self.assertNotIn('合成错误', str(result))
        self.assertEqual(len(calls), 2)

    def test_qwen_probe_uses_fixed_tool_without_thinking_or_configuration_writes(self):
        calls = []
        value = {**self.value, 'model': 'qwen3.8-27b',
                 'base_url': 'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1'}
        before = dict(self.saved)
        result = self.module.probe(value, lambda _: self.saved, self.sdk(calls))
        self.assertTrue(result['passed'])
        self.assertEqual(result['requests'], 1)
        self.assertEqual(calls[1]['tool_choice'],
                         {'type': 'function', 'function': {'name': 'learning_connection_probe'}})
        self.assertEqual(calls[1]['extra_body'], {'enable_thinking': False})
        self.assertEqual(calls[1]['max_tokens'], 256)
        self.assertEqual(calls[0]['timeout'].read, 30)
        self.assertEqual(calls[0]['max_retries'], 0)
        self.assertFalse(calls[0]['http_client'].follow_redirects)
        self.assertEqual(self.saved, before)
        self.assertNotIn('synthetic-form', str(result))

    def test_qwen_plain_text_bad_arguments_and_truncation_do_not_pass(self):
        value = {**self.value, 'model': 'qwen3.8-27b',
                 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}
        for options, reason in (({'tools': False}, 'tool_required'),
                                ({'arguments': '{"ok":false}'}, 'tool_contract_failed'),
                                ({'finish': 'length'}, 'output_truncated')):
            with self.subTest(options=options):
                calls = []
                result = self.module.probe(value, lambda _: self.saved, self.sdk(calls, **options))
                self.assertFalse(result['passed'])
                self.assertEqual(result['response'], 'passed')
                self.assertEqual(result['tools'], 'failed')
                self.assertEqual(result['reason'], reason)
                self.assertEqual(result['requests'], 1)
                self.assertEqual(len(calls), 2)

    def test_qwen_rejection_does_not_retry_or_expose_the_provider_error(self):
        import httpx
        from openai import BadRequestError
        response = httpx.Response(400, request=httpx.Request('POST', 'https://synthetic.invalid'))
        error = BadRequestError('合成供应商原文与synthetic-secret不得外显', response=response, body={})
        value = {**self.value, 'model': 'qwen3.8-27b',
                 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1'}
        calls = []
        result = self.module.probe(value, lambda _: self.saved, self.sdk(calls, error=error))
        self.assertEqual(result['reason'], 'model_request_rejected')
        self.assertEqual(result['http_status'], 400)
        self.assertEqual(result['tools'], 'unverified')
        self.assertEqual(result['requests'], 1)
        self.assertEqual(len(calls), 2)
        self.assertNotIn('synthetic-secret', str(result))
        self.assertNotIn('供应商原文', str(result))

    def test_reuse_requires_exact_target_confirmation_and_model_is_required(self):
        for changes in ({'model': ''}, {'api_key': '••••••••'}, {'acknowledged': False},
                        {'base_url': 'https://other.invalid', 'api_key': ''}):
            calls = []
            with self.assertRaises(Exception):
                self.module.probe({**self.value, **changes}, lambda _: self.saved, self.sdk(calls))
            self.assertEqual(calls, [])
        config = self.module.form_config({**self.value, 'api_key': '', 'base_url': 'https://other.invalid',
                                         'confirm_address_reuse': True}, lambda _: self.saved)
        self.assertEqual(config['api_key'], 'synthetic-saved')


if __name__ == '__main__':
    unittest.main()
