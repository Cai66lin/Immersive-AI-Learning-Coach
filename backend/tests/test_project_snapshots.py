"""只在临时项目内验证白名单、完整导入、重复与失败，不读取生产数据。"""

from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bilinote_runtime.snapshots import SnapshotInbox, SnapshotError, publish_sources, validate_snapshot


def sample():
    return {'format': 'bilinote-project-data-v1', 'exported_at': '2026-10-22T00:00:00Z',
        'state': {'tasks': [{'id': 'synthetic-note', 'status': 'SUCCESS',
            'markdown': [{'ver_id': 'version-a', 'content': '# 版本甲\n合成知识'}, {'ver_id': 'version-b', 'content': '# 版本乙\n保留完整文本'}],
            'formData': {'provider_id': 'synthetic-old-provider', 'model_name': '合成原模型'},
            'transcript': {'full_text': '完整合成转录', 'segments': []}, 'audioMeta': {'title': '合成笔记'},
            'generation': 3, 'resultRevision': 2}], 'groups': [{'id': 'synthetic-group', 'kind': 'manual', 'name': '合成组'}],
            'assignments': {'synthetic-note': 'synthetic-group'}, 'groupOrder': {'synthetic-group': ['synthetic-note']},
            'currentTaskId': 'synthetic-note'},
        'reading': [{'key': '["synthetic-note","markdown","version-b"]',
                     'value': {'schema': 1, 'progress': .6, 'atEnd': False}}], 'images': []}


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.inbox = SnapshotInbox(self.root)

    def test_complete_content_and_layout_preserved_no_queue_or_provider_database(self):
        value = sample()
        staged = self.inbox.stage(value)
        result = self.inbox.activate(staged['id'])
        self.assertEqual(result['state']['tasks'][0]['markdown'], value['state']['tasks'][0]['markdown'])
        self.assertEqual(result['state']['tasks'][0]['formData'], value['state']['tasks'][0]['formData'])
        self.assertEqual(result['state']['groups'], value['state']['groups'])
        self.assertEqual(result['state']['groupOrder'], value['state']['groupOrder'])
        self.assertEqual(result['reading'], value['reading'])
        self.assertTrue(result['state']['tasks'][0]['projectImported'])
        self.assertFalse(list(self.root.rglob('*.db')))
        self.assertFalse(list(self.root.rglob('*.sqlite3')))

    def test_stage_and_activate_are_idempotent(self):
        value = sample()
        first = self.inbox.stage(value)
        self.assertEqual(first, self.inbox.stage(value))
        self.assertEqual(self.inbox.activate(first['id']), self.inbox.activate(first['id']))

    def test_unknown_credential_cookie_queue_chat_fields_rejected(self):
        for target in ('api_key', 'cookie', 'queue', 'chatHistory'):
            value = sample()
            value['state']['tasks'][0][target] = 'synthetic-only'
            with self.assertRaises(SnapshotError):
                validate_snapshot(value)
        value = sample()
        value['state']['tasks'][0]['audioMeta']['raw_info'] = {'cookie': 'synthetic-only'}
        with self.assertRaises(SnapshotError):
            validate_snapshot(value)

    def test_layout_and_reading_reject_extra_fields_without_changing_valid_anchors(self):
        value = sample()
        value['reading'][0]['value']['anchor'] = {'key': 'synthetic-hash', 'occurrence': 0, 'within': .4, 'time': 3}
        self.assertEqual(validate_snapshot(value), value)
        for target in (value['state']['groups'][0], value['reading'][0]['value'], value['reading'][0]['value']['anchor']):
            target['api_key'] = 'synthetic-not-real'
            with self.assertRaises(SnapshotError):
                validate_snapshot(value)
            del target['api_key']
        value['state']['groupOrder']['synthetic-group'] = ['unknown-task']
        with self.assertRaises(SnapshotError):
            validate_snapshot(value)

    def test_unfinished_tasks_and_duplicate_ids_are_not_restored(self):
        value = sample()
        value['state']['tasks'][0]['status'] = 'RUNNING'
        with self.assertRaises(SnapshotError):
            self.inbox.stage(value)
        value = sample()
        value['state']['tasks'].append(deepcopy(value['state']['tasks'][0]))
        with self.assertRaises(SnapshotError):
            self.inbox.stage(value)

    def test_existing_different_project_result_is_not_overwritten(self):
        staged = self.inbox.stage(sample())
        target = self.root / 'backend/note_results/synthetic-note.json'
        target.parent.mkdir(parents=True)
        target.write_text('合成原数据', encoding='utf-8')
        with self.assertRaises(SnapshotError):
            self.inbox.activate(staged['id'])
        self.assertEqual(target.read_text(encoding='utf-8'), '合成原数据')

    def test_snapshot_tampering_and_path_traversal_stop(self):
        staged = self.inbox.stage(sample())
        target = self.root / 'imports' / (staged['id'] + '.json')
        target.write_text('{}', encoding='utf-8')
        with self.assertRaises(SnapshotError):
            self.inbox.activate(staged['id'])
        value = sample()
        value['state']['tasks'][0]['id'] = '../outside'
        with self.assertRaises(SnapshotError):
            self.inbox.stage(value)

    def test_output_publish_failure_leaves_no_partial_final(self):
        staged = self.inbox.stage(sample())
        with patch('bilinote_runtime.snapshots.os.replace', side_effect=OSError('合成失败')):
            with self.assertRaises(OSError):
                self.inbox.activate(staged['id'])
        self.assertFalse((self.root / 'backend/note_results/synthetic-note.json').exists())
        self.assertFalse(list(self.root.rglob('*.tmp')))

    def test_sources_keep_all_text_and_revision_changes_only_current_pointer(self):
        root = self.root / 'sources'
        first = publish_sources(root, [{'task_id': 'synthetic-note', 'title': '合成源', 'content': '甲\n乙' * 10000, 'version': 'a'}])[0]
        second = publish_sources(root, [{'task_id': 'synthetic-note', 'title': '合成源', 'content': '丙', 'version': 'b'}])[0]
        self.assertEqual(first['id'], second['id'])
        self.assertNotEqual(first['revision'], second['revision'])
        self.assertEqual(first['revision'], hashlib.sha256(('甲\n乙' * 10000).encode()).hexdigest())
        self.assertEqual(len(list(root.rglob('*.md'))), 2)


if __name__ == '__main__':
    unittest.main()
