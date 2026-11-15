"""完整迁移仅使用合成源与临时项目，不读取真实安装版。"""

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import task_trash_test_support
from app.services.task_queue_repository import QueueRepository
from bilinote_runtime.history_transfer.collector import collect
from bilinote_runtime.history_transfer.package import activate, load, package_root, summary
from bilinote_runtime.history_transfer.references import image_paths
from bilinote_runtime.snapshots import SnapshotError, canonical, validate_snapshot


def fixture(root, *, checkpoint=True):
    source, project = root / 'source', root / 'project'
    source.mkdir()
    queue = QueueRepository(source / 'data/task_queue.sqlite3')
    queue.set_manual_pause(True)
    payload = {'video_url': 'https://example.test/video', 'platform': 'bilibili', 'quality': 'medium',
               'model_name': 'synthetic-model', 'provider_id': 'source-provider',
               '_transcriber_config': {'transcriber_type': 'bcut', 'whisper_model_size': 'tiny'}}
    job = queue.enqueue_generation('note-a', payload)
    screenshot = source / 'static/screenshots/shared.png'
    screenshot.parent.mkdir(parents=True)
    screenshot.write_bytes(b'synthetic-image')
    media = source / 'data/shared.mp4'
    media.write_bytes(b'synthetic-media')
    images = [{'path': '/static/screenshots/shared.png', 'sha256': hashlib.sha256(screenshot.read_bytes()).hexdigest(),
               'base64': base64.b64encode(screenshot.read_bytes()).decode('ascii')}]
    markdown = [{'ver_id': 'a', 'content': '# 旧成果\n![](http://127.0.0.1:8483/static/screenshots/shared.png)'},
                {'ver_id': 'b', 'content': '# 新成果\n![](/static/screenshots/shared.png)'}]
    snapshot = {'format': 'bilinote-project-history-v2', 'exported_at': (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat(),
                'state': {'tasks': [{'id': 'note-a', 'generation': 1, 'status': 'PAUSED', 'markdown': markdown,
                    'formData': {key: payload[key] for key in ('video_url', 'platform', 'quality', 'model_name', 'provider_id')},
                    'transcript': {'full_text': '完整转录', 'segments': []}, 'audioMeta': {'title': '合成笔记'}}],
                    'groups': [{'id': 'g', 'kind': 'manual', 'name': '合成组'}], 'assignments': {'note-a': 'g'},
                    'groupOrder': {'g': ['note-a']}, 'currentTaskId': 'note-a'},
                'reading': [{'key': '["note-a","markdown","a"]', 'value': {'schema': 1, 'progress': .4, 'atEnd': False}}],
                'images': images}
    checkpoint_key = hashlib.sha256(b'note-a').hexdigest() + '_g1'
    checkpoint_path = source / 'note_results/.task_checkpoints' / (checkpoint_key + '.json')
    if checkpoint:
        checkpoint_path.parent.mkdir(parents=True)
        value = {'version': 1, 'task_id': 'note-a', 'generation': 1,
            'signature': hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest(),
            'stages': {'media': {'video_path': str(media), 'audio_meta': {'file_path': str(media)}}},
            'artifacts': [{'path': str(media), 'size': media.stat().st_size,
                           'sha256': hashlib.sha256(media.read_bytes()).hexdigest(), 'until': 'postprocess'}]}
        checkpoint_path.write_text(canonical(value), encoding='utf-8')
        queue.mark_checkpoint_saved(job['id'])
    snapshot_path = root / 'snapshot.json'
    snapshot_path.write_text(canonical(snapshot), encoding='utf-8')
    return source, project, queue, snapshot_path, snapshot, checkpoint_path


def pending_fixture(root, *, missing=True):
    values = fixture(root)
    source, project, queue, path, snapshot, checkpoint = values
    snapshot['format'] = 'bilinote-project-history-v3'
    snapshot['pending_images'] = [{'path': image['path'], 'reason': 'http_404'} for image in snapshot['images']]
    snapshot['images'] = []
    if missing:
        (source / 'static/screenshots/shared.png').unlink()
    path.write_text(canonical(snapshot), encoding='utf-8')
    return values


class HistoryTransferTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_all_statuses_preserve_versions_and_v1_still_rejects_unfinished(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        for status in ('SUCCESS', 'PENDING', 'PAUSED', 'INTERRUPTED', 'FAILED', 'CANCELLED'):
            value = deepcopy(snapshot)
            value['state']['tasks'][0]['status'] = status
            self.assertEqual(validate_snapshot(value), value)
            if status != 'SUCCESS':
                value['format'] = 'bilinote-project-data-v1'
                with self.assertRaises(SnapshotError):
                    validate_snapshot(value)

    def test_missing_images_never_pass_full_export(self):
        *_, snapshot, checkpoint = fixture(self.root)
        snapshot['images'] = []
        with self.assertRaisesRegex(SnapshotError, 'image_reference_missing'):
            validate_snapshot(snapshot)

    def test_v3_pending_is_only_404_and_cannot_forge_or_duplicate_references(self):
        *_, snapshot, checkpoint = pending_fixture(self.root)
        self.assertEqual(validate_snapshot(snapshot), snapshot)
        for change in ('reason', 'path', 'duplicate', 'omitted'):
            value = deepcopy(snapshot)
            if change == 'reason':
                value['pending_images'][0]['reason'] = 'permission_denied'
            elif change == 'path':
                value['pending_images'][0]['path'] = '/static/screenshots/unrelated.png'
            elif change == 'duplicate':
                value['pending_images'] *= 2
            else:
                value['pending_images'] = []
            with self.subTest(change=change), self.assertRaises(SnapshotError):
                validate_snapshot(value)

    def test_pending_404_disk_copy_exists_is_resolved_not_marked_missing(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root, missing=False)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['source_image_gaps'], 0)
        self.assertEqual(summary(project, 'synthetic-import')['available_images'], 1)
        manifest = load(project, 'synthetic-import')
        self.assertEqual(manifest['snapshot']['pending_images'], snapshot['pending_images'])
        self.assertEqual(manifest['source_export_hash'], hashlib.sha256(canonical(snapshot).encode('utf-8')).hexdigest())

    def test_confirmed_source_gaps_preserve_versions_and_persist_without_package(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        info = summary(project, 'synthetic-import')
        self.assertEqual(info['available_images'], 0)
        self.assertEqual(info['image_gaps'], [{'path': '/static/screenshots/shared.png', 'reason': 'source_not_found', 'owners': ['note-a']}])
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        with self.assertRaisesRegex(SnapshotError, 'source_image_gaps_confirmation_required'):
            activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertFalse((project / 'backend/note_results').exists())
        first = activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        self.assertEqual(first['state']['tasks'][0]['markdown'][1], snapshot['state']['tasks'][0]['markdown'][1])
        self.assertEqual(first['state']['tasks'][0]['historyTransfer']['imageGaps'][0]['reason'], 'source_not_found')
        self.assertEqual(first, activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True))
        with self.assertRaisesRegex(SnapshotError, 'source_image_gaps_confirmation_required'):
            activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertEqual(len(target.history_image_gaps('note-a')), 1)
        package_root(project, 'synthetic-import').rename(project / 'offline-package-not-loaded')
        reopened = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        self.assertEqual(reopened.history_image_gaps('note-a')[0]['manifest_hash'], result['manifest_hash'])
        self.assertFalse(reopened.has_runnable())

    def test_missing_checkpoint_images_do_not_gain_resume_eligibility(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        value = json.loads(checkpoint.read_text(encoding='utf-8'))
        value['stages']['summary'] = {'markdown': '![](/static/screenshots/shared.png)'}
        checkpoint.write_text(canonical(value), encoding='utf-8')
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['resume_reasons'], {'source_checkpoint_artifact_unavailable': 1})
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        self.assertIsNone(target.get_job('note-a', 1))
        with self.assertRaisesRegex(SnapshotError, 'history_model_binding_not_available'):
            target.bind_history_model('note-a', 1, {})

    def test_gap_manifest_rejects_unrelated_owner_conflict_and_hidden_reference(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        collect(path, source, package_root(project, 'synthetic-import'))
        file = package_root(project, 'synthetic-import') / 'manifest.json'
        original = json.loads(file.read_text(encoding='utf-8'))
        for kind in ('owner', 'omitted', 'unrelated', 'duplicate'):
            value = deepcopy(original)
            if kind == 'owner':
                value['image_gaps'][0]['owners'] = ['unknown']
            elif kind == 'omitted':
                value['image_gaps'] = []
            elif kind == 'unrelated':
                value['image_gaps'][0]['path'] = '/static/screenshots/other.png'
            else:
                value['image_gaps'] *= 2
            file.write_text(canonical(value), encoding='utf-8')
            with self.subTest(kind=kind), self.assertRaises(SnapshotError):
                load(project, 'synthetic-import')

    def test_new_missing_hashed_image_and_permission_errors_are_not_source_gaps(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        snapshot['format'] = 'bilinote-project-history-v3'
        snapshot['pending_images'] = []
        path.write_text(canonical(snapshot), encoding='utf-8')
        (source / 'static/screenshots/shared.png').unlink()
        with self.assertRaisesRegex(SnapshotError, 'transfer_file_missing'):
            collect(path, source, package_root(project, 'hashed-loss'))
        snapshot['pending_images'] = [{'path': image['path'], 'reason': 'http_404'} for image in snapshot['images']]
        snapshot['images'] = []
        path.write_text(canonical(snapshot), encoding='utf-8')
        with patch('bilinote_runtime.history_transfer.collector.optional_image', side_effect=PermissionError('synthetic')):
            with self.assertRaises(PermissionError):
                collect(path, source, package_root(project, 'permission'))
        self.assertFalse((package_root(project, 'permission') / 'manifest.json').exists())

    def test_backend_only_missing_image_is_accounted_without_rewriting_export(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root, missing=False)
        result_file = source / 'note_results/note-a.json'
        result_file.write_text(canonical({'markdown': '![](/static/screenshots/backend-only.png)', 'generation': 1}), encoding='utf-8')
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['source_image_gaps'], 1)
        self.assertEqual(load(project, 'synthetic-import')['image_gaps'][0]['path'], '/static/screenshots/backend-only.png')

    def test_gap_appearing_during_collection_is_not_published_as_missing(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        from bilinote_runtime.history_transfer.references import optional_image
        calls = []
        def appeared(root, image):
            calls.append(image)
            if len(calls) == 2:
                (source / image.lstrip('/')).write_bytes(b'synthetic-late-image')
            return optional_image(root, image)
        with patch('bilinote_runtime.history_transfer.collector.optional_image', side_effect=appeared):
            with self.assertRaisesRegex(SnapshotError, 'source_changed_during_copy'):
                collect(path, source, package_root(project, 'synthetic-import'))
        self.assertFalse((package_root(project, 'synthetic-import') / 'manifest.json').exists())

    def test_directory_or_reparse_point_never_becomes_a_gap(self):
        from types import SimpleNamespace
        from bilinote_runtime.profile import ProfileError
        from bilinote_runtime.history_transfer.references import optional_image
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        image = source / 'static/screenshots/shared.png'
        image.mkdir()
        with self.assertRaisesRegex(SnapshotError, 'transfer_path_denied'):
            optional_image(source, '/static/screenshots/shared.png')
        original = Path.lstat
        def reparse(item, *args, **kwargs):
            info = original(item, *args, **kwargs)
            if item == image:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x400)
            return info
        with patch.object(Path, 'lstat', reparse):
            with self.assertRaises(ProfileError):
                optional_image(source, '/static/screenshots/shared.png')

    def test_gap_save_interruption_retries_idempotently_and_confirmation_hash_is_bound(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        with self.assertRaisesRegex(SnapshotError, 'transfer_changed_after_confirmation'):
            activate(project, 'synthetic-import', '0' * 64, target, confirm_image_gaps=True)
        with patch.object(target, 'import_history_transfer', side_effect=OSError('synthetic-save-failure')):
            with self.assertRaises(OSError):
                activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        self.assertEqual(target.history_image_gaps('note-a'), [])
        activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        self.assertEqual(len(target.history_image_gaps('note-a')), 1)

    def test_gap_never_silently_uses_existing_project_image_with_same_name(self):
        source, project, queue, path, snapshot, checkpoint = pending_fixture(self.root)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        image = project / 'backend/static/screenshots/shared.png'
        image.parent.mkdir(parents=True)
        image.write_bytes(b'unrelated-project-image')
        with self.assertRaisesRegex(SnapshotError, 'project_file_conflict'):
            activate(project, 'synthetic-import', result['manifest_hash'], target, confirm_image_gaps=True)
        self.assertEqual(image.read_bytes(), b'unrelated-project-image')
        self.assertEqual(target.history_image_gaps('note-a'), [])

    def test_collect_is_readonly_and_activation_paused_idempotent(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        source_before = {str(file): file.read_bytes() for file in source.rglob('*') if file.is_file()}
        package = package_root(project, 'synthetic-import')
        result = collect(path, source, package)
        self.assertEqual(result['resume_reasons'], {'model_mapping_required': 1})
        self.assertEqual(source_before, {str(file): file.read_bytes() for file in source.rglob('*') if file.is_file()})
        target_queue = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target_queue.set_manual_pause(True)
        first = activate(project, package.name, result['manifest_hash'], target_queue)
        self.assertEqual(first['state']['tasks'][0]['status'], 'PAUSED')
        self.assertEqual(len(first['state']['tasks'][0]['markdown']), 2)
        self.assertNotIn('8483', first['state']['tasks'][0]['markdown'][0]['content'])
        self.assertEqual(first, activate(project, package.name, result['manifest_hash'], target_queue))
        self.assertFalse(target_queue.has_runnable())
        self.assertEqual(target_queue.control_task('note-a', 'resume', 1)['status'], 'failed')
        target_queue.confirm_history_transfer(package.name, result['manifest_hash'])
        self.assertEqual(target_queue.control_task('note-a', 'resume', 1)['status'], 'failed')
        target_queue.bind_history_model('note-a', 1, {'model_id': 1, 'revision': 'synthetic'})
        self.assertEqual(target_queue.control_task('note-a', 'resume', 1)['status'], 'success')
        self.assertFalse(target_queue.has_runnable())
        with self.assertRaisesRegex(SnapshotError, 'history_model_binding_not_available'):
            target_queue.bind_history_model('note-a', 1, {'model_id': 2, 'revision': 'changed-while-runnable'})
        migrated = json.loads((project / 'backend/note_results/.task_checkpoints' / checkpoint.name).read_text(encoding='utf-8'))
        self.assertTrue(migrated['stages']['media']['video_path'].startswith(str(project)))
        self.assertEqual(migrated['signature'], json.loads(checkpoint.read_text(encoding='utf-8'))['signature'])
        self.assertIn('backend/data/shared.mp4', target_queue.history_assets('note-a'))

    def test_missing_checkpoint_keeps_history_without_executable_jobs(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        checkpoint.unlink()
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['resume_reasons'], {'source_checkpoint_missing': 1})
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        restored = activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertEqual(restored['state']['tasks'][0]['markdown'][1]['content'], snapshot['state']['tasks'][0]['markdown'][1]['content'])
        self.assertIsNone(target.get_job('note-a', 1))
        self.assertEqual(target.task_snapshot('note-a')['generation'], 1)

    def test_first_start_without_saved_checkpoint_is_not_fabricated_progress(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root, checkpoint=False)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['resume_reasons'], {'model_mapping_required': 1})
        self.assertIsNone(load(project, 'synthetic-import')['records'][0]['checkpoint'])

    def test_successful_text_and_paused_repair_preserve_budget_and_original_media(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        generate = queue.get_job('note-a', 1)
        queue.finish(generate['id'], 'succeeded')
        queue.enqueue_repair('note-a', 1, {})
        result_path = source / 'note_results/note-a.json'
        result_path.write_text(canonical({'generation': 1, 'markdown': '# 已成功文字', 'completion': {
            'status': 'partial', 'source': {'video_path': str(source / 'data/shared.mp4'),
                'video_url': 'https://example.test/video', 'platform': 'bilibili'},
            'items': [{'timestamp': 1, 'index': 0, 'url': None, 'token': 'missing'}]}}), encoding='utf-8')
        snapshot['state']['tasks'][0]['status'] = 'SUCCESS'
        path.write_text(canonical(snapshot), encoding='utf-8')
        result = collect(path, source, package_root(project, 'synthetic-import'))
        self.assertEqual(result['resume_reasons'], {'model_mapping_required': 1})
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertEqual(target.get_job('note-a', 1)['state'], 'succeeded')
        self.assertEqual(target.get_job('note-a', 1, 'repair')['automatic_attempts'], 0)
        self.assertFalse(target.has_runnable())
        restored = json.loads((project / 'backend/note_results/note-a.json').read_text(encoding='utf-8'))
        self.assertTrue(restored['completion']['source']['video_path'].startswith(str(project)))

    def test_changed_blob_rejected_before_any_project_publication(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        collect(path, source, package_root(project, 'synthetic-import'))
        manifest = load(project, 'synthetic-import')
        blob = package_root(project, 'synthetic-import') / 'blobs' / manifest['files'][0]['sha256']
        blob.write_bytes(b'changed')
        with self.assertRaises(SnapshotError):
            summary(project, 'synthetic-import')
        self.assertFalse((project / 'backend').exists())

    def test_missing_local_image_stops_instead_of_claiming_complete(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        (source / 'static/screenshots/shared.png').unlink()
        with self.assertRaisesRegex(SnapshotError, 'transfer_file_missing'):
            collect(path, source, package_root(project, 'synthetic-import'))
        self.assertFalse((package_root(project, 'synthetic-import') / 'manifest.json').exists())

    def test_external_checkpoint_path_is_not_scanned(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        data = json.loads(checkpoint.read_text(encoding='utf-8'))
        data['artifacts'][0]['path'] = str(self.root / 'outside.mp4')
        checkpoint.write_text(canonical(data), encoding='utf-8')
        with self.assertRaisesRegex(SnapshotError, 'transfer_external_file'):
            collect(path, source, package_root(project, 'synthetic-import'))

    def test_unknown_request_field_is_not_copied_or_logged(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        with queue._connection(write=True) as connection:
            payload = queue.get_job('note-a', 1)['payload']
            payload['api_key'] = 'synthetic-secret'
            connection.execute('UPDATE jobs SET payload=?', (json.dumps(payload),))
        with self.assertRaisesRegex(SnapshotError, 'credential_field_not_transferable'):
            collect(path, source, package_root(project, 'synthetic-import'))
        self.assertFalse((package_root(project, 'synthetic-import') / 'manifest.json').exists())

    def test_foreign_project_identity_is_never_overwritten(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        target.enqueue_generation('note-a', {'synthetic': 'existing'})
        with self.assertRaisesRegex(SnapshotError, 'project_history_conflict'):
            activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertEqual(target.get_job('note-a', 1)['payload'], {'synthetic': 'existing'})
        self.assertFalse((project / 'backend/static').exists())

    def test_external_images_are_not_claimed_as_local_copies(self):
        self.assertEqual(image_paths('![](https://example.test/static/screenshots/external.png)'), set())
        with self.assertRaisesRegex(SnapshotError, 'image_source_not_supported'):
            image_paths('![](http://127.0.0.1:8484/static/screenshots/other.png)')

    def test_shared_files_have_one_blob_and_trash_retains_other_owner(self):
        from app.services.task_trash.assets import Assets
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        second = deepcopy(snapshot['state']['tasks'][0])
        second.update(id='note-b', generation=0, status='PENDING')
        snapshot['state']['tasks'].append(second)
        path.write_text(canonical(snapshot), encoding='utf-8')
        result = collect(path, source, package_root(project, 'synthetic-import'))
        manifest = load(project, 'synthetic-import')
        picture = next(item for item in manifest['files'] if item['path'].endswith('shared.png'))
        self.assertEqual(picture['owners'], ['note-a', 'note-b'])
        self.assertEqual(len(list((package_root(project, 'synthetic-import') / 'blobs').iterdir())), result['unique_blobs'])
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        activate(project, 'synthetic-import', result['manifest_hash'], target)
        assets = Assets(project)
        assets.history_assets = target.history_assets
        planned, retained = assets.plan({'task': snapshot['state']['tasks'][0]}, {'complete': True, 'tasks': []})
        self.assertNotIn('backend/static/screenshots/shared.png', {item['path'] for item in planned})
        self.assertIn('backend/static/screenshots/shared.png', {item['path'] for item in retained})

    def test_source_edit_during_copy_stops_without_complete_manifest(self):
        import shutil
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        original = shutil.copyfile
        def changed(first, second, *args, **kwargs):
            result = original(first, second, *args, **kwargs)
            if str(first).endswith('shared.png'):
                Path(first).write_bytes(b'changed-synthetic-only')
            return result
        with patch('bilinote_runtime.history_transfer.collector.shutil.copyfile', changed):
            with self.assertRaisesRegex(SnapshotError, 'source_changed_during_copy'):
                collect(path, source, package_root(project, 'synthetic-import'))
        self.assertFalse((package_root(project, 'synthetic-import') / 'manifest.json').exists())

    def test_interrupted_publication_retries_same_package_without_duplicate_jobs(self):
        source, project, queue, path, snapshot, checkpoint = fixture(self.root)
        result = collect(path, source, package_root(project, 'synthetic-import'))
        target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
        target.set_manual_pause(True)
        with patch.object(target, 'import_history_transfer', side_effect=OSError('synthetic-save-failure')):
            with self.assertRaises(OSError):
                activate(project, 'synthetic-import', result['manifest_hash'], target)
        self.assertIsNone(target.get_job('note-a', 1))
        activate(project, 'synthetic-import', result['manifest_hash'], target)
        with target._connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)


class HistoryRoutesTests(unittest.IsolatedAsyncioTestCase):
    async def test_gap_confirmation_is_explicit_strict_and_has_no_automatic_calls(self):
        import sys
        from types import SimpleNamespace
        import httpx
        from fastapi import FastAPI
        from app.routers.project_data import router
        from app.services import project_data
        with tempfile.TemporaryDirectory() as temporary:
            source, project, queue, path, snapshot, checkpoint = pending_fixture(Path(temporary))
            result = collect(path, source, package_root(project, 'synthetic-import'))
            target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
            target.set_manual_pause(True)
            app = FastAPI()
            app.include_router(router)
            paths = SimpleNamespace(root=project, path=lambda *parts: project.joinpath(*parts))
            with patch.object(project_data, 'is_project', return_value=True), patch.object(project_data, 'project_paths', return_value=paths), \
                    patch.dict(sys.modules, {'app.services.task_queue': SimpleNamespace(get_repository=lambda: target)}):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
                    body = {'package_id': 'synthetic-import', 'manifest_hash': result['manifest_hash']}
                    response = await client.post('/project-data/history-packages/activate', json=body)
                    self.assertEqual(response.status_code, 409)
                    self.assertEqual(response.json()['detail'], 'source_image_gaps_confirmation_required')
                    response = await client.post('/project-data/history-packages/activate', json={**body, 'confirm_image_gaps': 'true'})
                    self.assertEqual(response.status_code, 422)
                    response = await client.post('/project-data/history-packages/activate', json={**body, 'confirm_image_gaps': True})
                    self.assertEqual(response.status_code, 200)
                    self.assertFalse(target.history_transfer('note-a')['frontend_saved'])
                    self.assertFalse(target.has_runnable())

    async def test_public_routes_have_no_payload_and_save_is_separate(self):
        import sys
        from types import SimpleNamespace
        import httpx
        from fastapi import FastAPI
        from app.routers.project_data import router
        from app.services import project_data
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, project, queue, path, snapshot, checkpoint = fixture(root)
            result = collect(path, source, package_root(project, 'synthetic-import'))
            target = QueueRepository(project / 'backend/data/task_queue.sqlite3')
            target.set_manual_pause(True)
            app = FastAPI()
            app.include_router(router)
            paths = SimpleNamespace(root=project, path=lambda *parts: project.joinpath(*parts))
            task_module = SimpleNamespace(get_repository=lambda: target)
            with patch.object(project_data, 'is_project', return_value=True), patch.object(project_data, 'project_paths', return_value=paths), \
                    patch.dict(sys.modules, {'app.services.task_queue': task_module}):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
                    listing = await client.get('/project-data/history-packages')
                    self.assertEqual(listing.status_code, 200)
                    self.assertNotIn('video_url', listing.text)
                    self.assertNotIn('原请求', listing.text)
                    body = {'package_id': 'synthetic-import', 'manifest_hash': result['manifest_hash']}
                    activated = await client.post('/project-data/history-packages/activate', json=body)
                    self.assertEqual(activated.status_code, 200)
                    self.assertFalse(target.history_transfer('note-a')['frontend_saved'])
                    saved = await client.post('/project-data/history-packages/saved', json=body)
                    self.assertEqual(saved.status_code, 200)
                    self.assertTrue(target.history_transfer('note-a')['frontend_saved'])
                    self.assertFalse(target.has_runnable())
                    registry = type('SyntheticRegistry', (), {
                        'models': lambda self: [{'id': 1, 'revision': 'synthetic-revision', 'model_name': 'synthetic-model'}],
                        'resolve': lambda self, *args, **kwargs: {'binding': {'model_id': 1, 'revision': 'synthetic-revision'}},
                    })
                    with patch('bilinote_runtime.model_registry.ModelRegistry', registry):
                        denied = await client.post('/project-data/history-packages/model', json={
                            'task_id': 'note-a', 'generation': 1, 'model_id': '1', 'confirm_equivalent': False})
                        self.assertEqual(denied.status_code, 409)
                        mapped = await client.post('/project-data/history-packages/model', json={
                            'task_id': 'note-a', 'generation': 1, 'model_id': '1', 'confirm_equivalent': True})
                        self.assertEqual(mapped.status_code, 200)
                    self.assertFalse(target.has_runnable())
                    listing = await client.get('/project-data/history-packages')
                    self.assertEqual(listing.json()['data']['packages'][0]['resume'][0]['reason'], 'ready')


if __name__ == '__main__':
    unittest.main()
