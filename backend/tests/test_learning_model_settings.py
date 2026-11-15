"""模型配置隔离回归：合成凭据、模拟SDK，不请求供应商。"""

import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tempfile import TemporaryDirectory as temporary_directory
from app.services.learning.contracts import LearningError
from app.services.learning.credential_store import CredentialStore, WindowsProtector
from app.services.learning.model_diagnostics import classify
from app.services.learning.model_probe import validate_probe

ADDRESS = 'https://example.invalid/v1'
OTHER = 'https://other.invalid/v1'
SECRET = 'synthetic-only-never-a-real-key'


class QwenProtocolTests(unittest.TestCase):
    def test_official_qwen_addresses_use_the_fixed_probe_tool(self):
        from app.services.learning.model_protocol import request_options
        hosts = ['dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com'] + [
            'synthetic-workspace.' + region + '.maas.aliyuncs.com' for region in (
                'cn-beijing', 'ap-southeast-1', 'us-east-1', 'eu-central-1', 'ap-northeast-1', 'cn-hongkong')]
        for host in hosts:
            with self.subTest(host=host):
                config = {'base_url': 'https://' + host + ':443/compatible-mode/v1/', 'model': 'qwen3.8-27b'}
                self.assertEqual(request_options(config, 'probe'), {
                    'tool_choice': {'type': 'function', 'function': {'name': 'learning_connection_probe'}},
                    'extra_body': {'enable_thinking': False}})

    def test_spoofed_hosts_keep_generic_policy_and_official_unknown_models_do_not_guess_thinking(self):
        from app.services.learning.model_protocol import request_options
        root = 'https://synthetic.cn-beijing.maas.aliyuncs.com'
        addresses = [root + '.evil.invalid/compatible-mode/v1',
            'http://synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            root + ':8443/compatible-mode/v1', root + '/v1', root + '/compatible-mode/v1/other',
            root + '/compatible-mode/v1?redirect=1', root + '/compatible-mode/v1#fragment',
            'https://synthetic-user@synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            'https://@synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            'https://synthetic-user:synthetic-pass@synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            root + ':invalid/compatible-mode/v1',
            'https://cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            'https://nested.synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
            'https://synthetic.unknown-region.maas.aliyuncs.com/compatible-mode/v1',
            'https://dashscope.aliyuncs.com.evil.invalid/compatible-mode/v1', ADDRESS]
        for address in addresses:
            for purpose in ('probe', 'teaching'):
                with self.subTest(address=address, purpose=purpose):
                    self.assertEqual(request_options({'base_url': address, 'model': 'qwen3.8-27b',
                        'capabilities': {'thinking': True}}, purpose), {'tool_choice': 'required'})
        for model in ('qwen3.8-27b-other', 'Qwen3.8-27B', 'deepseek-flash', 'custom'):
            for purpose in ('probe', 'teaching'):
                self.assertEqual(request_options({'base_url': root + '/compatible-mode/v1',
                    'model': model, 'provider': 'Qwen'}, purpose),
                    {'tool_choice': 'required' if purpose == 'probe' else 'auto'})

    def test_teaching_uses_saved_thinking_without_changing_capabilities(self):
        from app.services.learning.model_protocol import request_options, protocol_profile
        for thinking in (True, False):
            config = {'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
                'model': 'qwen3.8-27b', 'capabilities': {'thinking': thinking,
                    'context_tokens': 1000000, 'max_output_tokens': 131072,
                    'request_output_tokens': 65536, 'read_timeout_seconds': 300}}
            before = deepcopy(config)
            self.assertEqual(request_options(config, 'teaching'),
                             {'tool_choice': 'auto', 'extra_body': {'enable_thinking': thinking}})
            self.assertEqual(config, before)
            self.assertIsNone(protocol_profile(config))
        missing = {'base_url': config['base_url'], 'model': config['model']}
        self.assertEqual(request_options(missing, 'teaching'), {'tool_choice': 'auto'})





def tool_result(name='learning_connection_probe', arguments='{"ok":true}', finish='tool_calls'):
    return SimpleNamespace(usage=SimpleNamespace(completion_tokens=5), choices=[SimpleNamespace(finish_reason=finish,
        message=SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id='synthetic',
            function=SimpleNamespace(name=name, arguments=arguments))]))])




class ErrorClassificationTests(unittest.TestCase):
    def test_http_classification_does_not_echo_private_body(self):
        import httpx
        from openai import APIStatusError
        expected = {400: 'model_request_rejected', 401: 'model_authentication', 403: 'model_permission',
            404: 'model_not_found', 422: 'model_request_rejected', 429: 'model_rate_limited',
            500: 'model_provider', 503: 'model_provider', 418: 'model_http'}
        for code, reason in expected.items():
            response = httpx.Response(code, request=httpx.Request('POST', ADDRESS), text=SECRET)
            error = classify(APIStatusError(SECRET, response=response, body={'secret': SECRET}))
            self.assertEqual(error.reason, reason)
            self.assertEqual(error.http_status, code)
            self.assertNotIn(SECRET, str(error))

    def test_connection_timeout_client_and_unknown_are_fixed(self):
        import httpx
        for error, reason in ((httpx.ConnectError(SECRET), 'model_connection'),
                (httpx.ReadTimeout(SECRET), 'model_timeout'), (TypeError(SECRET), 'model_client'),
                (RuntimeError(SECRET), 'model_failed')):
            result = classify(error)
            self.assertEqual(result.reason, reason)
            self.assertNotIn(SECRET, str(result))

    def test_valid_test_contract_is_not_a_general_tool_executor(self):
        validate_probe({'tool_calls': [{'name': 'learning_connection_probe', 'arguments': {'ok': True}}]})
        with self.assertRaises(LearningError):
            validate_probe({'tool_calls': [{'name': 'shell', 'arguments': {'ok': True}}]})


@unittest.skipUnless(os.name == 'nt', '仅在Windows验证真实DPAPI；不改用户配置')
class DpapiStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = temporary_directory()
        self.root = Path(self.temp.name)
        self.store = CredentialStore(self.root / 'observation', self.root)

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def value(secret=SECRET, model='model'):
        return {'version': 1, 'keys': {ADDRESS: secret}, 'last': {'mode': 'real',
            'base_url': ADDRESS, 'model': model, 'capabilities': {'context_tokens': 16000,
            'max_output_tokens': 8192, 'request_output_tokens': 4096,
            'read_timeout_seconds': 300, 'thinking': False}}}

    def test_real_windows_roundtrip_has_no_plaintext(self):
        self.store.save(self.value())
        self.assertNotIn(SECRET.encode(), self.store.path.read_bytes())
        restored = CredentialStore(self.root / 'observation', self.root).load()
        self.assertEqual(restored['keys'][ADDRESS], SECRET)
        self.assertEqual(restored['last']['model'], 'model')

    def test_failed_atomic_replace_preserves_original_file_and_state(self):
        self.store.save(self.value())
        original, before = self.store.path.read_bytes(), self.store.load()
        import importlib
        module = importlib.import_module('app.services.learning.credential_store')
        with patch.object(module.os, 'replace', side_effect=OSError('synthetic')):
            with self.assertRaises(LearningError):
                self.store.save(self.value('synthetic-new-key', 'different'))
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(self.store.load(), before)
        self.assertEqual(list(self.store.root.glob('*.tmp')), [])

    def test_corrupted_ciphertext_prevents_configuration_loading(self):
        from bilinote_runtime.model_registry import ModelRegistry
        from agent.settings import Settings
        self.store.root.mkdir()
        self.store.path.write_bytes(b'synthetic-corruption-not-a-key')
        original = self.store.path.read_bytes()
        from agent.shared import shared_module
        with self.assertRaises(shared_module('credential_store').LearningError):
            Settings(self.root, self.root, registry=ModelRegistry(self.root / 'registry'))
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_outside_allowed_root_and_unavailable_crypto_fail_closed(self):
        with self.assertRaises(LearningError):
            CredentialStore(self.root / 'outside', self.root / 'inside').load()
        unavailable = SimpleNamespace(available=False)
        store = CredentialStore(self.root / 'missing', self.root, unavailable)
        with self.assertRaises(LearningError) as error:
            store.save({'version': 1, 'keys': {}, 'last': None})
        self.assertEqual(error.exception.reason, 'credential_unavailable')
        self.assertFalse(store.path.exists())
