"""模拟SDK核验真实适配参数与私有结果，不发送网络请求。"""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.model import Model
from agent.contracts import AgentError
from agent.shared import shared_module
from agent.tools import tools_for
from model_runtime_test_support import frozen_config



class CompletionStream:
    def __init__(self, response):
        self.response = response
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        pass
    async def __aiter__(self):
        raw = self.response.choices[0].message.model_dump(exclude_none=True)
        if raw.get('tool_calls'):
            raw['tool_calls'] = [{'index': i, 'type': 'function', **call} for i,call in enumerate(raw['tool_calls'])]
        yield {'model': self.response.model, 'choices': [{'index': 0, 'delta': raw}]}
        yield {'model': self.response.model, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': self.response.choices[0].finish_reason}]}
        if self.response.usage:
            yield {'model': self.response.model, 'choices': [], 'usage': self.response.usage.model_dump()}

class Settings:
    def model_config(self, course=None, operation='teach'):
        return frozen_config({'mode': 'real', 'base_url': 'https://api.deepseek.com', 'model': 'deepseek-flash',
                'capabilities': shared_module('model_capabilities').resolve_capabilities('https://api.deepseek.com', 'deepseek-flash')})

    def model_key(self, course=None, operation='teach'):
        return 'synthetic-key-only'


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def test_notes_verification_rules_and_finish_tool_require_actual_body(self):
        from agent.model import NOTES_SYSTEM
        from agent.tools import note_finish_tool
        self.assertIn('knowledge_verification', NOTES_SYSTEM)
        for value in (NOTES_SYSTEM, note_finish_tool()['function']['description']):
            self.assertIn('fetch_web', value)
            self.assertIn('file_sources', value)
            self.assertIn('正文', value)

    def test_note_finish_requires_explicit_dispute_array(self):
        from agent.tools import note_finish_tool
        from jsonschema import Draft202012Validator, ValidationError
        schema = note_finish_tool()['function']['parameters']
        arguments = {'title': '整理完成', 'body': '变更及审阅依据', 'references': [], 'file_sources': []}
        with self.assertRaises(ValidationError):
            Draft202012Validator(schema).validate(arguments)
        Draft202012Validator(schema).validate({**arguments, 'disputes': []})
        with self.assertRaises(ValidationError):
            Draft202012Validator(schema).validate({**arguments, 'disputes': '无'})

    def test_feedback_content_diagnostic_preserves_code_api_and_original_error_signature(self):
        from agent.contracts import require_content_reference
        for body in ('选择 API 接口时先核对条件。', '按资料 A01 的条件说明。',
                     '代码中的 `选了 A` 保持原文。', '```python\nprint("选了 A")\n```\n解释代码。'):
            require_content_reference(body)
        for body, phrase in (('你选了 A，理解正确。', '选了 A'), ('**答案是B**。', '答案是B'), ('选择了 C。', '选择了 C')):
            with self.subTest(body=body), self.assertRaises(AgentError) as caught:
                require_content_reference(body)
            error = caught.exception
            self.assertEqual(error.category, 'option_content_required')
            self.assertFalse(error.details)
            self.assertTrue(hasattr(error, 'model_feedback'))
            self.assertEqual((error.model_feedback['path'], error.model_feedback['actual']), (['body'], phrase))

    async def test_complete_response_is_retained_before_stream_and_client_cleanup(self):
        import asyncio
        from test_learning_model_stream import SyntheticStream, chunk
        from test_learning_monitoring import MemoryArchive, Monitor
        for cleanup in ('stream', 'client'):
            with self.subTest(cleanup=cleanup):
                monitor = Monitor(MemoryArchive(), {'id': 'synthetic', 'learning_tools': {}})
                model = None
                def check_retained():
                    self.assertEqual(monitor.status()['status'], 'finishing')
                    self.assertIsNotNone(model.cached('paid'))
                    self.assertNotIn('synthetic-key-only', str(model.cached('paid')))
                class Stream(SyntheticStream):
                    async def __aexit__(self, *args):
                        check_retained()
                        if cleanup == 'stream':
                            raise asyncio.CancelledError()
                class SDK:
                    def __init__(self, **kwargs):
                        self.chat = SimpleNamespace(completions=self)
                    async def __aenter__(self):
                        return self
                    async def __aexit__(self, *args):
                        check_retained()
                        if cleanup == 'client':
                            raise RuntimeError('合成连接清理异常')
                    async def create(self, **kwargs):
                        return Stream([chunk({'content': '完整 synthetic-key-only 正文'}), chunk({}, 'stop')])
                model = Model(Settings(), SDK)
                result = await model.complete([{'role': 'user', 'content': '合成'}], tools_for('teach'),
                                              'teach', {}, monitor=monitor, attempt_id='paid')
                self.assertEqual(result, model.cached('paid'))
                self.assertEqual(monitor.status()['status'], 'finishing')
                monitor.finish('paid')
                await monitor.close()

    async def test_qwen_four_roles_keep_bound_model_thinking_limits_and_messages(self):
        calls = []
        class QwenSettings(Settings):
            registry = object()
            def model_config(self, course=None, operation='teach'):
                return frozen_config({'mode': 'real',
                    'base_url': 'https://synthetic-workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1',
                    'model': 'qwen3.8-27b', 'binding': {'model_id': operation, 'revision': 'synthetic'},
                    'capabilities': {'thinking': self.thinking, 'context_tokens': 1000000,
                        'max_output_tokens': 131072, 'request_output_tokens': 65536,
                        'read_timeout_seconds': 300}})
            def model_key(self, course=None, operation='teach'):
                return 'synthetic-key-only'
        class SDK:
            def __init__(self, **kwargs):
                calls.append(kwargs)
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                calls.append(kwargs)
                message = {'role': 'assistant', 'content': None, 'reasoning_content': '合成私有续接',
                    'tool_calls': [{'id': 'synthetic', 'type': 'function', 'function': {
                        'name': kwargs['tools'][0]['function']['name'], 'arguments': '{}'}}]}
                class Stream:
                    async def __aenter__(self):
                        return self
                    async def __aexit__(self, *args):
                        pass
                    async def __aiter__(self):
                        delta = {**message, 'tool_calls': [{'index': 0, **message['tool_calls'][0]}]}
                        yield {'model': 'qwen3.8-27b', 'choices': [{'index': 0, 'delta': delta}]}
                        yield {'model': 'qwen3.8-27b', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}
                return Stream()
        for thinking in (True, False):
            for operation in ('guide', 'analyse', 'route', 'teach'):
                with self.subTest(thinking=thinking, operation=operation):
                    settings = QwenSettings()
                    settings.thinking = thinking
                    tools = tools_for(operation)
                    messages = [{'role': 'user', 'content': '合成输入'}]
                    result = await Model(settings, SDK).complete(messages, tools, operation, {}, course={})
                    self.assertEqual(calls[-1]['tool_choice'], 'auto')
                    self.assertEqual(calls[-1]['extra_body'], {'enable_thinking': thinking})
                    self.assertEqual(calls[-1]['max_tokens'], 65536)
                    self.assertTrue(calls[-1]['stream'])
                    self.assertEqual(calls[-1]['stream_options'], {'include_usage': True})
                    self.assertEqual(calls[-1]['model'], 'qwen3.8-27b')
                    self.assertEqual(calls[-1]['messages'], messages)
                    self.assertEqual(calls[-1]['tools'], tools)
                    self.assertIsNone(calls[-2]['timeout'].read)
                    self.assertEqual(calls[-2]['timeout'].connect, 300)
                    self.assertEqual(calls[-2]['max_retries'], 0)
                    self.assertEqual(result['model_binding']['model_id'], operation)
                    self.assertEqual(result['message']['reasoning_content'], '合成私有续接')
        self.assertEqual(len(calls), 16)

    async def test_every_operation_uses_its_bound_config_and_masks_its_actual_key(self):
        calls = []
        class ManagedSettings(Settings):
            registry = object()
            def model_config(self, course=None, operation='teach'):
                return {**super().model_config(), 'binding': {'model_id': operation, 'revision': 'synthetic'}}
            def model_key(self, course=None, operation='teach'):
                return 'synthetic-' + operation + '-secret'
        class SDK:
            def __init__(self, **kwargs):
                self.key = kwargs['api_key']
                calls.append(kwargs)
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                message = SimpleNamespace(model_dump=lambda **opts: {'role': 'assistant', 'content': self.key,
                    'tool_calls': [], 'reasoning_content': '合成思考 ' + self.key})
                return CompletionStream(SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='stop')],
                                       usage=None, model='合成供应商报告型号'))
        for operation in ('guide', 'analyse', 'route', 'teach'):
            result = await Model(ManagedSettings(), SDK).complete([], tools_for(operation), operation, {}, course={})
            self.assertEqual(calls[-1]['api_key'], 'synthetic-' + operation + '-secret')
            self.assertNotIn(calls[-1]['api_key'], str(result))
            self.assertEqual(result['operation'], operation)
            self.assertEqual(result['model_binding']['model_id'], operation)

    async def test_tool_parameters_reasoning_and_cached_usage_preserved(self):
        calls = []

        class SDK:
            def __init__(self, **kwargs):
                calls.append(kwargs)
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def create(self, **kwargs):
                calls.append(kwargs)
                message = SimpleNamespace(model_dump=lambda **opts: {
                    'role': 'assistant', 'reasoning_content': '合成教学推理 synthetic-key-only',
                    'tool_calls': [{'id': 'synthetic', 'function': {'name': 'ask_choice', 'arguments': '{}'}}]})
                usage = SimpleNamespace(model_dump=lambda **opts: {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80})
                return CompletionStream(SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='tool_calls')],
                                       usage=usage, model='synthetic-model'))

        settings = Settings()
        result = await Model(settings, SDK).complete([{'role': 'user', 'content': '合成输入'}], tools_for('guide'), 'guide', {})
        self.assertEqual(calls[0]['max_retries'], 0)
        self.assertEqual(calls[1]['max_tokens'], settings.model_config()['capabilities']['request_output_tokens'])
        self.assertEqual(calls[1]['tool_choice'], 'auto')
        self.assertIn('合成教学推理', result['message']['reasoning_content'])
        self.assertNotIn('synthetic-key-only', str(result))
        self.assertEqual(result['usage']['prompt_cache_hit_tokens'], 80)

    async def test_network_uncertainty_is_not_automatically_retried(self):
        calls = []
        class APIConnectionError(Exception):
            pass
        def failing(**kwargs):
            calls.append(True)
            raise APIConnectionError('不应外显的合成供应商错误')
        with self.assertRaises(AgentError) as caught:
            await Model(Settings(), failing).complete([], tools_for('guide'), 'guide', {})
        self.assertEqual(caught.exception.category, 'request_uncertain')
        self.assertEqual(len(calls), 1)
        self.assertNotIn('供应商', str(caught.exception))
