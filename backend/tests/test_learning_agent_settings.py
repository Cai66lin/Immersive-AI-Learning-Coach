"""新配置仅合成密钥／临时存储，验证密文边界和失败保护。"""

from pathlib import Path
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.contracts import AgentError
from agent.settings import Settings


class SyntheticProtector:
    available = True

    def protect(self, value):
        return b'\x00\x01' + value[::-1]

    def unprotect(self, value):
        return value[2:][::-1]


def managed_settings(root, allowed=None):
    from bilinote_runtime.model_registry import ModelRegistry
    registry = ModelRegistry(root / 'registry', protector=SyntheticProtector())
    registry.save_provider('synthetic', name='合成供应商', base_url='https://api.deepseek.com',
                           api_key='synthetic-not-a-real-key')
    model = registry.save_model('synthetic', 'deepseek-flash')
    registry.select('learning', model['id'])
    return Settings(root, allowed or root, SyntheticProtector(), registry)


class SettingsTests(unittest.TestCase):
    def test_course_selects_only_explicit_boolean_subset_of_configured_capabilities(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = managed_settings(root)
            flags = {'web': True, 'memory': True, 'transcript': False, 'download': False, 'audio': False, 'images': False}
            configured = {'enabled': True, **flags, 'configuration_revision': 'exact', 'monitoring': {'repeat_limit': 3}}
            consent = {'confirmed': True, 'configuration_revision': 'exact', 'capabilities': {**flags, 'web': False}}
            with patch.object(settings, 'tools_config', return_value=configured):
                frozen = settings.freeze_tools(consent)
                self.assertFalse(frozen['web'])
                self.assertTrue(frozen['memory'])
                self.assertEqual(frozen['monitoring'], configured['monitoring'])
                for invalid in ({'web': True}, {**flags, 'audio': True}, {**flags, 'images': True}, {**flags, 'memory': 1}, {**flags, 'extra': False}):
                    with self.subTest(invalid=invalid), self.assertRaisesRegex(AgentError, 'resource_authorization_required'):
                        settings.freeze_tools({**consent, 'capabilities': invalid})

    def test_tool_policy_freezes_explicit_provider_and_rejects_stale_consent(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            provider = {'id': 'ds', 'name': '合成搜索服务', 'base_url': 'https://api.deepseek.com',
                'enabled': True, 'key_configured': True, 'connection_revision': 'one', 'api_key': 'synthetic-search-key'}
            registry = SimpleNamespace(provider=lambda identifier, **kwargs: dict(provider))
            settings = Settings(root, root, SyntheticProtector(), registry)
            settings.configure_tools({'enabled': True, 'web': True, 'search_provider_id': 'ds',
                                      'version': 2})
            status = settings.tools_config()
            self.assertNotIn('synthetic-search-key', settings.tools_path.read_text(encoding='utf-8'))
            with self.assertRaisesRegex(AgentError, 'resource_authorization_required'):
                settings.freeze_tools({'confirmed': True, 'configuration_revision': 'stale'})
            frozen = settings.freeze_tools({'confirmed': True, 'configuration_revision': status['configuration_revision']})
            self.assertEqual(settings.search_key({'learning_tools': frozen}), 'synthetic-search-key')
            provider['connection_revision'] = 'two'
            with self.assertRaisesRegex(AgentError, 'search_provider_changed'):
                settings.search_key({'learning_tools': frozen})
            self.assertFalse((root / 'model').exists())

    def test_disabled_tool_policy_can_be_saved_without_provider_and_unknown_fields_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = managed_settings(root)
            settings.configure_tools({'enabled': False, 'web': True})
            self.assertFalse(settings.tools_config()['enabled'])
            before = settings.tools_path.read_bytes()
            with self.assertRaises(AgentError):
                settings.configure_tools({'enabled': True, 'api_key': 'synthetic-forbidden'})
            self.assertEqual(settings.tools_path.read_bytes(), before)

    def test_settings_are_separate_and_public_never_contains_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = managed_settings(root)
            settings.configure_observation({'api_key': 'synthetic-trace-not-real', 'enabled': False})
            restored = Settings(root, root, SyntheticProtector(), settings.registry)
            self.assertEqual(restored.model_key(), 'synthetic-not-a-real-key')
            self.assertEqual(restored.observation_key(), 'synthetic-trace-not-real')
            self.assertNotIn('synthetic-not-a-real-key', str(restored.status()))
            self.assertNotIn('synthetic-trace-not-real', str(restored.status()))
            self.assertFalse(restored.status()['tracing_enabled'])
            self.assertNotEqual(restored.registry.path, restored.observation.path)
            before = restored.registry.path.read_bytes()
            with self.assertRaises(AgentError):
                Settings.address('http://127.0.0.1/private')
            self.assertEqual(restored.registry.path.read_bytes(), before)
            self.assertFalse(hasattr(restored, 'configure_model'))
            self.assertFalse((root / 'model').exists())

    def test_fixed_dots_are_not_a_replacement_key(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = managed_settings(root)
            with self.assertRaises(AgentError):
                settings.configure_observation({'api_key': '••••••••', 'enabled': True})
            self.assertFalse(settings.observation.path.exists())

    def test_existing_configuration_not_loaded_from_other_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = managed_settings(root / 'live', root)
            first.configure_observation({'api_key': 'synthetic-trace-only', 'enabled': True})
            debug = managed_settings(root / 'debug', root)
            self.assertIsNone(debug.observation_key())
            self.assertFalse(debug.status()['tracing_enabled'])


if __name__ == '__main__':
    unittest.main()
