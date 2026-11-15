"""只用合成SDK碎片验证完整响应、费用不确定边界与精确协议选择。"""
from model_runtime_test_support import frozen_config
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'app/services/learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.contracts import AgentError
from agent.model import Model
from agent.model_stream import read_completion_stream, StreamIncomplete
from agent.shared import shared_module


def chunk(delta=None, finish=None, usage=None):
    choices = [] if delta is None and finish is None else [
        {'index': 0, 'delta': delta or {}, 'finish_reason': finish}]
    return {'model': 'qwen3.8-27b', 'choices': choices, 'usage': usage}


def tool(index, identifier=None, name=None, arguments=None):
    value = {'index': index, 'function': {}}
    if identifier is not None:
        value.update(id=identifier, type='function')
    if name is not None:
        value['function']['name'] = name
    if arguments is not None:
        value['function']['arguments'] = arguments
    return value


class SyntheticStream:
    def __init__(self, rows, failure=None):
        self.rows, self.failure, self.closed = rows, failure, False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def __aiter__(self):
        for row in self.rows:
            yield row
        if self.failure:
            raise self.failure


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_tools_join_by_index_and_keep_reasoning_usage(self):
        rows = [chunk({'role': 'assistant', 'reasoning_content': '合成思考'}),
            chunk({'reasoning_content': '续段', 'tool_calls': [tool(1, 'call-', 'ask_', '{"b":')]}),
            chunk({'content': '合成文本', 'tool_calls': [tool(0, 'first', 'explain', '{}'),
                tool(1, 'two', 'choice', '2}')]}), chunk({}, 'tool_calls'),
            chunk(usage={'prompt_tokens': 10, 'completion_tokens': 3, 'total_tokens': 13,
                         'completion_tokens_details': {'reasoning_tokens': 2}})]
        before = deepcopy(rows)
        result = await read_completion_stream(SyntheticStream(rows))
        self.assertEqual(rows, before)
        self.assertEqual(result['message']['content'], '合成文本')
        self.assertEqual(result['message']['reasoning_content'], '合成思考续段')
        self.assertEqual(result['message']['tool_calls'], [
            {'id': 'first', 'type': 'function', 'function': {'name': 'explain', 'arguments': '{}'}},
            {'id': 'call-two', 'type': 'function', 'function': {'name': 'ask_choice', 'arguments': '{"b":2}'}}])
        self.assertEqual(result['usage']['completion_tokens_details']['reasoning_tokens'], 2)

    async def test_real_installed_sdk_chunk_is_supported(self):
        from openai.types.chat import ChatCompletionChunk
        row = ChatCompletionChunk(id='synthetic', object='chat.completion.chunk', created=1,
            model='qwen3.8-27b', choices=[{'index': 0, 'delta': {'role': 'assistant', 'content': '合成'}, 'finish_reason': None}])
        result = await read_completion_stream(SyntheticStream([row, chunk({}, 'stop')]))
        self.assertEqual(result['message']['content'], '合成')

    async def test_absent_usage_stays_unknown_and_plain_text_still_needs_graph_validation(self):
        result = await read_completion_stream(SyntheticStream([chunk({'content': '合成非工具文本'}), chunk({}, 'stop')]))
        self.assertEqual(result['usage'], {})
        self.assertEqual(result['finish_reason'], 'stop')
        self.assertFalse(result['message'].get('tool_calls'))

    async def test_length_is_preserved_for_existing_truncation_rules(self):
        result = await read_completion_stream(SyntheticStream([chunk({'tool_calls': [tool(0, 'call', 'explain', '{')]}), chunk({}, 'length')]))
        self.assertEqual(result['finish_reason'], 'length')
        self.assertEqual(result['message']['tool_calls'][0]['function']['arguments'], '{')

    async def test_empty_or_unfinished_stream_is_never_a_saved_response(self):
        for rows in ([], [chunk({'reasoning_content': '合成未完成'})], [chunk({'tool_calls': [tool(0, 'id', 'explain', '{}')]})]):
            with self.subTest(rows=len(rows)), self.assertRaises(StreamIncomplete):
                await read_completion_stream(SyntheticStream(rows))

    async def test_disconnect_before_or_after_finish_remains_uncertain(self):
        for rows in ([chunk({'content': '半段'})], [chunk({}, 'stop')]):
            with self.subTest(rows=rows), self.assertRaises(StreamIncomplete) as error:
                await read_completion_stream(SyntheticStream(rows, OSError('合成私有底层信息')))
            self.assertNotIn('私有', str(error.exception))

    async def test_incomplete_tool_or_non_text_fragment_is_rejected(self):
        for value in (tool(0, name='explain', arguments='{}'), tool(0, 'id', arguments='{}'),
                      tool(0, 'id', 'explain', {'not': 'a fragment'}), tool(-1, 'id', 'explain', '{}')):
            with self.subTest(value=value), self.assertRaises(StreamIncomplete):
                await read_completion_stream(SyntheticStream([chunk({'tool_calls': [value]}), chunk({}, 'tool_calls')]))

    async def test_after_finish_payload_or_second_finish_is_not_accepted(self):
        for extra in (chunk({'content': '迟到正文'}), chunk({}, 'stop')):
            with self.subTest(extra=extra), self.assertRaises(StreamIncomplete):
                await read_completion_stream(SyntheticStream([chunk({}, 'stop'), extra]))

    async def test_choice_or_reported_model_switch_does_not_merge_unrelated_output(self):
        other = chunk({'content': '合成'}); other['choices'][0]['index'] = 1
        model = chunk({}, 'stop'); model['model'] = 'different-model'
        for rows in ([other, chunk({}, 'stop')], [chunk({'content': '合成'}), model]):
            with self.subTest(rows=rows), self.assertRaises(StreamIncomplete):
                await read_completion_stream(SyntheticStream(rows))

    async def test_error_event_after_finish_is_not_silently_ignored(self):
        with self.assertRaises(StreamIncomplete) as error:
            await read_completion_stream(SyntheticStream([chunk({}, 'stop'), {'error': {'message': '合成私有错误'}}]))
        self.assertNotIn('私有', str(error.exception))

    async def test_only_exact_official_qwen_formal_requests_select_streaming(self):
        protocol = shared_module('model_protocol')
        value = {'base_url': 'https://synthetic.cn-beijing.maas.aliyuncs.com/compatible-mode/v1', 'model': 'qwen3.8-27b'}
        self.assertTrue(protocol.request_streaming(value, 'teaching'))
        self.assertFalse(protocol.request_streaming(value, 'probe'))
        for changes in ({'model': 'qwen3.8-27b-other'}, {'base_url': 'https://fake.aliyuncs.com/compatible-mode/v1'},
                        {'base_url': 'https://dashscope.aliyuncs.com.evil.invalid/compatible-mode/v1'},
                        {'base_url': 'https://api.deepseek.com/v1', 'model': 'deepseek-flash'}):
            with self.subTest(changes=changes):
                self.assertFalse(protocol.request_streaming({**value, **changes}, 'teaching'))


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def settings(self):
        return SimpleNamespace(model_config=lambda *args, **kwargs: frozen_config({'mode': 'real', 'model': 'qwen3.8-27b',
            'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'capabilities': {'thinking': True, 'context_tokens': 1000000, 'request_output_tokens': 65536, 'read_timeout_seconds': 300}}),
            model_key=lambda *args, **kwargs: 'synthetic-secret-only')

    def sdk(self, stream):
        calls = []
        class SDK:
            def __init__(self, **kwargs):
                calls.append(('client', kwargs))
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                calls.append(('request', kwargs))
                return stream
        return SDK, calls

    async def test_whole_stream_is_masked_and_uses_original_budget_once(self):
        stream = SyntheticStream([chunk({'reasoning_content': 'synthetic-secret-only', 'content': '合成'}),
            chunk({'tool_calls': [tool(0, 'synthetic-secret-only', 'explain', '{"body":"synthetic-secret-only"}')]}),
            chunk({}, 'tool_calls'), chunk(usage={'total_tokens': 5})])
        sdk, calls = self.sdk(stream)
        response = await Model(self.settings(), sdk).complete([], [], 'teach', {})
        self.assertTrue(stream.closed)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1]['max_retries'], 0)
        self.assertIsNone(calls[0][1]['timeout'].read)
        self.assertEqual(calls[0][1]['timeout'].connect, 300)
        self.assertEqual(calls[1][1]['max_tokens'], 65536)
        self.assertEqual(calls[1][1]['stream'], True)
        self.assertEqual(calls[1][1]['stream_options'], {'include_usage': True})
        self.assertEqual(calls[1][1]['extra_body'], {'enable_thinking': True})
        self.assertNotIn('synthetic-secret-only', str(response))

    async def test_partial_stream_has_no_response_and_is_never_retried_or_falls_back(self):
        for stream in (SyntheticStream([chunk({'content': '合成半段'})]),
                       SyntheticStream([], ValueError('合成供应商私有文本'))):
            sdk, calls = self.sdk(stream)
            with self.assertRaises(AgentError) as error:
                await Model(self.settings(), sdk).complete([], [], 'analyse', {})
            self.assertEqual(error.exception.category, 'request_uncertain')
            self.assertEqual(len(calls), 2)
            self.assertTrue(stream.closed)
            self.assertNotIn('私有', str(error.exception))


if __name__ == '__main__':
    unittest.main()
