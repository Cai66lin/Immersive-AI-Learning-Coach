"""旧包转为新仓库标准ZIP；所有写入仅限显式转换工作区与指定成品。"""

import os
import re
import shutil
from io import BytesIO
from contextlib import closing
from datetime import datetime
from pathlib import Path

from bilinote_runtime.note_repository.archive import Archives, file_digest
from bilinote_runtime.note_repository.contracts import RepositoryError, canonical, digest, identity, revision_payload, strict_json
from bilinote_runtime.note_repository.paths import safe_path, sync_directory
from bilinote_runtime.note_repository.provenance import source_note_id
from bilinote_runtime.note_repository.repository import NoteRepository
from .reader import image_references, read_package
from . import http_derivation


def atomic_record(path, value):
    temporary = safe_path(path.parent, path.name + '.part')
    encoded = canonical(value).encode('utf-8')
    if temporary.exists():
        if temporary.read_bytes() != encoded:
            raise RepositoryError('conversion_receipt_conflict')
    else:
        with temporary.open('xb') as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
    temporary.replace(path)
    sync_directory(path.parent)


def timestamp(value):
    if value is None or value == '':
        return 0
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return value / 1000 if value > 100000000000 else value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is not None:
                return max(0, parsed.timestamp())
        except ValueError:
            pass
    # 原始值另存证据；容器时间0表示未知，不编造生成时刻。
    return 0


def put_row(connection, table, value, keys):
    existing = connection.execute(f"SELECT * FROM {table} WHERE " + ' AND '.join(key + '=?' for key in keys),
                                  tuple(value[key] for key in keys)).fetchone()
    if existing is not None:
        if dict(existing) != value:
            raise RepositoryError('conversion_record_conflict')
        return
    columns = list(value)
    connection.execute(f"INSERT INTO {table}(" + ','.join(columns) + ') VALUES(' + ','.join('?' for _ in columns) + ')',
                       tuple(value[key] for key in columns))


def normalize(repository, manifest, folder, source_id, snapshot_id, fault):
    snapshot = manifest['snapshot']
    exported = timestamp(snapshot['exported_at'])
    notes = {task['id']: source_note_id(source_id, task['id']) for task in snapshot['state']['tasks']}
    assets, preparations, derivations = {}, [], {}
    for item in manifest['files']:
        path = safe_path(folder, 'blobs', item['sha256'])
        mime = ('image/' + ('jpeg' if item['path'].endswith(('.jpg', '.jpeg')) else item['path'].rsplit('.', 1)[-1])
                if item['path'].startswith('static/screenshots/') else 'application/octet-stream')
        if item['path'].endswith('.json'):
            data, proof = http_derivation.derive_json_resource(path.read_bytes(),
                source_sha256=item['sha256'], source_bytes=item['bytes'])
            if proof:
                derivations[item['path']] = proof
            asset = repository.resources.put(BytesIO(data), mime=mime,
                expected_hash=proof['resource_id'] if proof else item['sha256'], expected_size=len(data))
        else:
            with path.open('rb') as stream:
                asset = repository.resources.put(stream, mime=mime, expected_hash=item['sha256'], expected_size=item['bytes'])
        assets[item['path']] = asset
        preparations.append(asset)
    fault('conversion_resources_ready')
    gaps = {row['path']: set(row['owners']) for row in manifest.get('image_gaps', [])}
    records = {row['task_id']: row for row in manifest['records']}
    revision_lookup = {}
    with repository.database.transaction() as connection:
        if connection.execute("SELECT 1 FROM repository_meta WHERE key='conversion_normalized'").fetchone():
            # 上次已共同提交；不能再次改动归属或重放运行。
            return
        for task in snapshot['state']['tasks']:
            task_id, note_id = task['id'], notes[task['id']]
            created = timestamp(task.get('createdAt'))
            put_row(connection, 'note_records', {'id': note_id, 'head': None, 'created': created,
                    'updated': exported, 'trashed': None, 'sequence': len(revision_lookup) + 1}, ('id',))
            versions = task['markdown'] if isinstance(task['markdown'], list) else (
                [{'content': task['markdown']}] if task['markdown'] else [])
            evidence, unique, current = [], {}, []
            for index, version in enumerate(versions):
                original_id = version.get('ver_id')
                if original_id is not None and not isinstance(original_id, str):
                    raise RepositoryError('legacy_version_identity_invalid', 422)
                revision_id = 'version-' + digest([source_id, task_id, 'id', original_id] if original_id else
                                                  [source_id, task_id, 'unattributed', version])
                metadata = {key: value for key, value in version.items() if key != 'content'}
                payload = revision_payload({'markdown': version['content'], 'source': {
                    'source_id': source_id, 'task_id': task_id, 'attribution': 'unknown', 'version_evidence': metadata}})
                mapped = []
                resource_ids = set()
                for original, path in image_references(version['content']).items():
                    asset = assets.get(path.lstrip('/'))
                    if asset:
                        resource_ids.add(asset['id'])
                        state, reason = 'ready', 'verified_source'
                    elif task_id in gaps.get(path, set()):
                        state, reason = 'source_missing', 'source_not_found'
                    else:
                        raise RepositoryError('legacy_image_unaccounted', 422)
                    mapped.append({'revision_id': revision_id, 'original': original,
                                   'resource_id': asset['id'] if asset else None, 'state': state,
                                   'evidence': canonical({'path': path, 'reason': reason})})
                content_digest = digest({'payload': payload, 'resources': sorted(resource_ids)})
                if revision_id in unique:
                    if unique[revision_id] != content_digest:
                        raise RepositoryError('legacy_version_identity_conflict', 422)
                else:
                    unique[revision_id] = content_digest
                    row = {'id': revision_id, 'note_id': note_id, 'parent': None, 'ordinal': len(unique),
                           'payload': canonical(payload), 'digest': content_digest, 'run_id': None,
                           'created': timestamp(version.get('created_at')), 'source_ordinal': None}
                    put_row(connection, 'note_revisions', row, ('id',))
                    repository.resources.reference(connection, 'revision', revision_id, sorted(resource_ids))
                    for mapping in mapped:
                        put_row(connection, 'note_resource_maps', mapping, ('revision_id', 'original'))
                if original_id:
                    revision_lookup[(task_id, original_id)] = revision_id
                current.append((timestamp(version.get('created_at')), -index, revision_id))
                evidence.append({'original': metadata, 'revision_id': revision_id, 'attribution': 'unknown'})
            # 沿用源展示的时间降序与稳定首项，仅表示展示选择，不推断因果或父版本。
            head = max(current)[2] if current else None
            connection.execute('UPDATE note_records SET head=? WHERE id=?', (head, note_id))
            source_record = records[task_id]
            payload = {'source_status': task['status'], 'source_generation': task.get('generation'),
                       'title': (task.get('audioMeta') or {}).get('title') or '', 'created_at': task.get('createdAt'),
                       'resume_reason': 'source_terminal' if task['status'] in ('SUCCESS', 'CANCELLED') else 'evidence_unavailable'}
            put_row(connection, 'note_provenance', {'source_id': source_id, 'task_id': task_id, 'note_id': note_id,
                    'snapshot_id': snapshot_id, 'exported': exported, 'payload': canonical(payload), 'digest': digest(payload)},
                    ('source_id', 'task_id', 'snapshot_id'))
            owned = [item for item in manifest['files'] if task_id in item['owners']]
            details = {'form': task.get('formData', {}), 'transcript': task.get('transcript', {}),
                       'audio_meta': task.get('audioMeta', {}), 'message': task.get('message', ''),
                       'repair': task.get('repair', {}), 'created_at': task.get('createdAt'),
                       'version_evidence': {'versions': evidence, 'display_head': head,
                           'task_result': {key: task[key] for key in ('generation', 'resultRevision', 'completion', 'resultToken') if key in task},
                           'display_rule': 'source_time_desc_stable', 'source_record': source_record,
                           'resume_blocked': ['execution_configuration_unproven', 'charge_ledger_unproven'],
                           'files': [{'path': item['path'], 'resource_id': assets[item['path']]['id']} for item in owned]}}
            derived_files = [{'path': item['path'], **derivations[item['path']]} for item in owned if item['path'] in derivations]
            if derived_files:
                details['version_evidence']['json_derivations'] = derived_files
                details['version_evidence']['resume_blocked'].append('sanitized_json_not_executable')
            put_row(connection, 'note_source_details', {'source_id': source_id, 'task_id': task_id,
                    'snapshot_id': snapshot_id, 'payload': canonical(details), 'digest': digest(details)},
                    ('source_id', 'task_id', 'snapshot_id'))
            repository.resources.reference(connection, 'note', note_id, sorted({assets[item['path']]['id'] for item in owned}))
        write_organization(connection, snapshot, notes, revision_lookup, exported)
        for asset in preparations:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='prepared' AND owner_id=?", (asset['preparation_id'],))
        connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='prepared' AND resource_id IN "
                           "(SELECT resource_id FROM note_resource_refs WHERE owner_kind IN ('note','revision'))")
        connection.execute("INSERT INTO repository_meta VALUES('conversion_normalized',?)", (snapshot_id,))
        repository.database.changed(connection)
        fault('conversion_before_commit')
    fault('conversion_after_commit')


_LEGACY_SPACE = '\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'


def _legacy_bv(task):
    match = re.search(r'BV([0-9A-Za-z]+)', (task.get('formData') or {}).get('video_url') or '')
    return 'BV' + match[1] if match else None


def _legacy_page(task):
    url = (task.get('formData') or {}).get('video_url') or ''
    match = re.search(r'[?&]p=([0-9]+)', url) or re.search(r'/p([0-9]+)', url)
    return int(match[1]) if match else None


def _legacy_group_name(titles):
    """保持旧界面的UTF-16公共前缀、P号及标点收尾规则，不用任意标题兜底。"""
    if not titles:
        return '未命名合集'
    encoded = [title.encode('utf-16-le', errors='surrogatepass') for title in titles]
    prefix = bytearray()
    for offset in range(0, min(map(len, encoded)), 2):
        part = encoded[0][offset:offset + 2]
        if any(title[offset:offset + 2] != part for title in encoded[1:]):
            break
        prefix.extend(part)
    value = prefix.decode('utf-16-le', errors='surrogatepass')
    value = re.sub(r'[Pp][0-9]*$', '', value).strip(_LEGACY_SPACE)
    return value.rstrip('：:。，,.！!？?' + _LEGACY_SPACE).strip(_LEGACY_SPACE) or '未命名合集'


def organization_projection(state):
    """一次性转换沿用旧buildGroups／orderedIds，补足未独立落盘的自动组。"""
    tasks, assignments = state['tasks'], state['assignments']
    declared = {group['id']: group for group in state['groups']}
    groups, members, included = {}, [], set()
    for group_id, group in declared.items():
        identity(group_id)
        if group.get('kind') not in ('manual', 'auto'):
            raise RepositoryError('legacy_group_invalid', 422)
        name = (group.get('name') or group.get('fallbackName') or group.get('bv') or
                ('未命名分组' if group['kind'] == 'manual' else group_id.removeprefix('auto:')))
        if not isinstance(name, str) or not name.strip(_LEGACY_SPACE):
            raise RepositoryError('legacy_group_invalid', 422)
        groups[group_id] = {'id': group_id, 'name': name,
                            'metadata': {key: value for key, value in group.items() if key != 'id'}}
    for destination in assignments.values():
        if destination == '__ungrouped__' or destination in declared:
            continue
        if not destination.startswith('auto:') or not destination[5:]:
            raise RepositoryError('legacy_group_missing', 422)
        identity(destination)

    def add_members(group_id, values):
        ids = [task['id'] for task in values]
        valid = set(ids)
        saved = state['groupOrder'].get(group_id or '__ungrouped__', [])
        ordered = list(dict.fromkeys(task_id for task_id in saved if task_id in valid))
        selected = set(ordered)
        ordered.extend(task_id for task_id in ids if task_id not in selected)
        for position, task_id in enumerate(ordered):
            if task_id in included:
                raise RepositoryError('legacy_group_ambiguous', 422)
            included.add(task_id)
            # 冻结本次来源归属，不让目标端根据变化后的任务重新猜组。
            members.append({'task_id': task_id, 'group_id': group_id, 'position': position, 'automatic': 0})

    for group_id, group in declared.items():
        if group['kind'] == 'manual':
            groups[group_id]['name'] = group.get('name') or '未命名分组'
            add_members(group_id, [task for task in tasks if assignments.get(task['id']) == group_id])
    by_bv = {}
    for task in tasks:
        bv = _legacy_bv(task)
        if bv:
            by_bv.setdefault(bv, []).append(task)
    for destination in assignments.values():
        if destination.startswith('auto:') and destination[5:]:
            by_bv.setdefault(destination[5:], [])
    for bv, native in by_bv.items():
        group_id = 'auto:' + bv
        has_page = any(_legacy_page(task) is not None for task in native)
        visible = [task for task in tasks if assignments.get(task['id']) == group_id or
                   (has_page and not assignments.get(task['id']) and _legacy_bv(task) == bv)]
        if not visible:
            continue
        meta = declared.get(group_id, {})
        titles = [((task.get('audioMeta') or {}).get('title') or '').strip(_LEGACY_SPACE) for task in native]
        titles = [title for title in titles if title]
        name = meta.get('name') or (_legacy_group_name(titles) if titles else meta.get('fallbackName') or bv)
        if group_id not in groups:
            groups[group_id] = {'id': group_id, 'name': name, 'metadata': {'kind': 'auto', 'bv': bv, 'name': name}}
        else:
            groups[group_id]['name'] = name
        visible.sort(key=lambda task: (0, _legacy_page(task) or 0) if _legacy_bv(task) == bv else (1, 0))
        add_members(group_id, visible)
    add_members(None, [task for task in tasks if task['id'] not in included])
    return {'groups': list(groups.values()), 'memberships': members}


def write_organization(connection, snapshot, notes, revision_lookup, exported):
    projection = organization_projection(snapshot['state'])
    for group in projection['groups']:
        put_row(connection, 'note_groups', {'id': group['id'], 'name': group['name'], 'created': exported,
                'metadata': canonical(group['metadata'])}, ('id',))
    for member in projection['memberships']:
        row = {key: value for key, value in member.items() if key != 'task_id'}
        row['note_id'] = notes[member['task_id']]
        put_row(connection, 'note_memberships', row, ('note_id',))
    for reading in snapshot['reading']:
        key = strict_json(reading['key'])
        if not isinstance(key, list) or len(key) != 3 or key[0] not in notes or key[1] not in ('markdown', 'transcript'):
            raise RepositoryError('legacy_reading_identity_invalid', 422)
        revision = revision_lookup.get((key[0], key[2])) if key[2] else ''
        if key[2] and revision is None:
            raise RepositoryError('legacy_reading_revision_unknown', 422)
        put_row(connection, 'note_reading', {'note_id': notes[key[0]], 'revision_id': revision, 'kind': key[1],
                'value': canonical(reading['value']), 'version': 1, 'updated': exported}, ('note_id', 'revision_id', 'kind'))


def convert(folder, *, source_id, work_dir, output, fault=None):
    if not isinstance(source_id, str):
        raise RepositoryError('source_identity_conflict', 422)
    identity(source_id)
    folder, manifest, snapshot_id = read_package(folder)
    work, output = safe_path(Path(work_dir)), safe_path(Path(output).parent, Path(output).name)
    if output.suffix.lower() != '.zip':
        raise RepositoryError('conversion_output_invalid', 422)
    if work == folder or work.is_relative_to(folder) or folder.is_relative_to(work) or output.is_relative_to(folder) or output.is_relative_to(work):
        raise RepositoryError('conversion_path_overlap', 422)
    intent = {'format': 'bilinote-legacy-conversion-v1', 'source_id': source_id,
              'snapshot_id': snapshot_id, 'input': str(folder), 'output': str(output),
              'http_derivation_policy': http_derivation.POLICY}
    intent_path = safe_path(work, 'intent.json')
    if work.exists():
        if not intent_path.is_file() or strict_json(intent_path.read_text(encoding='utf-8')) != intent:
            raise RepositoryError('conversion_work_conflict')
    else:
        work.mkdir(parents=True, exist_ok=False)
        atomic_record(intent_path, intent)
    from bilinote_runtime.note_repository.runtime import InstanceLock
    instance = InstanceLock(work)
    try:
        return complete_conversion(folder, manifest, snapshot_id, source_id, work, output, intent, fault)
    finally:
        instance.close()


def complete_conversion(folder, manifest, snapshot_id, source_id, work, output, intent, fault):
    """同一显式工作区独占恢复，既不并行发布也不靠时间猜测另一个进程已退出。"""
    receipt_path = safe_path(work, 'receipt.json')
    if receipt_path.exists():
        receipt = strict_json(receipt_path.read_text(encoding='utf-8'))
        if any(receipt.get(key) != value for key, value in intent.items()):
            raise RepositoryError('conversion_receipt_conflict')
        if not output.is_file() or file_digest(output) != (receipt['sha256'], receipt['bytes']):
            raise RepositoryError('conversion_output_changed')
        return receipt
    if output.exists():
        # 只有下方持久安装意图能够解释已有成品；未知文件不覆盖。
        install = safe_path(work, 'install.json')
        if not install.is_file():
            raise RepositoryError('conversion_output_conflict')
    callback = fault or (lambda point: None)
    repository = NoteRepository(safe_path(work, 'normalized'))
    with closing(repository.database.connect()) as connection:
        normalized = connection.execute("SELECT value FROM repository_meta WHERE key='conversion_normalized'").fetchone()
    if normalized is None:
        normalize(repository, manifest, folder, source_id, snapshot_id, callback)
    archive = Archives(repository)
    operation = archive.export(operation_id='conversion-export')
    artifact = archive.artifact(operation['id'])
    sha, size = file_digest(artifact)
    receipt = {**intent, 'sha256': sha, 'bytes': size, 'notes': len(manifest['records']),
               'revisions': operation['progress']['counts']['revisions'], 'source_missing': len(manifest.get('image_gaps', [])),
               'tasks_resumed': 0}
    install_path = safe_path(work, 'install.json')
    if install_path.exists() and strict_json(install_path.read_text(encoding='utf-8')) != receipt:
        raise RepositoryError('conversion_output_conflict')
    atomic_record(install_path, receipt)
    if output.exists():
        if file_digest(output) != (sha, size):
            raise RepositoryError('conversion_output_conflict')
    else:
        output.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(output.parent).free < 2 * 1024 ** 3 + size:
            raise RepositoryError('disk_space', 507)
        temporary = safe_path(output.parent, output.name + '.part')
        if temporary.exists():
            if file_digest(temporary) != (sha, size):
                raise RepositoryError('conversion_partial_conflict')
        else:
            with artifact.open('rb') as source, temporary.open('xb') as destination:
                shutil.copyfileobj(source, destination, 1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
        callback('conversion_before_install')
        # 硬链接采用不覆盖的同卷安装，已存在即失败；随后只移除本次暂存名。
        os.link(temporary, output)
        temporary.unlink()
        sync_directory(output.parent)
    callback('conversion_after_install')
    atomic_record(receipt_path, receipt)
    return receipt
