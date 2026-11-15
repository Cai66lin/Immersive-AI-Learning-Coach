"""冻结源的离线采集：只读队列行及已核引用，不加载生产应用或配置。"""

import base64
from collections import Counter
from contextlib import closing
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile

from bilinote_runtime.profile import checked_path
from bilinote_runtime.snapshots import SnapshotError, atomic_json, canonical, digest, identifier, validate_snapshot
from .references import file_hash, image_paths, optional_image, regular, relative_file, strings


FORMAT = 'bilinote-history-transfer-v1'
GAP_FORMAT = 'bilinote-history-transfer-v2'
PAYLOAD_KEYS = {'video_url', 'platform', 'quality', 'link', 'screenshot', 'model_name', 'provider_id',
                'task_id', 'format', 'style', 'extras', 'video_understanding', 'video_interval',
                'grid_size', 'prefetched_transcript', '_transcriber_config'}


def no_credentials(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower().replace('-', '_') in {'api_key', 'apikey', 'cookie', 'cookies', 'authorization',
                                                 'password', 'access_token', 'refresh_token', 'client_secret'}:
                raise SnapshotError('credential_field_not_transferable')
            no_credentials(item)
    elif isinstance(value, list):
        for item in value:
            no_credentials(item)


def request_payload(value):
    no_credentials(value)
    if not isinstance(value, dict) or set(value) - PAYLOAD_KEYS:
        raise SnapshotError('source_request_format_unknown')
    if any(key not in value for key in ('video_url', 'platform', 'quality', 'model_name', 'provider_id')):
        raise SnapshotError('source_request_incomplete')
    if any(not isinstance(value[key], str) or not value[key].strip()
           for key in ('video_url', 'platform', 'quality', 'model_name', 'provider_id')):
        raise SnapshotError('source_request_incomplete')
    cfg = value.get('_transcriber_config', {})
    if not isinstance(cfg, dict) or set(cfg) - {'transcriber_type', 'whisper_model_size'}:
        raise SnapshotError('source_request_format_unknown')
    canonical(value)
    return value


def source_jobs(source, tasks, exported_at, work):
    database = checked_path(source, 'data', 'task_queue.sqlite3')
    if not database.is_file():
        raise SnapshotError('source_queue_missing')
    queue_files = [database] + [checked_path(source, 'data', 'task_queue.sqlite3' + suffix)
                                for suffix in ('-wal', '-shm')
                                if checked_path(source, 'data', 'task_queue.sqlite3' + suffix).exists()]
    before = {path.name: (path.stat().st_size, path.stat().st_mtime_ns, file_hash(path)) for path in queue_files}
    # SQLite即使mode=ro也可能创建-shm；只在本批短时副本上打开连接。
    with tempfile.TemporaryDirectory(prefix='queue-read-', dir=work) as temporary:
        for path in queue_files:
            shutil.copyfile(path, Path(temporary) / path.name)
        result = _read_jobs(Path(temporary) / database.name, tasks, exported_at)
    after = queue_fingerprint(source)
    if before != after:
        raise SnapshotError('source_changed_during_copy')
    return result


def queue_fingerprint(source):
    paths = [checked_path(source, 'data', 'task_queue.sqlite3' + suffix) for suffix in ('', '-wal', '-shm')]
    return {path.name: (path.stat().st_size, path.stat().st_mtime_ns, file_hash(path)) for path in paths if path.exists()}


def _read_jobs(database, tasks, exported_at):
    rows = {}
    # 未导入任何会创建路径或执行迁移的生产DAO。
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        required = {'task_id', 'generation', 'kind', 'payload', 'state', 'automatic_attempts',
                    'manual', 'phase', 'checkpoint_saved', 'updated_at'}
        if not required <= {row[1] for row in connection.execute('PRAGMA table_info(jobs)')}:
            raise SnapshotError('source_queue_schema_unknown')
        if not {'task_id', 'generation', 'cancelled', 'user_paused'} <= {
                row[1] for row in connection.execute('PRAGMA table_info(runs)')}:
            raise SnapshotError('source_queue_schema_unknown')
        if not connection.execute("SELECT 1 FROM settings WHERE key='user_pause'").fetchone():
            raise SnapshotError('source_not_globally_paused')
        if connection.execute("SELECT 1 FROM jobs WHERE state='running' LIMIT 1").fetchone():
            raise SnapshotError('source_has_running_jobs')
        for task in tasks:
            task_id = task['id']
            run = connection.execute('SELECT task_id,generation,cancelled,user_paused FROM runs WHERE task_id=?',
                                     (task_id,)).fetchone()
            jobs = []
            if run:
                for row in connection.execute('SELECT task_id,generation,kind,payload,state,automatic_attempts,manual,'
                        'phase,checkpoint_saved,updated_at FROM jobs WHERE task_id=? AND generation=?',
                        (task_id, run['generation'])):
                    job = dict(row)
                    if job['state'] not in {'queued', 'interrupted', 'succeeded', 'failed', 'cancelled'}:
                        raise SnapshotError('source_queue_state_unknown')
                    if job['updated_at'] > exported_at:
                        raise SnapshotError('source_changed_after_export')
                    if job['kind'] not in ('generate', 'repair'):
                        raise SnapshotError('source_job_kind_unknown')
                    job['payload'] = json.loads(job['payload'])
                    if job['kind'] == 'generate':
                        request_payload(job['payload'])
                    elif job['payload'] != {}:
                        raise SnapshotError('source_repair_request_unknown')
                    jobs.append(job)
            rows[task_id] = {'run': dict(run) if run else None, 'jobs': jobs}
    return rows


def collect(snapshot_file, source, package):
    """调用者先明确源根和新包路径；失败保留未完成包，不冒称可导入。"""
    source, package = Path(source).absolute(), Path(package).absolute()
    checked_path(source)
    checked_path(package)
    if package.exists():
        raise SnapshotError('transfer_target_exists')
    snapshot_file = Path(snapshot_file)
    snapshot = validate_snapshot(json.loads(snapshot_file.read_text(encoding='utf-8')))
    no_credentials(snapshot)
    allow_gaps = snapshot['format'] == 'bilinote-project-history-v3'
    if snapshot['format'] not in ('bilinote-project-history-v2', 'bilinote-project-history-v3'):
        raise SnapshotError('full_history_export_required')
    try:
        exported = datetime.fromisoformat(snapshot['exported_at'].replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        raise SnapshotError('export_time_invalid') from None
    tasks = snapshot['state']['tasks']
    package.mkdir(parents=True)
    (package / 'blobs').mkdir()
    queue_before = queue_fingerprint(source)
    first_jobs = source_jobs(source, tasks, exported, package)
    files, records, fingerprints = {}, [], {}
    gaps = {}
    supplied_images = {item['path']: item for item in snapshot['images']}

    def add_image(image, owner):
        supplied = supplied_images.get(image)
        if allow_gaps and supplied is None and optional_image(source, image) is None:
            gap = gaps.setdefault(image, {'path': image, 'reason': 'source_not_found', 'owners': []})
            if owner not in gap['owners']:
                gap['owners'].append(owner)
            return None
        entry = add(image.lstrip('/'), owner)
        if supplied and entry['sha256'] != supplied['sha256']:
            raise SnapshotError('source_image_changed_after_export')
        if image in gaps:
            raise SnapshotError('source_changed_during_copy')
        return entry

    def add(relative, owner, expected=None):
        relative = relative_file(relative)
        path = regular(source, relative)
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            raise SnapshotError('transfer_path_denied')
        sha = file_hash(path)
        if relative in files and files[relative]['sha256'] != sha:
            raise SnapshotError('source_changed_during_copy')
        if expected and sha != expected:
            raise SnapshotError('source_artifact_changed')
        if path.suffix.lower() == '.json':
            no_credentials(json.loads(path.read_text(encoding='utf-8')))
        blob = checked_path(package, 'blobs', sha)
        if not blob.exists():
            if shutil.disk_usage(package).free < before.st_size + 2 * 1024 ** 3:
                raise SnapshotError('transfer_disk_headroom_insufficient')
            shutil.copyfile(path, blob)
        if file_hash(blob) != sha:
            raise SnapshotError('transfer_copy_failed')
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size) or file_hash(path) != sha:
            raise SnapshotError('source_changed_during_copy')
        entry = files.setdefault(relative, {'path': relative, 'sha256': sha, 'bytes': after.st_size,
                                           'source_path': str(path), 'owners': []})
        if owner not in entry['owners']:
            entry['owners'].append(owner)
        fingerprints[relative] = (after.st_size, after.st_mtime_ns, sha)
        if path.suffix.lower() in ('.json', '.md'):
            text = path.read_text(encoding='utf-8')
            for image in image_paths(json.loads(text) if path.suffix.lower() == '.json' else text):
                add_image(image, owner)
        return entry

    for task in tasks:
        task_id = identifier(task['id'])
        row = first_jobs[task_id]
        run, jobs = row['run'], row['jobs']
        generation = task.get('generation') or (run['generation'] if run else 0)
        record = {'task_id': task_id, 'generation': generation, 'source_status': task['status'],
                  'run': run, 'jobs': jobs, 'reason': 'source_job_missing', 'checkpoint': None,
                  'source_state': {'run_present': run is not None, 'generate_job_present': any(job['kind'] == 'generate' for job in jobs),
                                   'status_file_present': False, 'status': None, 'status_generation': None,
                                   'result_file_present': False, 'result_generation': None, 'result_has_markdown': False}}
        for image in image_paths(task):
            add_image(image, task_id)
        # 仅这些按精确任务编号归属的文件可读，不递归整目录。
        for suffix in ('.json', '.status.json', '_audio.json', '_transcript.json', '_markdown.md', '.gpt.checkpoint.json'):
            relative = 'note_results/' + task_id + suffix
            if checked_path(source, relative).is_file():
                add(relative, task_id)
                text = checked_path(source, relative).read_text(encoding='utf-8')
                if suffix == '.status.json':
                    status = json.loads(text)
                    record['source_state'].update(status_file_present=True, status=status.get('status'), status_generation=status.get('generation'))
                elif suffix == '.json':
                    result = json.loads(text)
                    record['source_state'].update(result_file_present=True, result_generation=result.get('generation'), result_has_markdown=bool(result.get('markdown')))
                for image in image_paths(json.loads(text) if suffix.endswith('.json') else text):
                    add_image(image, task_id)
        key = hashlib.sha256(task_id.encode('utf-8')).hexdigest() + '_g' + str(generation)
        gpt = 'note_results/' + key + '.gpt.checkpoint.json'
        if checked_path(source, gpt).is_file():
            add(gpt, task_id)
        generate = next((job for job in jobs if job['kind'] == 'generate'), None)
        if generate and generate['payload']['platform'] == 'local':
            local = Path(generate['payload']['video_url'])
            if not local.is_absolute():
                local = source / local
            try:
                relative = local.absolute().relative_to(source).as_posix()
            except ValueError:
                raise SnapshotError('transfer_external_file') from None
            add(relative, task_id)
        if run and run['generation'] != generation:
            record['reason'] = 'source_generation_mismatch'
        elif run and run['cancelled']:
            record['reason'] = 'source_cancelled'
        elif generate and generate['state'] in ('queued', 'interrupted'):
            relative = 'note_results/.task_checkpoints/' + key + '.json'
            path = checked_path(source, relative)
            if path.is_file():
                add(relative, task_id)
                checkpoint = json.loads(path.read_text(encoding='utf-8'))
                signature = hashlib.sha256(json.dumps(generate['payload'], ensure_ascii=False,
                    sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
                valid = (checkpoint.get('version') == 1 and checkpoint.get('task_id') == task_id
                    and checkpoint.get('generation') == generation and checkpoint.get('signature') == signature
                    and isinstance(checkpoint.get('stages'), dict) and isinstance(checkpoint.get('artifacts'), list))
                if valid and set(checkpoint['stages']) - {'subtitles', 'media', 'transcript', 'summary', 'postprocess'}:
                    valid = False
                record['reason'] = 'model_mapping_required' if valid else 'source_checkpoint_invalid'
                record['checkpoint'] = relative if valid else None
                if valid:
                    for artifact in checkpoint['artifacts']:
                        if artifact.get('until') in checkpoint['stages']:
                            continue
                        try:
                            artifact_path = Path(artifact['path']).absolute()
                            rel = artifact_path.relative_to(source).as_posix()
                            entry = add(rel, task_id, artifact['sha256'])
                            if entry['bytes'] != artifact['size']:
                                raise SnapshotError('source_artifact_changed')
                        except ValueError:
                            raise SnapshotError('transfer_external_file') from None
                        except KeyError:
                            record['reason'] = 'source_checkpoint_artifact_unavailable'
                        except SnapshotError as error:
                            if str(error) in ('transfer_path_denied',):
                                raise
                            record['reason'] = 'source_checkpoint_artifact_unavailable'
                    for image in image_paths(checkpoint['stages']):
                        if add_image(image, task_id) is None:
                            record['reason'] = 'source_checkpoint_artifact_unavailable'
            else:
                # 从未保存阶段的待执行请求可以首次开始，已登记过断点则绝不能静默重做。
                record['reason'] = 'source_checkpoint_missing' if generate['checkpoint_saved'] else 'model_mapping_required'
        elif generate:
            record['reason'] = 'source_job_terminal'
            repair = next((job for job in jobs if job['kind'] == 'repair' and job['state'] in ('queued', 'interrupted')), None)
            if generate['state'] == 'succeeded' and repair:
                result_path = checked_path(source, 'note_results', task_id + '.json')
                result = json.loads(result_path.read_text(encoding='utf-8')) if result_path.is_file() else {}
                completion = result.get('completion') or {}
                original = completion.get('source') or {}
                video = original.get('video_path')
                record['reason'] = 'source_repair_media_missing'
                if result.get('generation') == generation and isinstance(completion.get('items'), list) and isinstance(video, str):
                    try:
                        relative = Path(video).absolute().relative_to(source).as_posix()
                    except ValueError:
                        raise SnapshotError('transfer_external_file') from None
                    if checked_path(source, relative_file(relative)).is_file():
                        add(relative, task_id)
                        record['reason'] = 'model_mapping_required'
        records.append(record)
    if first_jobs != source_jobs(source, tasks, exported, package):
        raise SnapshotError('source_changed_during_copy')
    if queue_before != queue_fingerprint(source):
        raise SnapshotError('source_changed_during_copy')
    if digest(json.loads(snapshot_file.read_text(encoding='utf-8'))) != digest(snapshot):
        raise SnapshotError('source_changed_during_copy')
    for relative, previous in fingerprints.items():
        path = regular(source, relative)
        info = path.stat()
        if (info.st_size, info.st_mtime_ns, file_hash(path)) != previous:
            raise SnapshotError('source_changed_during_copy')
    for image in gaps:
        if optional_image(source, image) is not None:
            raise SnapshotError('source_changed_during_copy')
    compact_snapshot = deepcopy(snapshot)
    # 配图正文只保存为去重blob；包内不再保留第二份base64大副本。
    for image in compact_snapshot['images']:
        image.pop('base64')
    manifest = {'format': GAP_FORMAT if allow_gaps else FORMAT, 'snapshot': compact_snapshot, 'records': records, 'source_root': str(source),
                'files': sorted(files.values(), key=lambda item: item['path']), 'source_export_hash': digest(snapshot)}
    if allow_gaps:
        manifest['image_gaps'] = sorted(gaps.values(), key=lambda item: item['path'])
    atomic_json(package / 'manifest.json', manifest)
    return {'id': package.name, 'tasks': len(tasks), 'images': len(image_paths(tasks)),
            'source_image_gaps': len(gaps),
            'files': len(files), 'unique_blobs': len({item['sha256'] for item in files.values()}),
            'states': dict(Counter(task['status'] for task in tasks)),
            'source_missing': {key: sum(not row['source_state'][key] for row in records)
                               for key in ('run_present', 'generate_job_present', 'status_file_present', 'result_file_present')},
            'resume_reasons': dict(Counter(item['reason'] for item in records)), 'manifest_hash': digest(manifest)}
