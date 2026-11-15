"""仅合成MD与内存分词器，不读取实际课程或启动模型。"""

import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest


ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.contracts import AgentError, public_activity, validate_activity, validate_answer
from agent.sources import Catalogue, token_fragments


class CharacterTokenizer:
    def no_truncation(self):
        return None

    def no_padding(self):
        return None

    def encode(self, text, add_special_tokens=True):
        return types.SimpleNamespace(ids=list(range(len(text) + (2 if add_special_tokens else 0))),
                                     offsets=[(i, i + 1) for i in range(len(text))])


class SourceTests(unittest.TestCase):
    def test_complete_unicode_and_whitespace_coverage(self):
        body = ('中文概念\n```python\nx = 1\n```\n\n' * 70) + '  结尾 \n'
        parts = token_fragments(body, CharacterTokenizer(), 64)
        self.assertEqual(''.join(item['text'] for item in parts), body)
        self.assertTrue(all(len('passage: ' + item['text']) + 2 <= 64 for item in parts))
        self.assertEqual(parts[-1]['end'], len(body))

    def test_snapshot_revision_rejects_changed_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / '合成.md'
            path.write_text('原版本', encoding='utf-8')
            catalogue = Catalogue(root, root)
            snapshot = catalogue.snapshot([catalogue.catalogue()[0]['id']])
            self.assertEqual(catalogue.analysis_sections(snapshot)[0]['text'], '原版本')
            path.write_text('已改变', encoding='utf-8')
            with self.assertRaisesRegex(AgentError, 'source_changed'):
                catalogue.ensure(snapshot)

    def test_unknown_source_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            catalogue = Catalogue(Path(directory), Path(directory))
            with self.assertRaisesRegex(AgentError, 'source_denied'):
                catalogue.snapshot(['../任意路径'])

    def test_choice_answer_is_private_until_feedback(self):
        activity = {'kind': 'choice', 'title': '动态辨识', 'body': '请选择',
                    'recognition': True,
                    'options': [{'id': str(i), 'label': f'选项{i}'} for i in range(4)],
                    'correct_option_id': '2'}
        validate_activity(activity)
        self.assertNotIn('correct_option_id', public_activity(activity))
        validate_answer(activity, {'selected': '2'})
        with self.assertRaises(AgentError):
            validate_answer(activity, {'selected': '未知'})

    def test_large_explanation_not_rejected_for_length(self):
        validate_activity({'kind': 'lesson', 'title': '完整概念', 'body': '知识' * 100000})


if __name__ == '__main__':
    unittest.main()
