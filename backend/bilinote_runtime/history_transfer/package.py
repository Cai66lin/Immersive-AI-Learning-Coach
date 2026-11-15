"""本机资料包校验与发布；收据把文件发布、队列承接与前端保存分开。"""

import base64
from copy import deepcopy
import hashlib
import json
import re
import shutil
from pathlib import Path

from bilinote_runtime.profile import checked_path
from bilinote_runtime.snapshots import SnapshotError, atomic_json, canonical, digest, publish_bytes, validate_snapshot
from .collector import FORMAT, GAP_FORMAT, no_credentials, request_payload
from .references import file_hash, image_paths, regular, relative_file, relocate


def package_root(root, package_id):
    if not isinstance(package_id, str) or not re.fullmatch('[a-z0-9-]+', package_id):
        raise SnapshotError('transfer_identifier_invalid')
    return checked_path(root, 'imports', 'history-transfer', package_id)


def load(root, package_id):
    folder = package_root(root, package_id)
    manifest = json.loads(checked_path(folder, 'manifest.json').read_text(encoding='utf-8'))
    gap_format = manifest.get('format') == GAP_FORMAT
    expected = {'format', 'snapshot', 'records', 'files', 'source_export_hash', 'source_root'} | ({'image_gaps'} if gap_format else set())
    if set(manifest) != expected or manifest['format'] not in (FORMAT, GAP_FORMAT):
        raise SnapshotError('transfer_format_invalid')
    if not isinstance(manifest['source_root'], str) or not Path(manifest['source_root']).is_absolute():
        raise SnapshotError('transfer_format_invalid')
    tasks = {task['id']: task for task in manifest['snapshot']['state']['tasks']}
    seen = set()
    for item in manifest['files']:
        if set(item) != {'path', 'sha256', 'bytes', 'source_path', 'owners'}:
            raise SnapshotError('transfer_file_invalid')
        path = relative_file(item['path'])
        if Path(item['source_path']) != Path(manifest['source_root']) / path:
            raise SnapshotError('transfer_path_denied')
        if path.lower() in seen or not re.fullmatch('[a-f0-9]{64}', item['sha256']):
            raise SnapshotError('transfer_file_invalid')
        seen.add(path.lower())
        if type(item['bytes']) is not int or item['bytes'] < 0 or not item['owners'] or any(owner not in tasks for owner in item['owners']):
            raise SnapshotError('transfer_owner_invalid')
        blob = checked_path(folder, 'blobs', item['sha256'])
        if not blob.is_file() or blob.stat().st_size != item['bytes'] or file_hash(blob) != item['sha256']:
            raise SnapshotError('transfer_integrity_failed')
    expanded = deepcopy(manifest['snapshot'])
    for image in expanded['images']:
        if set(image) != {'path', 'sha256'} or not any(
                item['path'] == image['path'].lstrip('/') and item['sha256'] == image['sha256'] for item in manifest['files']):
            raise SnapshotError('image_reference_missing')
        image['base64'] = base64.b64encode(checked_path(folder, 'blobs', image['sha256']).read_bytes()).decode('ascii')
    snapshot = validate_snapshot(expanded)
    if snapshot['format'] != ('bilinote-project-history-v3' if gap_format else 'bilinote-project-history-v2') or digest(snapshot) != manifest['source_export_hash']:
        raise SnapshotError('transfer_integrity_failed')
    # 清单必须恰好解释本包所有历史及后台成果中的未携带引用，不能伪造归属或藏掉引用。
    references = {}
    def reference(value, owners):
        for path in image_paths(value):
            references.setdefault(path, set()).update(owners)
    for task in snapshot['state']['tasks']:
        reference(task, [task['id']])
    for item in manifest['files']:
        if item['path'].endswith(('.json', '.md')):
            text = checked_path(folder, 'blobs', item['sha256']).read_text(encoding='utf-8')
            reference(json.loads(text) if item['path'].endswith('.json') else text, item['owners'])
    available = {'/' + item['path'] for item in manifest['files']}
    gaps = {}
    if gap_format:
        if not isinstance(manifest['image_gaps'], list):
            raise SnapshotError('source_image_gap_invalid')
        for gap in manifest['image_gaps']:
            if (not isinstance(gap, dict) or set(gap) != {'path', 'reason', 'owners'}
                    or not isinstance(gap['path'], str) or gap['path'] in gaps or gap['path'] in available
                    or gap['reason'] != 'source_not_found' or not isinstance(gap['owners'], list)
                    or not gap['owners'] or len(gap['owners']) != len(set(gap['owners']))
                    or set(gap['owners']) != references.get(gap['path'], set())
                    or gap['path'] in {image['path'] for image in snapshot['images']}):
                raise SnapshotError('source_image_gap_invalid')
            gaps[gap['path']] = gap
    if set(references) - available != set(gaps):
        raise SnapshotError('image_reference_missing')
    for path, owners in references.items():
        asset = next((item for item in manifest['files'] if '/' + item['path'] == path), None)
        if asset and not owners <= set(asset['owners']):
            raise SnapshotError('transfer_owner_invalid')
    by_id = {}
    for record in manifest['records']:
        if set(record) != {'task_id', 'generation', 'source_status', 'run', 'jobs', 'reason', 'checkpoint', 'source_state'}:
            raise SnapshotError('transfer_record_invalid')
        task_id = record['task_id']
        if task_id not in tasks or task_id in by_id or type(record['generation']) is not int or record['generation'] < 0:
            raise SnapshotError('transfer_record_invalid')
        if record['source_status'] != tasks[task_id]['status']:
            raise SnapshotError('transfer_record_invalid')
        kinds = set()
        for job in record['jobs']:
            if set(job) != {'task_id', 'generation', 'kind', 'payload', 'state', 'automatic_attempts', 'manual', 'phase', 'checkpoint_saved', 'updated_at'}:
                raise SnapshotError('transfer_record_invalid')
            if job['kind'] in kinds or job['state'] not in {'queued', 'interrupted', 'succeeded', 'failed', 'cancelled'}:
                raise SnapshotError('transfer_record_invalid')
            kinds.add(job['kind'])
            if any(type(job[name]) is not int or job[name] < 0 for name in ('generation', 'automatic_attempts', 'manual', 'checkpoint_saved')):
                raise SnapshotError('transfer_record_invalid')
            if job['task_id'] != task_id or job['generation'] != record['generation'] or job['kind'] not in ('generate', 'repair'):
                # 代次不一致的原记录可归档，但绝不当作可执行作业。
                if record['reason'] != 'source_generation_mismatch':
                    raise SnapshotError('transfer_record_invalid')
            if job['kind'] == 'generate':
                request_payload(job['payload'])
            elif job['payload'] != {}:
                raise SnapshotError('transfer_record_invalid')
        if record['reason'] == 'model_mapping_required' and record['checkpoint']:
            if record['checkpoint'] not in {item['path'] for item in manifest['files']}:
                raise SnapshotError('transfer_record_invalid')
        if record['reason'] == 'model_mapping_required':
            active_generation = any(job['kind'] == 'generate' and job['state'] in ('queued', 'interrupted') for job in record['jobs'])
            active_repair = any(job['kind'] == 'generate' and job['state'] == 'succeeded' for job in record['jobs']) and any(
                job['kind'] == 'repair' and job['state'] in ('queued', 'interrupted') for job in record['jobs'])
            if not active_generation and not active_repair:
                raise SnapshotError('transfer_record_invalid')
        by_id[task_id] = record
    if set(by_id) != set(tasks):
        raise SnapshotError('transfer_record_invalid')
    return manifest


def summary(root, package_id):
    manifest = load(root, package_id)
    return {'id': package_id, 'manifest_hash': digest(manifest), 'tasks': len(manifest['records']),
            'images': len(image_paths(manifest['snapshot']['state']['tasks'])),
            'available_images': sum(item['path'].startswith('static/screenshots/') for item in manifest['files']),
            'image_gaps': manifest.get('image_gaps', []),
            'reading': len(manifest['snapshot']['reading']),
            'resume': [{'task_id': row['task_id'], 'generation': row['generation'], 'reason': row['reason'],
                        'source_state': row['source_state'],
                        'model_name': next((job['payload']['model_name'] for job in row['jobs'] if job['kind'] == 'generate'), '')}
                       for row in manifest['records']]}


def activate(root, package_id, expected_hash, repository, *, confirm_image_gaps=False):
    manifest = load(root, package_id)
    if digest(manifest) != expected_hash:
        raise SnapshotError('transfer_changed_after_confirmation')
    if manifest.get('image_gaps') and confirm_image_gaps is not True:
        raise SnapshotError('source_image_gaps_confirmation_required')
    folder = package_root(root, package_id)
    state_file = checked_path(folder, 'activated-state.json')
    if state_file.exists():
        result = json.loads(state_file.read_text(encoding='utf-8'))
        if result.get('manifest_hash') != expected_hash:
            raise SnapshotError('transfer_receipt_conflict')
        return result
    for gap in manifest.get('image_gaps', []):
        # 项目已有同路径资源时不借它冒充源缺图的原文件，也不覆盖或删除。
        if checked_path(root, 'backend', gap['path'].lstrip('/')).exists():
            raise SnapshotError('project_file_conflict')
    receipt = checked_path(folder, 'publication.json')
    if receipt.exists():
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        if saved.get('manifest_hash') != expected_hash:
            raise SnapshotError('transfer_receipt_conflict')
    else:
        atomic_json(receipt, {'manifest_hash': expected_hash, 'state': 'preparing'})
    mapping = {item['source_path']: str(checked_path(root, 'backend', item['path'])) for item in manifest['files']}
    publications = []
    for item in manifest['files']:
        path = item['path']
        target = checked_path(root, 'backend', path)
        source = checked_path(folder, 'blobs', item['sha256'])
        # 原始模型分块保持字节；其签名在真正继续前由缓存守卫校验。
        status_record = next((record for record in manifest['records'] if path == 'note_results/' + record['task_id'] + '.status.json'), None)
        if status_record:
            body = canonical({'status': status_record['source_status'], 'generation': status_record['generation']}).encode('utf-8')
        elif path.endswith('.gpt.checkpoint.json'):
            body = source.read_bytes()
        elif path.endswith('.json'):
            data = json.loads(source.read_text(encoding='utf-8'))
            no_credentials(data)
            body = canonical(relocate(data, mapping, manifest['source_root'], root)).encode('utf-8')
        elif path.endswith('.md'):
            body = relocate(source.read_text(encoding='utf-8'), mapping).encode('utf-8')
        else:
            body = None
        if target.exists() and (file_hash(target) != (hashlib.sha256(body).hexdigest() if body is not None else item['sha256'])):
            raise SnapshotError('project_file_conflict')
        publications.append((target, source, body))
    # 队列身份的冲突必须在发布前检查；真正登记仍有事务内二次检查。
    repository.check_history_transfer(package_id, expected_hash, manifest['records'])
    for target, source, body in publications:
        if not target.exists() and shutil.disk_usage(root).free < source.stat().st_size + 2 * 1024 ** 3:
            raise SnapshotError('transfer_disk_headroom_insufficient')
        if body is not None:
            publish_bytes(target, body)
        elif not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.history-transfer.tmp')
            if temporary.exists():
                if file_hash(temporary) != file_hash(source):
                    raise SnapshotError('transfer_partial_file')
            else:
                shutil.copyfile(source, temporary)
            if file_hash(temporary) != file_hash(source):
                raise SnapshotError('transfer_copy_failed')
            temporary.replace(target)
    state = relocate(deepcopy(manifest['snapshot']['state']), mapping, manifest['source_root'], root)
    for task, record in zip(state['tasks'], manifest['records']):
        if task['id'] != record['task_id']:
            raise SnapshotError('transfer_record_order_invalid')
        task['generation'] = record['generation']
        task['projectImported'] = True
        task['historyTransfer'] = {'packageId': package_id, 'sourceStatus': task['status'],
                                  'resumeReason': record['reason']}
        owned_gaps = [{'path': gap['path'], 'reason': gap['reason']}
                      for gap in manifest.get('image_gaps', []) if task['id'] in gap['owners']]
        if owned_gaps:
            task['historyTransfer']['imageGaps'] = owned_gaps
        task.pop('resultToken', None)
        # 没有后台结果时仍保存前端所有旧成果，不能从历史缺失推导未生成。
        result_path = checked_path(root, 'backend', 'note_results', task['id'] + '.json')
        if not result_path.exists():
            markdown = task['markdown']
            latest = markdown[-1]['content'] if isinstance(markdown, list) and markdown else markdown if isinstance(markdown, str) else ''
            publish_bytes(result_path, canonical({'markdown': latest, 'transcript': task.get('transcript', {}),
                'audio_meta': task.get('audioMeta', {}), 'generation': record['generation'],
                'completion': task.get('completion'), 'result_revision': task.get('resultRevision') or 1}).encode('utf-8'))
        # 状态投影保持源状态，不能凭旧成果写SUCCESS。
        status_path = checked_path(root, 'backend', 'note_results', task['id'] + '.status.json')
        if not status_path.exists():
            publish_bytes(status_path, canonical({'status': task['status'], 'generation': record['generation']}).encode('utf-8'))
    repository.import_history_transfer(package_id, expected_hash, manifest['records'], manifest['files'],
        {'source_root': manifest['source_root'], 'target_root': str(root), 'paths': mapping},
        image_gaps=manifest.get('image_gaps', []))
    atomic_json(receipt, {'manifest_hash': expected_hash, 'state': 'backend_saved'}, replace=True)
    result = {'id': package_id, 'manifest_hash': expected_hash, 'state': state, 'reading': manifest['snapshot']['reading']}
    atomic_json(state_file, result)
    return result
