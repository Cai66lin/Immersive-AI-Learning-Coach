"""共用预算与能力证据的合成回归，不读取项目配置。"""

import json
from pathlib import Path
import unittest

from bilinote_runtime.model_runtime_policy import (RuntimePolicyError, cache_root, legacy_runtime_profile,
    load_metadata, metadata_target, resolve_runtime_profile, target_key, validate_profile, validate_values)
from model_runtime_test_support import registry, temporary


class RuntimePolicyTests(unittest.TestCase):
    def test_unknown_model_has_budget_but_no_fabricated_limit(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'new-model')
        self.assertEqual(profile['runtime']['context_tokens'], 65536)
        self.assertEqual(profile['runtime']['request_output_tokens'], 8192)
        self.assertIsNone(profile['runtime']['thinking'])
        self.assertTrue(all(value is None for value in profile['limits'].values()))
        self.assertEqual(validate_profile(profile), profile)

    def test_partial_override_and_evidence_are_separate(self):
        profile = resolve_runtime_profile('https://synthetic.example/v1', 'new-model',
            {'request_output_tokens': 12000}, {'read_timeout_seconds': 42},
            {'limits': {'max_output_tokens': 8000}, 'fetched_at': 1})
        self.assertEqual(profile['runtime']['request_output_tokens'], 12000)
        self.assertEqual(profile['limits']['max_output_tokens'], 8000)
        self.assertEqual(profile['runtime']['read_timeout_seconds'], 42)
        self.assertEqual(profile['sources']['runtime']['request_output_tokens'], 'override')
        self.assertEqual(profile['sources']['limits']['max_output_tokens'], 'provider_api')

    def test_new_context_budget_is_not_a_manual_claim_of_real_capacity(self):
        with temporary() as root:
            store, row = registry(root)
            store.update_capabilities(row['id'], {'context_tokens': 120000})
            profile = store.resolve()['runtime_profile']
            self.assertEqual(profile['runtime']['context_tokens'], 120000)
            self.assertIsNone(profile['limits']['context_tokens'])
            self.assertEqual(profile['sources']['limits']['context_tokens'], 'unknown')
            store.update_capabilities(row['id'], {}, reset_fields=['context_tokens'])
            self.assertEqual(store.resolve()['runtime_profile']['runtime']['context_tokens'], 65536)

    def test_default_change_does_not_change_model_binding_or_old_snapshot(self):
        with temporary() as root:
            store, row = registry(root)
            first = store.learning_plan()
            store.set_runtime_defaults({'request_output_tokens': 4096})
            self.assertEqual(store.models()[0]['revision'], row['revision'])
            self.assertEqual(first['roles']['teach']['runtime_profile']['runtime']['request_output_tokens'], 8192)
            self.assertEqual(store.learning_plan()['roles']['teach']['runtime_profile']['runtime']['request_output_tokens'], 4096)

    def test_reset_is_explicit_per_field_or_all(self):
        with temporary() as root:
            store, row = registry(root)
            store.update_capabilities(row['id'], {'thinking': True, 'read_timeout_seconds': 60})
            store.update_capabilities(row['id'], {'request_output_tokens': 9000})
            self.assertTrue(store.resolve()['runtime_profile']['runtime']['thinking'])
            store.update_capabilities(row['id'], {}, reset_fields=['thinking'])
            self.assertIsNone(store.resolve()['runtime_profile']['runtime']['thinking'])
            self.assertEqual(store.resolve()['runtime_profile']['runtime']['read_timeout_seconds'], 60)
            store.update_capabilities(row['id'], {}, reset_all=True)
            self.assertEqual(store.models()[0]['capabilities'], {})
            self.assertEqual(store.resolve()['runtime_profile']['runtime']['request_output_tokens'], 8192)

    def test_legacy_snapshot_has_no_new_defaults(self):
        caps = {'context_tokens': 1000000, 'max_output_tokens': 131072,
                'request_output_tokens': 65536, 'read_timeout_seconds': 300, 'thinking': True}
        value = legacy_runtime_profile(caps)
        self.assertEqual(value['runtime']['request_output_tokens'], 65536)
        self.assertEqual(value['sources']['runtime']['thinking'], 'legacy')
        with self.assertRaises(RuntimePolicyError):
            legacy_runtime_profile({'thinking': True})

    def test_invalid_values_do_not_destroy_registry(self):
        with temporary() as root:
            store, row = registry(root)
            before = store.path.read_bytes()
            for values in ({'context_tokens': True}, {'read_timeout_seconds': 0},
                           {'thinking': 'true'}, {'api_key': 'synthetic'}):
                with self.assertRaises(RuntimePolicyError):
                    store.update_capabilities(row['id'], values)
                self.assertEqual(store.path.read_bytes(), before)

    def test_cache_unknown_fields_and_nan_are_not_trusted(self):
        with temporary() as root:
            store, row = registry(root)
            target = metadata_target(row['provider_id'], 'https://synthetic.example/v1', row['model_name'])
            directory = cache_root(store.root)
            directory.mkdir(parents=True)
            path = directory / (target_key(target) + '.json')
            for extra in ({'api_key': 'synthetic'}, {'fetched_at': float('nan')}):
                value = {'version': 1, 'target': target, 'limits': {'max_output_tokens': 7000},
                         'fetched_at': 1, 'attempted_at': 1, **extra}
                path.write_text(json.dumps(value), encoding='utf-8')
                self.assertEqual(load_metadata(directory, target)['limits'], {})


if __name__ == '__main__':
    unittest.main()
