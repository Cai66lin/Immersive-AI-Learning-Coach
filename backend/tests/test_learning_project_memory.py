from learning_teaching_test_support import TeachingTest, Index, memory_record
from agent.contracts import AgentError
from agent.memory import Memory
from importlib.util import find_spec
import unittest


class MemoryTests(TeachingTest):
    async def test_unknown_knowledge_requires_scope_confirmation_and_exact_environment(self):
        memory = Memory(Index())
        row = await memory.change(self.store, 'save', record=memory_record(kind='knowledge'))
        self.assertEqual(row['status'], 'pending_confirmation')
        self.assertEqual(await memory.search(self.store, '输入'), [])
        row = await memory.change(self.store, 'general', memory_id=row['id'], expected_revision=1,
            body=row['body'], scope={'kind': 'general', 'versions': {}})
        self.assertEqual(len(await memory.search(self.store, '输入')), 1)
        row = await memory.change(self.store, 'scoped', memory_id=row['id'], expected_revision=2,
            body=row['body'], scope={'kind': 'versions', 'versions': {'Python': '3.12'}})
        self.assertEqual(await memory.search(self.store, '输入', version={'python': '3.11'}), [])
        self.assertEqual(await memory.search(self.store, '输入'), [])
        self.assertEqual((await memory.search(self.store, '输入', version={'python': '3.12'}))[0]['revision'], 3)

    async def test_scope_filter_precedes_semantic_candidates_and_keyword_fills_missing_hits(self):
        index = Index(); memory = Memory(index)
        for number in range(30):
            await memory.change(self.store, 'wrong-' + str(number), record=memory_record(
                body='needle.value ' + str(number), scope={'kind': 'versions', 'versions': {'python': '2.7'}}))
        correct = await memory.change(self.store, 'correct', record=memory_record(
            body='needle.value 精确符号', scope={'kind': 'versions', 'versions': {'python': '3.12'}}))
        def semantic(query, count, *, allowed):
            self.assertEqual(allowed, [correct['id']]); return []
        index.memory_search = semantic
        rows = await memory.search(self.store, 'needle.value', version={'python': '3.12'})
        self.assertEqual([row['id'] for row in rows], [correct['id']])
    async def test_delete_index_failure_is_hidden_and_can_resume_by_saved_operation(self):
        index = Index()
        memory = Memory(index)
        row = await memory.change(self.store, 'save', record=memory_record())
        index.fail = True
        with self.assertRaisesRegex(AgentError, 'memory_index_failed'):
            await memory.change(self.store, 'delete', memory_id=row['id'], expected_revision=1, delete=True)
        self.assertEqual(await memory.search(self.store, '方法'), [])
        pending = await memory.get(self.store, row['id'])
        self.assertEqual(pending['pending_operation_id'], 'delete')
        index.fail = False
        result = await memory.resume(self.store, 'delete')
        self.assertEqual(result['status'], 'deleted')
        self.assertEqual(index.rows, {})

    @unittest.skipIf(find_spec('chromadb') is None or find_spec('langgraph') is None,
                     '原生记忆索引验收使用既有Agent环境')
    async def test_native_chroma_persists_vectors_and_store_visibility_controls_recall(self):
        from agent.retrieval import Retrieval
        class Embedding:
            def fragments(self, value):
                return [{'start': 0, 'end': len(value), 'text': value}]
            def documents(self, values):
                return [[float(1 + value.count('输入')), float(1 + value.count('版本')), 1.] for value in values]
            def query(self, value):
                return self.documents([value])[0]
        retrieval = Retrieval(self.root / 'chroma', None, Embedding())
        memory = Memory(retrieval)
        try:
            row = await memory.change(self.store, 'save', record=memory_record())
            self.assertEqual((await memory.search(self.store, '输入和版本'))[0]['id'], row['id'])
        finally:
            retrieval.close()
        reopened = Retrieval(self.root / 'chroma', None, Embedding())
        try:
            restored = Memory(reopened)
            self.assertEqual((await restored.search(self.store, '输入'))[0]['revision'], 1)
            await restored.change(self.store, 'delete', memory_id=row['id'], expected_revision=1, delete=True)
            self.assertEqual(await restored.search(self.store, '输入'), [])
        finally:
            reopened.close()

    async def test_cross_course_semantic_recall_version_and_delete_take_effect(self):
        memory = Memory(Index())
        row = await memory.change(self.store, 'save', record=memory_record(version='v1',
            scope={'kind': 'versions', 'versions': {'synthetic': 'v1'}}))
        self.assertEqual((await memory.search(self.store, '下一门课的方法', version={'synthetic': 'v1'}))[0]['id'], row['id'])
        self.assertEqual(await memory.search(self.store, '方法', version={'synthetic': 'v2'}), [])
        self.assertEqual(await memory.search(self.store, '方法'), [])
        changed = await memory.change(self.store, 'edit', memory_id=row['id'], expected_revision=1, body='先明确边界。')
        self.assertEqual(changed['revision'], 2)
        self.assertFalse(await memory.valid(self.store, row['id'], 1))
        self.assertEqual((await memory.search(self.store, '方法', version={'synthetic': 'v1'}))[0]['body'], '先明确边界。')
        await memory.change(self.store, 'delete', memory_id=row['id'], expected_revision=2, delete=True)
        self.assertEqual(await memory.search(self.store, '方法'), [])
        self.assertFalse(await memory.valid(self.store, row['id'], 2))

    async def test_partial_index_is_hidden_and_same_operation_can_resume(self):
        index = Index()
        memory = Memory(index)
        index.fail = True
        with self.assertRaisesRegex(AgentError, 'memory_index_failed'):
            await memory.change(self.store, 'save', record=memory_record())
        index.fail = False
        self.assertEqual(await memory.search(self.store, '方法'), [])
        row = await memory.change(self.store, 'save', record=memory_record())
        self.assertEqual(row['status'], 'ready')
        self.assertEqual(await memory.change(self.store, 'save', record=memory_record()), row)
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await memory.change(self.store, 'save', record=memory_record(body='改变'))

    async def test_inference_is_not_mastery_or_retrievable_fact(self):
        memory = Memory(Index())
        row = await memory.change(self.store, 'save', record=memory_record(kind='inference'))
        self.assertEqual(row['status'], 'pending_confirmation')
        self.assertEqual(await memory.search(self.store, '方法'), [])

    async def test_stale_revision_and_missing_evidence_are_rejected(self):
        memory = Memory(Index())
        row = await memory.change(self.store, 'save', record=memory_record())
        with self.assertRaisesRegex(AgentError, 'stale_revision'):
            await memory.change(self.store, 'edit', memory_id=row['id'], expected_revision=0, body='改变')
        with self.assertRaisesRegex(AgentError, 'memory_evidence_required'):
            await memory.change(self.store, 'bad', record=memory_record(evidence=[]))
