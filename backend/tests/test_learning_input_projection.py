"""输入知识保持、可逆资源映射和稳定前缀。"""

import unittest
import hashlib
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app/services/learning"))
from agent import input_projection as projection
from agent.contracts import AgentError, canonical, identity


class ProjectionTests(unittest.TestCase):
    def payload(self):
        return {'goal': {'goal': '掌握完整知识'}, 'sections': [{'section_id': 'a' * 64,
            'id': '不可外发的内部来源字段', 'revision': '私有散列', 'title': '共同课程前缀很长很长很长第一篇',
            'line_start': 3, 'start': 20, 'end': 80, 'remaining_cursor': '',
            'text': '# 原文\n知识逐字保留。\n![图](https://example.invalid/resources/very-long-image-address-001.png)'}]}

    def test_body_and_metadata_are_separate_and_reversible(self):
        payload = self.payload()
        messages, context = projection.messages('系统', 'analyse', payload, 10000)
        serialized = canonical(messages)
        self.assertNotIn('不可外发的内部来源字段', serialized)
        self.assertNotIn('私有散列', serialized)
        self.assertIn('a' * 64, serialized)
        body = messages[-2]['content'].split('：\n', 1)[1]
        self.assertEqual(projection.restore(body, context), payload['sections'][0]['text'])
        self.assertEqual(len(context['resources']), 1)

    def test_cursor_only_changes_last_message(self):
        payload = self.payload()
        first, context = projection.messages('系统', 'analyse', payload, 10000)
        payload['sections'][0]['remaining_cursor'] = '继续第二页'
        second, other = projection.messages('系统', 'analyse', payload, 10000)
        self.assertEqual(first[:-1], second[:-1])
        self.assertNotEqual(first[-1], second[-1])
        self.assertEqual(context, other)

    def test_code_external_text_and_short_images_are_preserved(self):
        uri = 'https://example.invalid/very-long-images/long-name-0000000.png'
        body = f'`![图]({uri})`\n```md\n![图]({uri})\n```\n原文地址 {uri}\n![短](a.png)'
        resources = {}
        self.assertEqual(projection.project_text(body, resources), body)
        self.assertEqual(resources, {})

    def test_reference_images_shared_resource_and_tool_result(self):
        uri = 'https://example.invalid/very-long-images/long-name-0000000.png'
        body = f'![一][pic]\n![二]({uri})\n[pic]: {uri}\n'
        context = {'resources': {}}
        projected = projection.tool_result({'text': body}, context)
        self.assertEqual(len(context['resources']), 1)
        self.assertEqual(projection.restore(projected, context), {'text': body})

    def test_unknown_resource_marker_stops_publication(self):
        with self.assertRaises(AgentError):
            projection.restore('![图](bnr:' + 'a' * 16 + ')', {'resources': {}})

    def test_literal_markers_in_original_knowledge_keep_their_bytes(self):
        payload = self.payload()
        payload['sections'][0]['text'] += '\n`bnr:' + 'b' * 16 + '` 是原文示例。'
        messages, context = projection.messages('系统', 'analyse', payload)
        body = messages[-2]['content'].split('：\n', 1)[1]
        self.assertEqual(projection.restore(body, context), payload['sections'][0]['text'])

    def test_literal_collision_in_another_field_uses_a_longer_marker(self):
        payload = self.payload()
        uri = 'https://example.invalid/very-long-original-image-00000000.png'
        marker = 'bnr:' + hashlib.sha256(uri.encode('utf-8')).hexdigest()[:16]
        payload['goal'] = {'goal': '原文标记 ' + marker}
        payload['sections'][0]['text'] = '![图](' + uri + ')'
        messages, context = projection.messages('系统', 'analyse', payload)
        self.assertNotIn(marker, context['resources'])
        self.assertEqual(projection.restore(payload['goal'], context), payload['goal'])
        body = messages[-2]['content'].split('：\n', 1)[1]
        self.assertEqual(projection.restore(body, context), payload['sections'][0]['text'])

    def test_route_keeps_full_global_index_and_dynamic_explanations(self):
        index = [{'id': 'a', 'title': '一', 'prerequisites': []}, {'id': 'b', 'title': '二', 'prerequisites': ['一']}]
        payload = {'goal': {}, 'knowledge_index': index, 'concepts': [{'id': 'a', 'explanation': '完整解释甲'}]}
        first, _ = projection.messages('系统', 'route', payload)
        payload.update(concepts=[{'id': 'b', 'explanation': '完整解释乙'}], covered_concept_ids=['a'])
        second, _ = projection.messages('系统', 'route', payload)
        self.assertEqual(first[:-1], second[:-1])
        self.assertIn('完整解释乙', second[-1]['content'])
        self.assertIn('prerequisites', second[1]['content'])

    def test_teaching_keeps_dialogue_and_adds_only_changed_progress(self):
        payload = {'goal': {'goal': '目标'}, 'unit': {'title': '单元', 'objective': '独特的目标上下文'}, 'unit_activity_count': 0}
        first, context = projection.messages('系统', 'teach', payload)
        history = first + [{'role': 'assistant', 'content': '', 'reasoning_content': '合成协议思考',
            'tool_calls': [{'id': 'x', 'function': {'name': 'explain', 'arguments': '{}'}}]},
            {'role': 'tool', 'tool_call_id': 'x', 'content': '{"answer":"用户回答"}'}]
        payload['unit_activity_count'] = 1
        second, _ = projection.messages('系统', 'teach', payload, history=history, previous_context=context)
        self.assertEqual(second[:-1], history)
        self.assertEqual(canonical(second).count('独特的目标上下文'), 1)
        self.assertIn('用户回答', canonical(second))
        self.assertIn('合成协议思考', canonical(second))

    def test_legacy_teaching_context_can_be_reused(self):
        payload = {'goal': {'goal': '目标'}, 'unit': {'title': '原单元'}, 'unit_activity_count': 1}
        history = [{'role': 'system', 'content': '系统'}, {'role': 'user', 'content': canonical({'operation': 'teach', 'payload': payload})}]
        messages, _ = projection.messages('系统', 'teach', payload, history=history,
            previous_context={'unit_signature': identity([payload['goal'], payload['unit']])})
        self.assertEqual(messages[:-1], history)
        self.assertNotIn('原单元', messages[-1]['content'])

    def test_common_title_prefix_does_not_change_source(self):
        sources = [{'title': '共同课程前缀很长很长很长第1节'}, {'title': '共同课程前缀很长很长很长第2节'}]
        prefix = projection.title_prefix(sources)
        payload = self.payload()
        payload['source_title_prefix'] = prefix
        payload['sections'][0]['title'] = sources[0]['title']
        messages, _ = projection.messages('系统', 'analyse', payload)
        self.assertEqual(payload['sections'][0]['title'], sources[0]['title'])
        self.assertIn(prefix, messages[1]['content'])
