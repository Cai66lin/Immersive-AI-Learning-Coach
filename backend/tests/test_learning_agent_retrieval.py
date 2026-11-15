"""实际CPU Embedding／Chroma的合成验收，禁止网络，不使用真实课程。"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.contracts import AgentError
from agent.retrieval import E5Embedding, Retrieval
from agent.sources import Catalogue


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.embedding = E5Embedding(Path(r'D:\software\BiliNoteLearningAgent\models\multilingual-e5-small'))

    def test_real_embedding_dimension_and_complete_fragment_coverage(self):
        with patch('socket.socket.connect', side_effect=AssertionError('Embedding测试禁止联网')):
            body = ('检索增强生成将知识证据提供给模型。\n代码示例 retrieval(query)\n' * 80) + '最后一句不可丢失。'
            fragments = self.embedding.fragments(body)
            self.assertEqual(''.join(item['text'] for item in fragments), body)
            self.assertGreater(len(fragments), 1)
            vectors = self.embedding.documents([fragments[0]['text']])
            self.assertEqual(len(vectors[0]), 384)
            self.assertAlmostEqual(sum(value * value for value in vectors[0]), 1, places=4)

    def test_hybrid_index_version_and_scope(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            courses = root / 'courses'
            courses.mkdir()
            (courses / '检索.md').write_text('RAG检索增强生成。语义召回结合关键词，引用来源证据。', encoding='utf-8')
            (courses / '烹饪.md').write_text('番茄炒鸡蛋，先洗净番茄，再准备鸡蛋。', encoding='utf-8')
            catalogue = Catalogue(courses, root)
            snapshot = catalogue.snapshot([item['id'] for item in catalogue.catalogue()])
            retrieval = Retrieval(root / 'index', catalogue, self.embedding)
            with retrieval, patch('socket.socket.connect', side_effect=AssertionError('检索测试禁止联网')):
                result = retrieval.prepare(snapshot)
                self.assertEqual(result['chunks'], 2)
                all_ids = [item['id'] for item in snapshot]
                hits = retrieval.search(snapshot, 'RAG关键词召回', all_ids)
                self.assertEqual(hits[0]['title'], '检索')
                selected = next(item['id'] for item in snapshot if item['title'] == '烹饪')
                scoped = retrieval.search(snapshot, 'RAG关键词召回', [selected])
                self.assertTrue(all(item['source_id'] == selected for item in scoped))
                with self.assertRaises(AgentError):
                    retrieval.search(snapshot, '查询', ['未授权来源'])
                (courses / '检索.md').write_text('不同修订', encoding='utf-8')
                with self.assertRaisesRegex(AgentError, 'source_changed'):
                    retrieval.search(snapshot, '查询', all_ids)


if __name__ == '__main__':
    unittest.main()
