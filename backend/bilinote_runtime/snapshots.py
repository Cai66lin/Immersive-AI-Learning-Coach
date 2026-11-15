"""人工导出白名单格式和项目侧原子收件；不连接生产或接受任意本机路径。"""

import base64
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import uuid

from .profile import checked_path


class SnapshotError(ValueError):
    pass


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]+', value):
        raise SnapshotError('task_identifier_invalid')
    return value


def validate_snapshot(raw):
    pending_format = isinstance(raw, dict) and raw.get('format') == 'bilinote-project-history-v3'
    expected = {'format', 'exported_at', 'state', 'reading', 'images'} | ({'pending_images'} if pending_format else set())
    if not isinstance(raw, dict) or set(raw) != expected:
        raise SnapshotError('snapshot_format_invalid')
    full = raw['format'] in ('bilinote-project-history-v2', 'bilinote-project-history-v3')
    if raw['format'] not in ('bilinote-project-data-v1', 'bilinote-project-history-v2', 'bilinote-project-history-v3') or not isinstance(raw['exported_at'], str):
        raise SnapshotError('snapshot_format_invalid')
    state = raw['state']
    if (not isinstance(state, dict) or set(state) != {'tasks', 'currentTaskId', 'groups', 'assignments', 'groupOrder'}
            or not isinstance(state['tasks'], list) or not isinstance(state['groups'], list)
            or not isinstance(state['assignments'], dict) or not isinstance(state['groupOrder'], dict)):
        raise SnapshotError('history_format_invalid')
    ids = set()
    allowed = {'id', 'markdown', 'transcript', 'audioMeta', 'status', 'createdAt', 'formData',
               'generation', 'resultRevision', 'completion', 'resultToken'}
    if full:
        allowed.update(('message', 'repair'))
    form_fields = {'video_url', 'link', 'screenshot', 'platform', 'quality', 'model_name', 'provider_id',
                   'style', 'format', 'extras', 'video_understanding', 'video_interval', 'grid_size'}
    for task in state['tasks']:
        if not isinstance(task, dict) or set(task) - allowed or not {'id', 'markdown', 'formData'} <= task.keys():
            raise SnapshotError('task_fields_invalid')
        task_id = identifier(task['id'])
        if task_id in ids:
            raise SnapshotError('duplicate_task')
        ids.add(task_id)
        if not isinstance(task['formData'], dict) or task['formData'].keys() - form_fields:
            raise SnapshotError('form_fields_invalid')
        if full:
            if 'message' in task and not isinstance(task['message'], str):
                raise SnapshotError('task_message_invalid')
            repair = task.get('repair')
            if repair is not None and (not isinstance(repair, dict) or set(repair) - {'state', 'automatic_attempts', 'manual', 'message'}):
                raise SnapshotError('task_repair_invalid')
        markdown = task['markdown']
        if not isinstance(markdown, (str, list)):
            raise SnapshotError('markdown_invalid')
        if isinstance(markdown, list) and any(not isinstance(row, dict) or not isinstance(row.get('content'), str)
                                            for row in markdown):
            raise SnapshotError('markdown_invalid')
        if isinstance(markdown, list) and any(row.keys() - {'generation', 'resultRevision', 'completion',
                'ver_id', 'content', 'style', 'model_name', 'created_at'} for row in markdown):
            raise SnapshotError('markdown_fields_invalid')
        transcript, audio = task.get('transcript') or {}, task.get('audioMeta') or {}
        if (not isinstance(transcript, dict) or transcript.keys() - {'full_text', 'language', 'segments'}
                or not isinstance(audio, dict) or audio.keys() - {'cover_url', 'duration', 'platform', 'title', 'video_id', 'raw_info'}
                or not isinstance(audio.get('raw_info', {}), dict) or audio.get('raw_info', {}).keys() -
                {'title', 'uploader', 'description', 'tags', 'webpage_url', 'view_count', 'like_count', 'comment_count'}):
            raise SnapshotError('metadata_fields_invalid')
        if full and task.get('status') not in {'PENDING', 'RUNNING', 'SUCCESS', 'FAILD', 'FAILED',
                'PARSING', 'DOWNLOADING', 'TRANSCRIBING', 'SUMMARIZING', 'SAVING', 'PAUSING',
                'PAUSED', 'INTERRUPTED', 'CANCELLED'}:
            raise SnapshotError('task_status_invalid')
        if not full and task.get('status') != 'SUCCESS':
            raise SnapshotError('only_completed_notes_allowed')
        for key in ('generation', 'resultRevision'):
            if key in task and task[key] is not None and (type(task[key]) is not int or task[key] < 0):
                raise SnapshotError('result_version_invalid')
    if state['currentTaskId'] is not None and state['currentTaskId'] not in ids:
        raise SnapshotError('selection_invalid')
    if any(task_id not in ids for task_id in state['assignments']):
        raise SnapshotError('assignment_invalid')
    group_ids = set()
    for group in state['groups']:
        if (not isinstance(group, dict) or group.keys() - {'id', 'kind', 'name', 'bv', 'fallbackName'}
                or not isinstance(group.get('id'), str) or group['id'] in group_ids
                or group.get('kind') not in ('manual', 'auto')
                or any(not isinstance(value, str) for key, value in group.items())):
            raise SnapshotError('group_fields_invalid')
        group_ids.add(group['id'])
    if (any(not isinstance(value, str) for value in state['assignments'].values())
            or any(not isinstance(order, list) or any(not isinstance(key, str) or key not in ids for key in order)
                   or len(order) != len(set(order)) for order in state['groupOrder'].values())):
        raise SnapshotError('layout_fields_invalid')
    if not isinstance(raw['reading'], list) or not isinstance(raw['images'], list):
        raise SnapshotError('attachments_invalid')
    for row in raw['reading']:
        try:
            if set(row) != {'key', 'value'}:
                raise ValueError()
            key = json.loads(row['key'])
            if (not isinstance(key, list) or len(key) != 3 or key[0] not in ids
                    or key[1] not in ('markdown', 'transcript') or not isinstance(key[2], str)):
                raise ValueError()
            value = row['value']
            if (not isinstance(value, dict) or value.keys() - {'schema', 'progress', 'atEnd', 'anchor'}
                    or value.get('schema') != 1 or type(value['progress']) not in (int, float)
                    or not 0 <= value['progress'] <= 1 or type(value['atEnd']) is not bool):
                raise ValueError()
            anchor = value.get('anchor')
            if anchor is not None and (not isinstance(anchor, dict)
                    or anchor.keys() - {'key', 'occurrence', 'within', 'time'}
                    or not isinstance(anchor.get('key'), str) or type(anchor.get('occurrence')) is not int
                    or anchor['occurrence'] < 0 or type(anchor.get('within')) not in (int, float)
                    or not 0 <= anchor['within'] <= 1
                    or ('time' in anchor and type(anchor['time']) not in (int, float))):
                raise ValueError()
        except Exception:
            raise SnapshotError('reading_position_invalid') from None
    paths = set()
    for item in raw['images']:
        try:
            if set(item) != {'path', 'sha256', 'base64'}:
                raise ValueError()
            path = item['path']
            if (not isinstance(path, str) or not re.fullmatch(r'/static/screenshots/[\w./-]+\.(?:png|jpg|jpeg|gif|webp)', path, re.I)
                    or '..' in path.split('/') or path.lower() in paths):
                raise ValueError()
            paths.add(path.lower())
            image = base64.b64decode(item['base64'], validate=True)
            if hashlib.sha256(image).hexdigest() != item['sha256']:
                raise ValueError()
        except Exception:
            raise SnapshotError('image_integrity_failed') from None
    # 序列化完整校验有限数字和JSON类型，不裁剪知识内容。
    canonical(raw)
    if full:
        from .history_transfer.references import image_paths
        references = image_paths(state['tasks'])
        supplied = {item['path'] for item in raw['images']}
        pending = set()
        if pending_format:
            if not isinstance(raw['pending_images'], list):
                raise SnapshotError('pending_image_invalid')
            for item in raw['pending_images']:
                if (not isinstance(item, dict) or set(item) != {'path', 'reason'} or item['reason'] != 'http_404'
                        or not isinstance(item['path'], str) or item['path'] not in references
                        or item['path'].lower() in paths):
                    raise SnapshotError('pending_image_invalid')
                paths.add(item['path'].lower())
                pending.add(item['path'])
        if references - supplied - pending or (pending_format and supplied - references):
            raise SnapshotError('image_reference_missing')
    return deepcopy(raw)


def atomic_json(path, value, *, replace=False):
    path = Path(path)
    checked_path(path.parent, path.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '-' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8', newline='\n') as stream:
            stream.write(canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        checked_path(path.parent, path.name)
        if not replace and path.exists():
            raise SnapshotError('target_exists')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def publish_bytes(path, body):
    path = Path(path)
    checked_path(path.parent, path.name)
    if path.exists():
        if path.read_bytes() != body:
            raise SnapshotError('project_file_conflict')
        return
    temporary = path.with_name(path.name + '-' + uuid.uuid4().hex + '.tmp')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with temporary.open('xb') as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        checked_path(path.parent, path.name)
        if path.exists():
            if path.read_bytes() != body:
                raise SnapshotError('project_file_conflict')
            return
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class SnapshotInbox:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.RLock()

    def stage(self, raw):
        value = validate_snapshot(raw)
        if value['format'] in ('bilinote-project-history-v2', 'bilinote-project-history-v3'):
            raise SnapshotError('offline_history_package_required')
        key = digest(value)
        target = checked_path(self.root, 'imports', key + '.json')
        with self.lock:
            if target.exists():
                if json.loads(target.read_text(encoding='utf-8')) != value:
                    raise SnapshotError('snapshot_conflict')
            else:
                atomic_json(target, value)
        return {'id': key, 'tasks': len(value['state']['tasks']), 'reading': len(value['reading']),
                'images': len(value['images']), 'state': 'staged'}

    def load(self, key):
        if not isinstance(key, str) or not re.fullmatch('[a-f0-9]{64}', key):
            raise SnapshotError('snapshot_identifier_invalid')
        path = checked_path(self.root, 'imports', key + '.json')
        value = validate_snapshot(json.loads(path.read_text(encoding='utf-8')))
        if digest(value) != key:
            raise SnapshotError('snapshot_integrity_failed')
        return value

    def activate(self, key):
        """仅项目文件，无运行队列；已存在的同名异值文件绝不覆盖。"""
        with self.lock:
            value = self.load(key)
            publications = []
            for image in value['images']:
                target = checked_path(self.root, 'backend', *image['path'].lstrip('/').split('/'))
                publications.append((target, base64.b64decode(image['base64'])))
            for task in value['state']['tasks']:
                result = {'markdown': task['markdown'], 'transcript': task.get('transcript') or {},
                          'audio_meta': task.get('audioMeta') or {}, 'generation': task.get('generation') or 0,
                          'result_revision': task.get('resultRevision') or 1, 'completion': task.get('completion')}
                target = checked_path(self.root, 'backend', 'note_results', identifier(task['id']) + '.json')
                publications.append((target, canonical(result).encode('utf-8')))
            for target, body in publications:
                if target.exists() and target.read_bytes() != body:
                    raise SnapshotError('project_file_conflict')
            for target, body in publications:
                publish_bytes(target, body)
            state = deepcopy(value['state'])
            for task in state['tasks']:
                path = checked_path(self.root, 'backend', 'note_results', task['id'] + '.json')
                info = path.stat()
                task.update(projectImported=True, resultToken=f'{info.st_mtime_ns}:{info.st_size}')
            return {'id': key, 'state': state, 'reading': value['reading']}


def publish_sources(root, notes):
    """显式进入学习时冻结所选正文；更新当前清单后旧课自然检测版本变化。"""
    root = Path(root)
    manifest = checked_path(root, 'project.json')
    previous = json.loads(manifest.read_text(encoding='utf-8')) if manifest.exists() else {'version': 1, 'items': {}}
    if previous.get('version') != 1 or not isinstance(previous.get('items'), dict):
        raise SnapshotError('source_manifest_invalid')
    result = []
    seen = set()
    if not isinstance(notes, list) or not notes:
        raise SnapshotError('sources_empty')
    for note in notes:
        if not isinstance(note, dict) or set(note) not in ({'task_id', 'title', 'content', 'version'}, {'task_id', 'title', 'content', 'version', 'note_metadata'}):
            raise SnapshotError('source_fields_invalid')
        task_id = identifier(note['task_id'])
        if (task_id in seen or not isinstance(note['content'], str) or not isinstance(note['title'], str)
                or not note['title'].strip() or not isinstance(note['version'], str)):
            raise SnapshotError('source_fields_invalid')
        seen.add(task_id)
        source_id = digest(['project-note', task_id])[:24]
        raw = note['content'].encode('utf-8')
        revision = hashlib.sha256(raw).hexdigest()
        if 'note_metadata' in note:
            from .note_repository.frozen_metadata import source_revision, validate_metadata
            try:
                validate_metadata(note['note_metadata'], note['content'])
                if note['note_metadata']['version'] != note['version']:
                    raise ValueError()
                revision = source_revision(revision, note['note_metadata'])
            except ValueError:
                raise SnapshotError('source_metadata_invalid') from None
        relative = f'project/{source_id}/{revision}.md'
        target = checked_path(root, relative)
        if target.exists() and target.read_bytes() != raw:
            raise SnapshotError('source_integrity_failed')
        publish_bytes(target, raw)
        previous['items'][source_id] = {'id': source_id, 'title': note['title'], 'revision': revision,
            'file': relative, 'task_id': task_id, 'version': note['version']}
        if 'note_metadata' in note:
            previous['items'][source_id]['note_metadata'] = note['note_metadata']
        result.append({'id': source_id, 'title': note['title'], 'revision': revision})
    atomic_json(manifest, previous, replace=True)
    return result
