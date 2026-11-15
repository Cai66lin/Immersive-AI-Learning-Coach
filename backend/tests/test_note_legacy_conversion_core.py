"""旧协议合成包与新标准ZIP闭环；不加载应用、配置或安装版。"""

import base64
import io
from copy import deepcopy
from contextlib import closing

from PIL import Image

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.legacy_note_conversion import convert
from bilinote_runtime.note_repository.contracts import canonical, digest
from bilinote_runtime.note_repository.archive import file_digest
from bilinote_runtime.note_repository.importer import Imports
from bilinote_runtime.note_repository.provenance import source_note_id
from bilinote_runtime.note_repository.repository import NoteRepository


def old_package(root, *, status='PAUSED', missing=False, title='合成来源', version='one', body=None, exported='2026-10-23T00:00:00Z'):
    folder = root / 'old' / 'imports' / 'history-transfer' / 'synthetic'
    (folder / 'blobs').mkdir(parents=True, exist_ok=True)
    image = io.BytesIO()
    Image.new('RGB', (2, 2), 'white').save(image, format='PNG')
    data = image.getvalue()
    import hashlib
    sha = hashlib.sha256(data).hexdigest()
    source_root = root / 'never-open-source'
    task = {'id': 'task-a', 'status': status, 'generation': 0, 'formData': {},
            'markdown': [{'ver_id': version, 'content': body if body is not None else '# 合成正文\n![](/static/screenshots/a.png)'}],
            'audioMeta': {'title': title}, 'transcript': {'full_text': '合成转写'}}
    snapshot = {'format': 'bilinote-project-history-v3' if missing else 'bilinote-project-history-v2',
                'exported_at': exported,
                'state': {'tasks': [task], 'currentTaskId': 'task-a', 'groups': [{'id': 'g', 'kind': 'manual', 'name': '合成组'}],
                          'assignments': {'task-a': 'g'}, 'groupOrder': {'g': ['task-a']}},
                'reading': [{'key': '["task-a","markdown","' + version + '"]',
                             'value': {'schema': 1, 'progress': .4, 'atEnd': False}}],
                'images': [] if missing else [{'path': '/static/screenshots/a.png', 'sha256': sha,
                                               'base64': base64.b64encode(data).decode('ascii')}]}
    if missing:
        snapshot['pending_images'] = [{'path': '/static/screenshots/a.png', 'reason': 'http_404'}]
    packed = deepcopy(snapshot)
    for item in packed['images']:
        item.pop('base64')
    files = [] if missing else [{'path': 'static/screenshots/a.png', 'sha256': sha, 'bytes': len(data),
                                'source_path': str(source_root / 'static/screenshots/a.png'), 'owners': ['task-a']}]
    if not missing:
        (folder / 'blobs' / sha).write_bytes(data)
    manifest = {'format': 'bilinote-history-transfer-v2' if missing else 'bilinote-history-transfer-v1',
                'snapshot': packed, 'source_root': str(source_root), 'source_export_hash': digest(snapshot), 'files': files,
                'records': [{'task_id': 'task-a', 'generation': 0, 'source_status': status, 'run': None,
                             'jobs': [], 'reason': 'source_state_missing', 'checkpoint': None, 'source_state': None}]}
    if missing:
        manifest['image_gaps'] = [{'path': '/static/screenshots/a.png', 'reason': 'source_not_found', 'owners': ['task-a']}]
    (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
    return folder, manifest


class LegacyConversionTests(RepositoryCase):
    def convert(self, folder, name='conversion', fault=None):
        return convert(folder, source_id='synthetic-source', work_dir=self.root / (name + '-work'),
                       output=self.root / (name + '.zip'), fault=fault)

    def import_zip(self, path, target=None):
        target = target or NoteRepository(self.root / 'target')
        imports = Imports(target)
        operation = imports.create()
        with path.open('rb') as stream:
            imports.upload(operation['id'], stream)
        checked = imports.preflight(operation['id'])
        result = imports.publish(operation['id'], confirmation_token=checked['progress']['confirmation_token'])
        return target, checked, result

    def test_roundtrip_preserves_status_text_versions_organization_reading_and_no_fake_runs(self):
        folder, unused = old_package(self.root)
        result = self.convert(folder)
        self.assertEqual(1, result['notes'])
        target, checked, unused = self.import_zip(self.root / 'conversion.zip')
        note = target.get(source_note_id('synthetic-source', 'task-a'))
        self.assertEqual('PAUSED', note['provenance']['payload']['source_status'])
        self.assertEqual('# 合成正文\n![](/static/screenshots/a.png)', note['revisions'][0]['payload']['markdown'])
        self.assertIsNone(note['run'])
        self.assertIsNone(note['revisions'][0]['parent'])
        self.assertEqual('ready', note['revisions'][0]['resource_maps'][0]['state'])
        self.assertEqual('g', note['membership']['group_id'])
        with closing(target.database.connect()) as connection:
            self.assertEqual(1, connection.execute('SELECT COUNT(*) FROM note_reading').fetchone()[0])
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_calls').fetchone()[0])
        self.assertEqual(1, checked['progress']['source_summary']['resume_unverified'])

    def test_all_source_statuses_and_no_body_remain_history_not_success(self):
        for index, status in enumerate(('PENDING', 'SUCCESS', 'FAILED', 'CANCELLED', 'INTERRUPTED')):
            folder, manifest = old_package(self.root / str(index), status=status)
            manifest['snapshot']['state']['tasks'][0]['markdown'] = []
            manifest['snapshot']['images'] = []
            manifest['snapshot']['reading'] = []
            manifest['source_export_hash'] = digest(manifest['snapshot'])
            manifest['files'] = []
            (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
            self.convert(folder, name='status-' + str(index))
            target, unused, result = self.import_zip(self.root / ('status-' + str(index) + '.zip'),
                                                   NoteRepository(self.root / ('target-' + str(index))))
            note = target.get(source_note_id('synthetic-source', 'task-a'))
            self.assertEqual(status, note['provenance']['payload']['source_status'])
            self.assertIsNone(note['head'])
            self.assertIsNone(note['run'])

    def test_declared_source_missing_is_not_a_fake_image(self):
        folder, unused = old_package(self.root, missing=True)
        self.convert(folder)
        target, unused, result = self.import_zip(self.root / 'conversion.zip')
        note = target.get(source_note_id('synthetic-source', 'task-a'))
        mapping = note['revisions'][0]['resource_maps'][0]
        self.assertEqual('source_missing', mapping['state'])
        self.assertIsNone(mapping['resource_id'])

    def test_duplicate_conversion_and_output_tamper_do_not_overwrite(self):
        folder, unused = old_package(self.root)
        first = self.convert(folder)
        self.assertEqual(first, self.convert(folder))
        (self.root / 'conversion.zip').write_bytes(b'changed')
        with self.assertRaises(RepositoryError):
            self.convert(folder)
        self.assertEqual(b'changed', (self.root / 'conversion.zip').read_bytes())

    def test_after_install_interruption_recovers_only_matching_receipt(self):
        folder, unused = old_package(self.root)
        def fault(point):
            if point == 'conversion_after_install':
                raise RuntimeError('合成中断')
        with self.assertRaises(RuntimeError):
            self.convert(folder, fault=fault)
        before = file_digest(self.root / 'conversion.zip')
        self.convert(folder)
        self.assertEqual(before, file_digest(self.root / 'conversion.zip'))

    def test_before_commit_interruption_has_no_partial_notes_and_can_recover(self):
        folder, unused = old_package(self.root)
        def fault(point):
            if point == 'conversion_before_commit':
                raise RuntimeError('合成中断')
        with self.assertRaises(RuntimeError):
            self.convert(folder, fault=fault)
        normalized = NoteRepository(self.root / 'conversion-work' / 'normalized')
        self.assertEqual([], normalized.list()['notes'])
        self.convert(folder)

    def test_new_snapshot_reuses_identity_and_never_overwrites_local_head(self):
        folder, unused = old_package(self.root)
        self.convert(folder)
        target, unused, result = self.import_zip(self.root / 'conversion.zip')
        note_id = source_note_id('synthetic-source', 'task-a')
        old_head = target.get(note_id)['head']
        folder, unused = old_package(self.root / 'next', version='two', body='最终新正文', exported='2026-10-24T00:00:00Z')
        self.convert(folder, name='final')
        target, checked, result = self.import_zip(self.root / 'final.zip', target)
        self.assertEqual(old_head, target.get(note_id)['head'])
        self.assertEqual(2, len(target.get(note_id)['revisions']))

    def test_corrupt_present_image_is_not_relaxed_to_source_missing(self):
        folder, manifest = old_package(self.root)
        item = manifest['files'][0]
        (folder / 'blobs' / item['sha256']).write_bytes(b'broken')
        with self.assertRaises(RepositoryError):
            self.convert(folder)
        self.assertFalse((self.root / 'conversion.zip').exists())

    def test_product_modules_do_not_import_legacy_parser(self):
        from pathlib import Path
        source = Path(__file__).resolve().parents[1]
        for folder in (source / 'bilinote_runtime' / 'note_repository', source / 'app' / 'routers'):
            for path in folder.glob('*.py'):
                self.assertNotIn('legacy_note_conversion', path.read_text(encoding='utf-8'))

    def test_valid_hash_but_invalid_image_bytes_is_damage_not_declared_gap(self):
        import hashlib
        folder, manifest = old_package(self.root)
        broken = b'not-an-image'
        sha = hashlib.sha256(broken).hexdigest()
        (folder / 'blobs' / sha).write_bytes(broken)
        manifest['files'][0].update(sha256=sha, bytes=len(broken))
        manifest['snapshot']['images'][0]['sha256'] = sha
        expanded = deepcopy(manifest['snapshot'])
        expanded['images'][0]['base64'] = base64.b64encode(broken).decode('ascii')
        manifest['source_export_hash'] = digest(expanded)
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        with self.assertRaisesRegex(RepositoryError, 'legacy_image_damaged'):
            self.convert(folder)

    def test_same_version_id_different_body_cannot_become_another_identity(self):
        folder, manifest = old_package(self.root)
        manifest['snapshot']['state']['tasks'][0]['markdown'].append({'ver_id': 'one', 'content': '同身份异正文'})
        expanded = deepcopy(manifest['snapshot'])
        item = manifest['files'][0]
        expanded['images'][0]['base64'] = base64.b64encode((folder / 'blobs' / item['sha256']).read_bytes()).decode('ascii')
        manifest['source_export_hash'] = digest(expanded)
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        with self.assertRaisesRegex(RepositoryError, 'legacy_version_identity_conflict'):
            self.convert(folder)

    def test_work_lock_or_unknown_existing_work_never_reuses_another_repository(self):
        from bilinote_runtime.note_repository.runtime import InstanceLock
        folder, unused = old_package(self.root)
        (self.root / 'conversion-work').mkdir()
        with self.assertRaisesRegex(RepositoryError, 'conversion_work_conflict'):
            self.convert(folder)
        self.assertFalse((self.root / 'conversion-work' / 'normalized').exists())
        work = self.root / 'locked-work'
        intent = {'format': 'bilinote-legacy-conversion-v1', 'source_id': 'synthetic-source',
                  'snapshot_id': digest(unused), 'input': str(folder.absolute()), 'output': str((self.root / 'locked.zip').absolute()),
                  'http_derivation_policy': 'drop-http-headers-v1'}
        from bilinote_runtime.legacy_note_conversion.converter import atomic_record
        work.mkdir(); atomic_record(work / 'intent.json', intent)
        lock = InstanceLock(work)
        try:
            with self.assertRaisesRegex(RepositoryError, 'repository_in_use'):
                self.convert(folder, name='locked')
        finally:
            lock.close()

    def test_checkpoint_and_saved_chunk_evidence_are_preserved_but_not_executable_calls(self):
        import hashlib
        folder, manifest = old_package(self.root)
        task = manifest['snapshot']['state']['tasks'][0]
        payload = {'provider_id': 'source', 'model_name': 'synthetic', 'video_url': 'https://example.test', 'platform': 'bilibili', 'quality': 'medium'}
        checkpoint = {'version': 1, 'task_id': task['id'], 'generation': 0, 'signature': digest(payload),
                      'stages': {'transcript': {'full_text': '已存阶段'}}, 'artifacts': []}
        relative = 'note_results/.task_checkpoints/' + hashlib.sha256(task['id'].encode()).hexdigest() + '_g0.json'
        raw = canonical(checkpoint).encode('utf-8')
        sha = hashlib.sha256(raw).hexdigest()
        (folder / 'blobs' / sha).write_bytes(raw)
        manifest['files'].append({'path': relative, 'sha256': sha, 'bytes': len(raw),
                                 'source_path': str(self.root / 'never-open-source' / relative), 'owners': [task['id']]})
        chunk_raw = canonical({'version': 1, 'source_signature': 'synthetic-signature', 'phase': 'map',
                               'partials': ['已保存的合成片段'], 'updated_at': '2026-10-23T00:00:00Z'}).encode('utf-8')
        chunk_sha = hashlib.sha256(chunk_raw).hexdigest()
        chunk_path = 'note_results/task-a.gpt.checkpoint.json'
        (folder / 'blobs' / chunk_sha).write_bytes(chunk_raw)
        manifest['files'].append({'path': chunk_path, 'sha256': chunk_sha, 'bytes': len(chunk_raw),
                                 'source_path': str(self.root / 'never-open-source' / chunk_path), 'owners': [task['id']]})
        manifest['records'][0].update(checkpoint=relative, reason='model_mapping_required', jobs=[{
            'task_id': task['id'], 'generation': 0, 'kind': 'generate', 'payload': payload, 'state': 'queued',
            'automatic_attempts': 0, 'manual': 0, 'phase': None, 'checkpoint_saved': 1, 'updated_at': 0}])
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        self.convert(folder)
        target, unused, result = self.import_zip(self.root / 'conversion.zip')
        note = target.get(source_note_id('synthetic-source', task['id']))
        self.assertIsNone(note['run'])
        detail = note['provenance']['details']['version_evidence']
        self.assertEqual('model_mapping_required', detail['source_record']['reason'])
        self.assertTrue(any(row['resource_id'] == sha for row in detail['files']))
        self.assertTrue(any(row['resource_id'] == chunk_sha for row in detail['files']))
        with target.database.transaction() as connection:
            unused, saved_chunk = target.resources.require(connection, chunk_sha)
            self.assertEqual(chunk_raw, saved_chunk.read_bytes())
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_calls').fetchone()[0])
            self.assertEqual(0, connection.execute('SELECT COUNT(*) FROM note_stages').fetchone()[0])

    def test_controlled_process_exit_after_commit_reopens_same_conversion_without_replay(self):
        import subprocess
        import sys
        folder, unused = old_package(self.root)
        work, output = self.root / 'process-work', self.root / 'process.zip'
        code = """
import os, sys
from unittest.mock import patch
from bilinote_runtime.legacy_note_conversion import convert
def fault(point):
    if point == 'conversion_after_commit':
        os._exit(73)
with patch('socket.socket.connect', side_effect=AssertionError('合成子进程禁止联网')):
    convert(sys.argv[1], source_id='synthetic-source', work_dir=sys.argv[2], output=sys.argv[3], fault=fault)
"""
        result = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(folder), str(work), str(output)],
                                capture_output=True, timeout=25)
        self.assertEqual(73, result.returncode)
        self.assertFalse(output.exists())
        receipt = convert(folder, source_id='synthetic-source', work_dir=work, output=output)
        self.assertEqual(1, receipt['notes'])
        target, unused, result = self.import_zip(output)
        self.assertIsNone(target.get(source_note_id('synthetic-source', 'task-a'))['run'])


class LegacyOrganizationTests(RepositoryCase):
    """分组投影用原前端纯函数独立对照；所有输入和数据库均为合成。"""

    @staticmethod
    def task(task_id, bv='BVSynthetic', page=None, title=None):
        return {'id': task_id, 'formData': {'video_url': 'https://example.test/' + bv +
                (('?p=' + str(page)) if page is not None else '')},
                'audioMeta': {'title': title if title is not None else '合成课程 P' + str(page)}}

    def projection(self, tasks, *, groups=None, assignments=None, order=None):
        import json
        import subprocess
        from pathlib import Path
        from bilinote_runtime.legacy_note_conversion.converter import organization_projection
        state = {'tasks': tasks, 'groups': groups or [], 'assignments': assignments or {}, 'groupOrder': order or {}}
        previous = deepcopy(state)
        projected = organization_projection(state)
        self.assertEqual(previous, state)
        repository_root = Path(__file__).resolve().parents[2]
        script = r"""
const fs = require('node:fs'), path = require('node:path'), net = require('node:net')
net.Socket.prototype.connect = function () { throw new Error('合成分组对照禁止联网') }
global.fetch = async () => { throw new Error('合成分组对照禁止请求') }
const { state, projected } = JSON.parse(fs.readFileSync(0, 'utf8'))
const load = require(path.join(process.cwd(), 'BillNote_frontend/tests/helpers/loadTypescript.cjs'))()
const { buildGroups } = load('pages/HomePage/utils/taskGroups.ts')
const { projectGroups } = load('store/noteRepository/projection.ts')
const view = input => buildGroups(input).map(group => ({ id: group.id, kind: group.kind, name: group.name,
  members: group.members.map(member => member.task.id) }))
const target = projectGroups(projected.groups, projected.memberships.map(({ task_id, ...row }) => ({ ...row, note_id: task_id })))
process.stdout.write(JSON.stringify({ source: view(state), target: view({ ...state, ...target }) }))
"""
        result = subprocess.run([r'D:\software\nvm4w\nodejs\node.exe', '-e', script], cwd=repository_root,
            input=json.dumps({'state': state, 'projected': projected}, ensure_ascii=False),
            text=True, encoding='utf-8', capture_output=True, timeout=25)
        self.assertEqual(0, result.returncode, result.stderr)
        views = json.loads(result.stdout)
        self.assertEqual(views['source'], views['target'])
        return projected

    def test_unstored_auto_groups_preserve_default_page_order_and_ungrouped(self):
        projected = self.projection([self.task('two', page=2), self.task('one', page=1),
                                     self.task('single', bv='BVSingle', title='独立笔记')])
        self.assertEqual(['auto:BVSynthetic'], [group['id'] for group in projected['groups']])
        members = projected['memberships']
        self.assertEqual(['one', 'two'], [row['task_id'] for row in members if row['group_id'] == 'auto:BVSynthetic'])
        self.assertEqual([None], [row['group_id'] for row in members if row['task_id'] == 'single'])

    def test_explicit_order_deduplicates_ignores_unknown_and_preserves_unlisted_tail(self):
        projected = self.projection([self.task('three', page=3), self.task('one', page=1), self.task('two', page=2)],
            order={'auto:BVSynthetic': ['two', 'absent', 'two']})
        self.assertEqual(['two', 'one', 'three'], [row['task_id'] for row in projected['memberships']])

    def test_existing_names_manual_override_and_explicit_ungrouped_are_preserved(self):
        projected = self.projection([self.task('one', page=1), self.task('two', page=2), self.task('three', page=3)],
            groups=[{'id': 'manual', 'kind': 'manual', 'name': '手动原名'},
                    {'id': 'auto:BVSynthetic', 'kind': 'auto', 'bv': 'BVSynthetic', 'name': '自动原改名'}],
            assignments={'two': 'manual', 'three': '__ungrouped__'})
        self.assertEqual({'manual', 'auto:BVSynthetic'}, {row['id'] for row in projected['groups']})
        self.assertTrue(all(row['automatic'] == 0 for row in projected['memberships']))

    def test_cross_bv_moves_keep_native_order_then_explicit_saved_order(self):
        projected = self.projection([self.task('foreign', bv='BVForeign', page=1, title='外部合成'),
                self.task('two', page=2), self.task('one', page=1)],
            assignments={'foreign': 'auto:BVSynthetic'}, order={'auto:BVSynthetic': ['foreign', 'two']})
        self.assertEqual(['foreign', 'two', 'one'], [row['task_id'] for row in projected['memberships']])

    def test_empty_group_metadata_and_removed_native_auto_fallback_are_retained(self):
        projected = self.projection([self.task('foreign', bv='BVForeign', page=1)],
            groups=[{'id': 'empty-manual', 'kind': 'manual', 'name': '空手动'},
                    {'id': 'auto:BVDestination', 'kind': 'auto', 'bv': 'BVDestination', 'fallbackName': '原合集回退名'},
                    {'id': 'auto:BVEmpty', 'kind': 'auto', 'bv': 'BVEmpty', 'fallbackName': '空自动'}],
            assignments={'foreign': 'auto:BVDestination'})
        self.assertEqual(3, len(projected['groups']))
        self.assertEqual('auto:BVDestination', projected['memberships'][0]['group_id'])

    def test_single_without_page_remains_ungrouped_but_explicit_auto_is_retained(self):
        projected = self.projection([self.task('native', title='单篇'), self.task('moved', bv='BVOther', title='移动单篇')],
            assignments={'moved': 'auto:BVSynthetic'})
        self.assertEqual({'native': None, 'moved': 'auto:BVSynthetic'},
                         {row['task_id']: row['group_id'] for row in projected['memberships']})

    def test_two_snapshots_keep_group_identity_and_original_source_unchanged(self):
        first = self.projection([self.task('one', page=1)])
        second = self.projection([self.task('two', page=2), self.task('one', page=1)])
        self.assertEqual(first['groups'][0]['id'], second['groups'][0]['id'])
        self.assertEqual('auto:BVSynthetic', second['groups'][0]['id'])

    def test_undeclared_manual_destination_is_not_guessed(self):
        from bilinote_runtime.legacy_note_conversion.converter import organization_projection
        with self.assertRaisesRegex(RepositoryError, 'legacy_group_missing'):
            organization_projection({'tasks': [self.task('one', page=1)], 'groups': [],
                                     'assignments': {'one': 'unknown-manual'}, 'groupOrder': {}})

    def test_real_conversion_path_includes_derived_group_without_rewriting_manifest(self):
        from bilinote_runtime.note_repository.package_reader import PackageReader
        folder, manifest = old_package(self.root)
        manifest['snapshot']['state']['tasks'][0]['formData']['video_url'] = 'https://example.test/BVSynthetic?p=1'
        manifest['snapshot']['state']['groups'] = []
        manifest['snapshot']['state']['assignments'] = {}
        manifest['snapshot']['state']['groupOrder'] = {}
        expanded = deepcopy(manifest['snapshot'])
        for image in expanded['images']:
            image['base64'] = base64.b64encode((folder / 'blobs' / image['sha256']).read_bytes()).decode('ascii')
        manifest['source_export_hash'] = digest(expanded)
        (folder / 'manifest.json').write_text(canonical(manifest), encoding='utf-8')
        original = (folder / 'manifest.json').read_bytes()
        output = self.root / 'derived.zip'
        convert(folder, source_id='synthetic-source', work_dir=self.root / 'work', output=output)
        with PackageReader(output) as archive:
            rows = list(archive.records())
            archive.verify_resources()
        groups = [row for family, row in rows if family == 'groups']
        members = [row for family, row in rows if family == 'memberships']
        self.assertEqual(['auto:BVSynthetic'], [row['id'] for row in groups])
        self.assertEqual('auto:BVSynthetic', members[0]['group_id'])
        self.assertEqual(source_note_id('synthetic-source', 'task-a'), members[0]['note_id'])
        self.assertEqual(original, (folder / 'manifest.json').read_bytes())
