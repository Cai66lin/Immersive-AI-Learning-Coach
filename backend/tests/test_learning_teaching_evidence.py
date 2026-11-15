from copy import deepcopy
from model_runtime_test_support import frozen_config
from types import SimpleNamespace

from learning_teaching_test_support import TeachingTest, Index, memory_record, policy
from agent.archive import Archive
from agent.contracts import AgentError, canonical
from agent.evidence import Evidence
from agent.input_projection import messages
from agent.memory import Memory
from agent.model import Model, SYSTEM, tool_response
from agent.tools import tools_for


class EvidenceTests(TeachingTest):
    async def test_frozen_related_review_binding_is_checked_even_without_memory_history(self):
        from learning_teaching_test_support import Index, memory_record
        from agent.memory import Memory
        from types import SimpleNamespace
        memory = Memory(Index())
        row = await memory.change(self.store, 'related-freeze', record=memory_record(scope={'kind': 'general', 'versions': {}}))
        evidence = Evidence(Archive(self.store, 'b'), SimpleNamespace(memory=memory))
        context = {'review_memory_bindings': [{'id': row['id'], 'revision': row['revision']}],
                   'memory_policy_allowed': True, 'knowledge_environment': {}}
        messages = [{'role': 'user', 'content': row['body']}]
        self.assertEqual(await evidence.refresh_messages(messages, context), messages)
        await memory.change(self.store, 'related-freeze-delete', memory_id=row['id'], expected_revision=row['revision'], delete=True)
        with self.assertRaisesRegex(AgentError, 'memory_context_changed'):
            await evidence.refresh_messages(messages, context)

    def fixture(self):
        index = Index()
        index.search = lambda snapshot, query, sources: [{'source_id': 's', 'revision': 'v1',
            'text': '课程原文证据：先理解输入再核验输出。', 'start': 0, 'end': 22}]
        memory = Memory(index)
        services = SimpleNamespace(retrieval=index, memory=memory)
        archive = Archive(self.store, 'b')
        course = {'id': 'b', 'sources': [{'id': 's', 'revision': 'v1', 'title': '合成资料'}],
                  **policy()}
        unit = {'title': '输入与输出', 'objective': '理解核对步骤', 'source_ids': ['s'],
                'concept_ids': ['k'], 'prerequisite_concept_ids': []}
        return archive, course, unit, services

    async def test_code_assembled_evidence_reaches_actual_sdk_request(self):
        archive, course, unit, services = self.fixture()
        await services.memory.change(self.store, 'memory', record=memory_record())
        payload = {'unit': unit, 'goal': {}, 'teaching_evidence': await Evidence(archive, services).context(
            course, unit, [{'id': 'k', 'title': '概念', 'explanation': '完整知识解释'}])}
        projected, _ = messages(SYSTEM, 'teach', payload)
        sent = []
        raw = tool_response('explain', {'title': '合成讲解', 'body': '有依据的讲解'})['message']
        from test_learning_agent_model import CompletionStream
        class SDK:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                sent.append(deepcopy(kwargs))
                return CompletionStream(SimpleNamespace(model='deepseek-flash', usage=None, choices=[SimpleNamespace(
                    finish_reason='tool_calls', message=SimpleNamespace(model_dump=lambda **_: raw))]))
        settings = SimpleNamespace(model_config=lambda *args, **kwargs: frozen_config({'mode': 'real', 'base_url': 'https://api.deepseek.com',
            'model': 'deepseek-flash', 'capabilities': {'thinking': False, 'context_tokens': 1000000,
                'request_output_tokens': 65536, 'read_timeout_seconds': 300}}), model_key=lambda *args, **kwargs: 'synthetic-key')
        await Model(settings, SDK).complete(projected, tools_for('teach'), 'teach', payload)
        serialized = canonical(sent[0]['messages'])
        self.assertIn('课程原文证据', serialized)
        self.assertIn('完整知识解释', serialized)
        self.assertIn('先核对输入和适用版本', serialized)
        self.assertIn('payload.unit.concept_ids', serialized)
        declarations = {row['function']['name']: row['function']['parameters'] for row in sent[0]['tools']}
        for name in ('explain', 'show_example', 'offer_practice', 'ask_choice', 'give_feedback', 'collect_summary', 'complete_unit'):
            self.assertIn('payload.unit.concept_ids', declarations[name]['properties']['knowledge_ids']['description'])
        self.assertIn('memory_id', serialized)
        self.assertIn('正文引用实际选项文字', serialized)
        feedback = next(row['function'] for row in sent[0]['tools'] if row['function']['name'] == 'give_feedback')
        self.assertIn('正文引用实际选项文字', feedback['description'])
        self.assertEqual(len(sent), 1)

    async def test_correction_removes_old_history_but_keeps_updated_memory(self):
        archive, course, unit, services = self.fixture()
        row = await services.memory.change(self.store, 'old', record=memory_record(body='旧记忆\n完整正文'))
        first = await Evidence(archive, services).context(course, unit, [])
        history, context = messages(SYSTEM, 'teach', {'unit': unit, 'teaching_evidence': first})
        await services.memory.change(self.store, 'edit', memory_id=row['id'], expected_revision=1, body='更正后的新记忆')
        second = await Evidence(archive, services).context(course, unit, [])
        next_messages, next_context = messages(SYSTEM, 'teach', {'unit': unit, 'teaching_evidence': second},
                                              history=history, previous_context=context)
        refreshed = await Evidence(archive, services).refresh_messages(next_messages, next_context)
        self.assertNotIn('旧记忆', canonical(refreshed))
        self.assertIn('更正后的新记忆', canonical(refreshed))

    async def test_unsafe_reasoning_continuation_stops_and_frozen_activity_keeps_origin(self):
        archive, course, unit, services = self.fixture()
        row = await services.memory.change(self.store, 'old', record=memory_record(body='旧记忆\n完整正文'))
        context_rows = await Evidence(archive, services).context(course, unit, [])
        projected, context = messages(SYSTEM, 'teach', {'unit': unit, 'teaching_evidence': context_rows})
        await services.memory.change(self.store, 'delete', memory_id=row['id'], expected_revision=1, delete=True)
        with self.assertRaisesRegex(AgentError, 'memory_context_changed'):
            await Evidence(archive, services).refresh_messages([*projected,
                {'role': 'assistant', 'reasoning_content': '旧记忆\n完整正文', 'content': ''}], context)
        refs = context['memory_evidence_refs']
        await Evidence(archive, services).references(course, refs, frozen_refs=refs)
        with self.assertRaisesRegex(AgentError, 'memory_changed'):
            await Evidence(archive, services).read(course, refs[0])
