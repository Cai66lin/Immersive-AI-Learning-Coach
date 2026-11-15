"""模型缓存与任务映射只用模拟适配器，不请求真实模型。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import task_trash_test_support
from app.services.task_control_state import CheckpointInvalid
from bilinote_runtime.history_transfer.checkpoints import guard_gpt, runtime_payload


class CheckpointTransferTests(unittest.TestCase):
    def test_model_mapping_preserves_original_payload_and_requires_revision(self):
        job = {'task_id': 'synthetic', 'generation': 1, 'payload': {'provider_id': 'old', 'model_name': 'model'}}
        repository = Mock()
        repository.history_transfer.return_value = {'generation': 1, 'reason': 'ready', 'frontend_saved': 1,
            'binding': json.dumps({'model_id': 1, 'revision': 'saved'})}
        registry = Mock()
        registry.resolve.return_value = {'model': 'model', 'provider_id': 'project'}
        self.assertEqual(runtime_payload(repository, job, registry)['provider_id'], 'project')
        self.assertEqual(job['payload']['provider_id'], 'old')
        registry.resolve.assert_called_once_with('generation', binding={'model_id': 1, 'revision': 'saved'}, secret=False)
        registry.resolve.side_effect = ValueError('synthetic')
        with self.assertRaises(CheckpointInvalid):
            runtime_payload(repository, job, registry)

    def test_uncertain_mapping_stops_without_registry_lookup(self):
        repository, registry = Mock(), Mock()
        repository.history_transfer.return_value = {'generation': 1, 'reason': 'model_mapping_required', 'frontend_saved': 1, 'binding': None}
        with self.assertRaises(CheckpointInvalid):
            runtime_payload(repository, {'task_id': 'synthetic', 'generation': 1, 'payload': {}}, registry)
        registry.resolve.assert_not_called()

    def test_mismatching_chunk_signature_keeps_bytes_and_never_calls_old_deleting_loader(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'synthetic.gpt.checkpoint.json'
            data = json.dumps({'version': 1, 'source_signature': 'source', 'partials': ['saved']})
            path.write_text(data, encoding='utf-8')
            old = Mock()
            gpt = Mock(_checkpoint_path=lambda key: path, _load_checkpoint=old)
            guarded = guard_gpt(gpt, True)
            with self.assertRaises(CheckpointInvalid):
                guarded._load_checkpoint('key', 'changed')
            old.assert_not_called()
            self.assertEqual(path.read_text(encoding='utf-8'), data)
            guarded._load_checkpoint('key', 'source')
            old.assert_called_once_with('key', 'source')

    def test_missing_registered_chunk_never_silently_restarts(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'saved.gpt.checkpoint.json'
            old = Mock()
            guarded = guard_gpt(Mock(_checkpoint_path=lambda key: path, _load_checkpoint=old), True, {path.name})
            with self.assertRaises(CheckpointInvalid):
                guarded._load_checkpoint('key', 'source')
            old.assert_not_called()


if __name__ == '__main__':
    unittest.main()
