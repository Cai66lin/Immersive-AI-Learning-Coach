"""合成历史来源可跨组；新课不接受旧MD，已有旧快照仍可读取。"""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app/services/learning'))
from bilinote_runtime.snapshots import publish_sources
from agent.project_sources import ProjectCatalogue
from agent.contracts import AgentError


class HistorySourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'legacy').mkdir()
        (self.root / 'legacy/旧课.md').write_text('合成旧来源', encoding='utf-8')
        self.catalogue = ProjectCatalogue(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_new_catalogue_only_lists_explicit_history_snapshots(self):
        self.assertEqual(self.catalogue.catalogue(), [])
        notes = [{'task_id': f'group-{i}-note', 'title': f'合成分组{i}', 'content': f'完整正文{i}', 'version': '1'} for i in range(3)]
        sources = publish_sources(self.root, notes)
        self.assertEqual(self.catalogue.snapshot([item['id'] for item in sources]), sources)
        self.assertEqual(len(self.catalogue.catalogue()), 3)

    def test_old_source_stays_readable_but_cannot_create_new_course(self):
        old = self.catalogue._describe(next(iter(self.catalogue.paths)))
        self.assertEqual(self.catalogue.read(old), '合成旧来源')
        with self.assertRaisesRegex(AgentError, 'history_source_required'):
            self.catalogue.snapshot([old['id']])

    def test_missing_selected_source_is_not_silently_filtered(self):
        source = publish_sources(self.root, [{'task_id': 'note', 'title': '合成', 'content': '正文', 'version': '1'}])[0]
        with self.assertRaises(AgentError):
            self.catalogue.snapshot([source['id'], 'f' * 24])
