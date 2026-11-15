"""项目资料确定性工具；不推进教学、不连接生产数据库。"""

import threading
from bilinote_runtime.profile import is_project, project_paths, is_desktop, runtime_paths
from bilinote_runtime.snapshots import SnapshotInbox, SnapshotError, publish_sources

_lock = threading.RLock()


def history_packages():
    require_legacy_storage()
    if not is_project():
        raise SnapshotError('project_only')
    from bilinote_runtime.history_transfer.package import summary
    from app.services.task_queue import get_repository
    root = project_paths().path('imports', 'history-transfer')
    if not root.exists():
        return []
    rows = []
    for folder in root.iterdir():
        project_paths().path('imports', 'history-transfer', folder.name)
        if folder.is_dir():
            if (folder / 'manifest.json').is_file():
                item = summary(project_paths().root, folder.name)
                for record in item['resume']:
                    saved = get_repository().history_transfer(record['task_id'])
                    if saved and saved['package_id'] == item['id'] and saved['manifest_hash'] == item['manifest_hash']:
                        record['reason'] = saved['reason']
                rows.append(item)
    return rows


def activate_history(package_id, manifest_hash, confirm_image_gaps=False):
    require_legacy_storage()
    if not is_project():
        raise SnapshotError('project_only')
    from app.services.task_queue import get_repository
    from bilinote_runtime.history_transfer.package import activate
    from app.services.runtime_activity import runtime_activity
    with _lock, runtime_activity.refresh():
        return activate(project_paths().root, package_id, manifest_hash, get_repository(), confirm_image_gaps=confirm_image_gaps)


def confirm_history(package_id, manifest_hash):
    require_legacy_storage()
    if not is_project():
        raise SnapshotError('project_only')
    from app.services.task_queue import get_repository
    from bilinote_runtime.history_transfer.package import summary
    if summary(project_paths().root, package_id)['manifest_hash'] != manifest_hash:
        raise SnapshotError('transfer_integrity_failed')
    get_repository().confirm_history_transfer(package_id, manifest_hash)
    return {'saved': True}


def bind_history(task_id, generation, model_id, confirmed):
    require_legacy_storage()
    if not is_project() or confirmed is not True:
        raise SnapshotError('history_mapping_confirmation_required')
    from app.services.task_queue import get_repository
    from bilinote_runtime.model_registry import ModelRegistry
    repository, registry = get_repository(), ModelRegistry()
    model = next((item for item in registry.models() if str(item['id']) == str(model_id)), None)
    job = repository.get_job(task_id, generation)
    if not model or not job or model['model_name'] != job['payload']['model_name']:
        raise SnapshotError('history_model_not_equivalent')
    resolved = registry.resolve('generation', binding={'model_id': model['id'], 'revision': model['revision']})
    repository.bind_history_model(task_id, generation, resolved['binding'])
    return {'saved': True, 'task_id': task_id}


def inbox():
    require_legacy_storage()
    if not is_project():
        raise SnapshotError('project_only')
    return SnapshotInbox(project_paths().root)


def freeze_sources(notes):
    if not is_desktop():
        raise SnapshotError('project_only')
    with _lock:
        from bilinote_runtime.note_repository.binding import storage_enabled
        if storage_enabled():
            from app.services.note_repository import get_runtime
            from bilinote_runtime.note_repository.sources import freeze_notes
            notes = freeze_notes(get_runtime(required=True).repository, notes)
        elif isinstance(notes, list) and any(isinstance(note, dict) and 'note_metadata' in note for note in notes):
            # 只有新仓库的权威冻结器可附加映射；旧浏览器来源接口仍保持原四字段契约。
            raise SnapshotError('source_fields_invalid')
        return publish_sources(runtime_paths().path('sources'), notes)


def require_legacy_storage():
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        raise SnapshotError('legacy_import_disabled')
