"""真实适配方法与隔离仓库的运行冻结、请求和费用证据验证。"""

import ast
from copy import deepcopy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Optional
from unittest.mock import patch

from model_runtime_test_support import registry, module
from note_repository_test_support import RepositoryCase
from test_note_repository_calls import FakeClient
from bilinote_runtime.model_runtime_policy import validate_profile, ensure_request_budget, estimate_tokens, RequestBudgetError
from bilinote_runtime.note_repository.binding import bind_run, current_run, storage_enabled
from bilinote_runtime.note_repository.calls import PaidCalls, CallRejected
from bilinote_runtime.note_repository.resume import freeze_model_runtime, frozen_runtime


class GenerationRuntimeTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.registry, self.model = registry(self.root / 'configuration')
        self.frozen = freeze_model_runtime({'provider_id': 'synthetic', 'model_name': 'synthetic-model'}, self.registry)
        self.note_run()

    def adapter(self, client, profile):
        path = Path(__file__).resolve().parents[1] / 'app/gpt/universal_gpt.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        source = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'UniversalGPT')
        methods = {'__init__', '_chat_completion_create', '_is_temperature_unsupported_error', '_estimate_messages_bytes'}
        source.body = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in methods]
        namespace = dict(GPT=object, os=os, Path=Path, current_run=current_run, storage_enabled=storage_enabled,
                         PaidCalls=PaidCalls, CallRejected=CallRejected, validate_profile=validate_profile,
                         ensure_request_budget=ensure_request_budget, estimate_tokens=estimate_tokens)
        exec(compile(ast.Module(body=[source], type_ignores=[]), str(path), 'exec'), namespace)
        return namespace['UniversalGPT'](client, 'synthetic-model', runtime_profile=profile, base_url='https://synthetic.example/v1')

    def test_generation_stage_keeps_original_defaults_after_global_change(self):
        self.repository.save_stage('run-1', 'generation_runtime', self.frozen)
        self.registry.set_runtime_defaults({'request_output_tokens': 2048})
        restored = frozen_runtime(self.repository, 'run-1')
        self.assertEqual(restored, self.frozen)
        self.assertEqual(restored['runtime_profile']['runtime']['request_output_tokens'], 8192)
        self.assertNotIn('synthetic-key', str(restored))

    def test_old_run_does_not_receive_invented_runtime(self):
        self.assertIsNone(frozen_runtime(self.repository, 'run-1'))
        path = Path(__file__).resolve().parents[1] / 'app/services/note.py'
        source = ast.parse(path.read_text(encoding='utf-8'))
        owner = next(item for item in source.body if isinstance(item, ast.ClassDef) and item.name == 'NoteGenerator')
        method = next(item for item in owner.body if isinstance(item, ast.FunctionDef) and item.name == '_get_gpt')
        namespace = {'Optional': Optional, 'GPT': object, 'ProviderService': SimpleNamespace(get_provider_by_id=lambda _: {'api_key': 'synthetic', 'base_url': 'https://synthetic.example/v1'})}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
        with bind_run(self.repository, 'run-1') as binding:
            with self.assertRaisesRegex(Exception, 'runtime_configuration_unavailable'):
                namespace['_get_gpt'](SimpleNamespace(repository_run=binding), 'synthetic-model', 'synthetic')

    def test_actual_request_and_receipt_replay_use_frozen_output_timeout(self):
        protocol = module('app/services/learning/model_protocol.py')
        with patch.dict(sys.modules, {'app.services.learning.model_protocol': protocol}), bind_run(self.repository, 'run-1'):
            client = FakeClient()
            profile = self.frozen['runtime_profile']
            self.adapter(client, profile)._chat_completion_create([])
            self.adapter(client, profile)._chat_completion_create([])
            changed = deepcopy(profile)
            changed['runtime']['request_output_tokens'] = 4096
            with self.assertRaisesRegex(Exception, 'stage_conflict'):
                self.adapter(client, changed)._chat_completion_create([])
        self.assertEqual(len(client.requests), 1)
        self.assertEqual(client.requests[0]['max_tokens'], 8192)
        self.assertEqual(client.requests[0]['timeout'], 300)
        self.assertNotIn('runtime_profile', client.requests[0])
        saved = next(item['payload'] for item in self.repository.stages('run-1') if item['stage'] == 'model-request-0-configured')
        self.assertEqual(saved['max_tokens'], 8192)
        self.assertNotIn('messages', saved)

    def test_token_budget_splits_all_text_and_images_without_dropping_content(self):
        from app.gpt.request_chunker import RequestChunker
        profile = deepcopy(self.frozen['runtime_profile'])
        profile['runtime'].update(context_tokens=12000, request_output_tokens=512)
        with bind_run(self.repository, 'run-1'):
            adapter = self.adapter(FakeClient(), profile)
        def builder(segments, images):
            return [{'role': 'user', 'content': [{'type': 'text', 'text': ''.join(item['text'] for item in segments)},
                *[{'type': 'image_url', 'image_url': {'url': image}} for image in images]]}]
        text = '合成完整正文' * 1500
        images = ['data:image/png;base64,' + str(index) * 1000 for index in range(6)]
        chunks = RequestChunker(builder, adapter.max_request_bytes, adapter._estimate_messages_bytes).chunk([{'text': text}], images)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(''.join(item['text'] for chunk in chunks for item in chunk.segments), text)
        self.assertCountEqual([image for chunk in chunks for image in chunk.image_urls], images)
        for chunk in chunks:
            ensure_request_budget(builder(chunk.segments, chunk.image_urls), profile)

    def test_limit_conflict_blocks_before_call_intent(self):
        profile = deepcopy(self.frozen['runtime_profile'])
        profile['limits']['max_output_tokens'] = 4096
        profile['sources']['limits']['max_output_tokens'] = 'provider_api'
        client = FakeClient()
        with bind_run(self.repository, 'run-1'), self.assertRaises(RequestBudgetError):
            self.adapter(client, profile)._chat_completion_create([])
        self.assertEqual(client.requests, [])
        self.assertFalse(self.repository.run('run-1')['uncertain'])

    def test_transport_uncertain_is_never_resent_even_with_new_budget(self):
        protocol = module('app/services/learning/model_protocol.py')
        client = FakeClient([TimeoutError('合成断线')])
        with patch.dict(sys.modules, {'app.services.learning.model_protocol': protocol}), bind_run(self.repository, 'run-1'):
            for _ in range(2):
                with self.assertRaisesRegex(Exception, 'charge_uncertain'):
                    self.adapter(client, self.frozen['runtime_profile'])._chat_completion_create([])
        self.assertEqual(len(client.requests), 1)

    def test_truncated_paid_response_stays_saved_without_second_request(self):
        protocol = module('app/services/learning/model_protocol.py')
        response = SimpleNamespace(id='synthetic', model='synthetic-model', choices=[SimpleNamespace(
            message=SimpleNamespace(content='不完整合成'), finish_reason='length')], usage=None)
        client = FakeClient([response])
        with patch.dict(sys.modules, {'app.services.learning.model_protocol': protocol}), bind_run(self.repository, 'run-1'):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, '尚未完整结束'):
                    self.adapter(client, self.frozen['runtime_profile'])._chat_completion_create([])
        self.assertEqual(len(client.requests), 1)
