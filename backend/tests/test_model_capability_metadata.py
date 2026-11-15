"""模拟供应商目录，验证能力查询不产生推理或修改模型身份。"""

import json
from pathlib import Path
import threading
import unittest

from bilinote_runtime.model_registry import RegistryError
from bilinote_runtime.model_runtime_policy import cache_root
from model_runtime_test_support import module, registry, temporary

metadata = module('app/services/model_capability_metadata.py')


class MetadataTests(unittest.TestCase):
    def test_only_explicit_fields_are_consumed(self):
        self.assertEqual(metadata.extract_limits({'id': 'vision-thinking-large'}), {})
        self.assertEqual(metadata.extract_limits({'context_length': True, 'supports_tools': 'yes'}), {})
        self.assertEqual(metadata.extract_limits({'context_window': 128000, 'supports_vision': True,
            'capabilities': {'max_output_tokens': 32000}, 'api_key': 'synthetic'}),
            {'context_tokens': 128000, 'max_output_tokens': 32000, 'vision': True})

    def test_cached_metadata_does_not_mutate_manual_values_or_binding(self):
        with temporary() as root:
            store, row = registry(root)
            store.update_capabilities(row['id'], {'request_output_tokens': 9000})
            before = store.path.read_bytes()
            calls = []
            def fetch(provider):
                calls.append(provider['id'])
                return [{'id': row['model_name'], 'context_window': 64000, 'api_key': 'synthetic-private'}]
            first = metadata.refresh_metadata(store, row['id'], fetcher=fetch, clock=lambda: 100)
            metadata.refresh_metadata(store, row['id'], fetcher=fetch, clock=lambda: 101)
            self.assertEqual(calls, ['synthetic'])
            self.assertEqual(first['runtime_profile']['limits']['context_tokens'], 64000)
            self.assertEqual(first['runtime_profile']['runtime']['request_output_tokens'], 9000)
            self.assertEqual(store.path.read_bytes(), before)
            for path in cache_root(store.root).glob('*.json'):
                self.assertNotIn('synthetic-private', path.read_text(encoding='utf-8'))
                self.assertNotIn('synthetic-key-only', path.read_text(encoding='utf-8'))

    def test_missing_metadata_is_not_a_failed_model(self):
        with temporary() as root:
            store, row = registry(root)
            result = metadata.refresh_metadata(store, row['id'], fetcher=lambda _: [{'id': row['model_name']}])
            self.assertEqual(result['metadata']['state'], 'not_provided')
            self.assertEqual(result['runtime_profile']['runtime']['request_output_tokens'], 8192)

    def test_failure_retains_prior_limits_and_has_no_loop(self):
        with temporary() as root:
            store, row = registry(root)
            metadata.refresh_metadata(store, row['id'], fetcher=lambda _: [
                {'id': row['model_name'], 'max_output_tokens': 4000}], clock=lambda: 1)
            calls = []
            def fail(_):
                calls.append(1)
                raise RuntimeError('synthetic-private-error')
            failed = metadata.refresh_metadata(store, row['id'], fetcher=fail, clock=lambda: 90000)
            metadata.refresh_metadata(store, row['id'], fetcher=fail, clock=lambda: 90001)
            self.assertEqual(calls, [1])
            self.assertEqual(failed['runtime_profile']['limits']['max_output_tokens'], 4000)
            self.assertEqual(failed['metadata']['reason'], 'metadata_unavailable')

    def test_late_changed_target_is_not_published(self):
        with temporary() as root:
            store, row = registry(root)
            def fetch(_):
                store.save_provider('synthetic', base_url='https://changed.example/v1', confirm_address_reuse=True)
                return [{'id': row['model_name'], 'context_length': 128000}]
            with self.assertRaises(RegistryError):
                metadata.refresh_metadata(store, row['id'], fetcher=fetch)
            self.assertFalse(cache_root(store.root).exists())

    def test_inflight_requests_share_one_fetch(self):
        with temporary() as root:
            store, row = registry(root)
            started, finish = threading.Event(), threading.Event()
            calls, results = [], []
            def fetch(_):
                calls.append(1)
                started.set()
                if not finish.wait(3):
                    raise AssertionError('合成等待超时')
                return [{'id': row['model_name'], 'supports_tools': True}]
            thread = threading.Thread(target=lambda: results.append(metadata.refresh_metadata(
                store, row['id'], fetcher=fetch)))
            thread.start()
            self.assertTrue(started.wait(3))
            second = metadata.refresh_metadata(store, row['id'], fetcher=fetch)
            finish.set()
            thread.join(3)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(results), 1)
            self.assertEqual(second['metadata']['state'], 'loading')
            self.assertTrue(results[0]['runtime_profile']['limits']['tools'])


if __name__ == '__main__':
    unittest.main()
