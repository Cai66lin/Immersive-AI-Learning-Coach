"""唯一配置源、具体修订绑定与原子保存；只使用合成凭据。"""

from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bilinote_runtime.model_registry import ModelRegistry, RegistryError


class SyntheticProtector:
    available = True

    def protect(self, value):
        return b'synthetic-sealed:' + value[::-1]

    def unprotect(self, value):
        if not value.startswith(b'synthetic-sealed:'):
            raise ValueError()
        return value[len(b'synthetic-sealed:'):][::-1]


class ModelRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.registry = ModelRegistry(Path(self.temporary.name) / 'registry', protector=SyntheticProtector())
        self.registry.save_provider('a', name='合成A', base_url='https://a.invalid/v1', api_key='synthetic-secret-a')
        self.registry.save_provider('b', name='合成B', base_url='https://a.invalid/v1', api_key='synthetic-secret-b')
        self.first = self.registry.save_model('a', '同名模型')
        self.second = self.registry.save_model('b', '同名模型')

    def test_same_name_and_address_do_not_mix_keys(self):
        self.registry.select('learning', self.first['id'])
        self.registry.select('chat', self.second['id'])
        first = self.registry.resolve(secret=True)
        second = self.registry.resolve('chat', secret=True)
        self.assertEqual(first['api_key'], 'synthetic-secret-a')
        self.assertEqual(second['api_key'], 'synthetic-secret-b')
        self.assertNotEqual(first['binding'], second['binding'])

    def test_public_never_returns_secret_or_secret_hash(self):
        public = str(self.registry.public())
        self.assertNotIn('synthetic-secret', public)
        self.assertNotIn('synthetic-secret', self.registry.path.read_bytes().decode('utf-8', errors='ignore'))
        self.assertNotIn('api_key', self.registry.resolve(binding={'model_id': self.first['id'], 'revision': self.first['revision']}))

    def test_default_switch_does_not_invalidate_bound_course(self):
        self.registry.select('learning', self.first['id'])
        binding = self.registry.resolve()['binding']
        self.registry.select('learning', self.second['id'])
        self.assertEqual(self.registry.resolve(binding=binding)['provider_id'], 'a')
        self.assertEqual(self.registry.resolve()['provider_id'], 'b')

    def test_unrelated_configuration_and_names_do_not_invalidate_course(self):
        binding = {'model_id': self.first['id'], 'revision': self.first['revision']}
        self.registry.save_provider('b', api_key='synthetic-new-b')
        self.registry.save_provider('a', name='合成改名')
        self.assertEqual(self.registry.resolve(binding=binding)['binding'], binding)

    def test_actual_key_address_or_capability_change_invalidates_old_binding(self):
        binding = {'model_id': self.first['id'], 'revision': self.first['revision']}
        self.registry.save_provider('a', api_key='synthetic-changed')
        with self.assertRaisesRegex(RegistryError, 'model_changed'):
            self.registry.resolve(binding=binding)
        current = self.registry.models('a')[0]
        binding = {'model_id': current['id'], 'revision': current['revision']}
        self.registry.save_model('a', '同名模型', model_id=current['id'], capabilities={'thinking': False})
        with self.assertRaisesRegex(RegistryError, 'model_changed'):
            self.registry.resolve(binding=binding)

    def test_empty_key_preserved_mask_is_not_a_key_and_address_needs_confirmation(self):
        self.registry.save_provider('a', api_key='')
        self.assertEqual(self.registry.provider('a', secret=True)['api_key'], 'synthetic-secret-a')
        for mask in ('••••••••••••', 'synt****cret'):
            with self.assertRaises(RegistryError):
                self.registry.save_provider('a', api_key=mask)
        before = self.registry.path.read_bytes()
        with self.assertRaisesRegex(RegistryError, 'address_reuse_confirmation_required'):
            self.registry.save_provider('a', base_url='https://new.invalid/v1')
        self.assertEqual(self.registry.path.read_bytes(), before)
        self.registry.save_provider('a', base_url='https://new.invalid/v1', confirm_address_reuse=True)
        self.assertEqual(self.registry.provider('a', secret=True)['api_key'], 'synthetic-secret-a')

    def test_failed_publish_keeps_previous_registry(self):
        before = self.registry.path.read_bytes()
        with patch('bilinote_runtime.model_registry.os.replace', side_effect=OSError('合成保存失败')):
            with self.assertRaisesRegex(RegistryError, 'credential_save_failed'):
                self.registry.save_provider('a', api_key='synthetic-not-published')
        self.assertEqual(self.registry.path.read_bytes(), before)
        self.assertEqual(list(self.registry.root.glob('*.tmp')), [])

    def test_corruption_does_not_reset_registry(self):
        with patch.object(self.registry.protector, 'unprotect', side_effect=ValueError()):
            with self.assertRaisesRegex(RegistryError, 'credential_unreadable'):
                self.registry.public()
            with self.assertRaises(RegistryError):
                self.registry.save_provider('c', name='合成C', base_url='https://c.invalid')

    def test_readonly_agent_cannot_write_or_change_selection(self):
        readonly = ModelRegistry(self.registry.root, protector=SyntheticProtector(), readonly=True)
        self.assertEqual(len(readonly.models()), 2)
        with self.assertRaisesRegex(RegistryError, 'configuration_readonly'):
            readonly.select('learning', self.first['id'])

    def test_course_binding_requires_current_model_identity(self):
        from bilinote_runtime.model_registry import RegistryError
        self.assertFalse(hasattr(self.registry, 'bind_legacy'))
        with self.assertRaises(RegistryError):
            self.registry.resolve(binding='synthetic-old-course-fingerprint')
        self.assertNotIn('legacy_bindings', self.registry._empty())


@unittest.skipUnless(os.name == 'nt', '仅Windows验证用户级DPAPI')
class WindowsRegistryTests(unittest.TestCase):
    def test_actual_dpapi_synthetic_registry_survives_reopen_without_plaintext(self):
        with tempfile.TemporaryDirectory() as temporary:
            registry = ModelRegistry(Path(temporary) / 'registry')
            registry.save_provider('synthetic', name='合成凭据', base_url='https://synthetic.invalid',
                                   api_key='synthetic-dpapi-not-a-real-key')
            model = registry.save_model('synthetic', '合成模型')
            registry.select('learning', model['id'])
            self.assertNotIn(b'synthetic-dpapi-not-a-real-key', registry.path.read_bytes())
            reopened = ModelRegistry(registry.root, readonly=True)
            self.assertEqual(reopened.resolve(secret=True)['api_key'], 'synthetic-dpapi-not-a-real-key')


if __name__ == '__main__':
    unittest.main()
