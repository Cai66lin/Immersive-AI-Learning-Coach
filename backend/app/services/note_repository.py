"""统一笔记仓库仅由可信生命周期显式打开；HTTP不能改变根或启用模式。"""

from bilinote_runtime.note_repository.binding import storage_enabled
from bilinote_runtime.note_repository.contracts import RepositoryError
from bilinote_runtime.note_repository.runtime import NoteRuntime


_runtime = None


def create_runtime(*, root=None, environ=None, **options):
    if not storage_enabled(environ):
        return None
    if root is None:
        from bilinote_runtime.profile import is_desktop, runtime_paths
        if not is_desktop(environ):
            raise RepositoryError("storage_profile_not_ready")
        root = runtime_paths().note_repository
    return NoteRuntime(root, **options)


def register_runtime(runtime):
    global _runtime
    if _runtime is not None and not _runtime.closed and runtime is not _runtime:
        raise RepositoryError("repository_in_use")
    _runtime = runtime
    if runtime is not None:
        runtime.model_resolver = resolve_public_generation_model
        runtime.repository.index_cleanup = cleanup_note_index


def cleanup_note_index(note_id):
    """清空后的派生索引延迟逐项处理，不加载来源或触发嵌入。"""
    from app.services.chat_index_service import get_chat_index_service
    get_chat_index_service().forget_for_trash(note_id)


def get_runtime(*, required=False):
    if _runtime is not None and not _runtime.closed:
        return _runtime
    if required or storage_enabled():
        raise RepositoryError("repository_not_ready", 503)
    return None


def resolve_public_generation_model(model_id):
    """仅用户明确确认时读取本机公开模型身份，不测试供应商或返回认证值。"""
    from bilinote_runtime.model_registry import ModelRegistry, RegistryError
    from bilinote_runtime.note_repository.resume import public_model_binding
    try:
        registry = ModelRegistry()
        model = next((row for row in registry.models() if row['id'] == model_id), None)
        if model is None:
            raise RepositoryError('model_not_configured')
        provider = registry.provider(model['provider_id'])
        resolved = registry.resolve('generation', binding={'model_id': model['id'], 'revision': model['revision']}, secret=False)
        return {'binding': public_model_binding(provider, model['model_name']), 'registry_binding': resolved['binding']}
    except RegistryError:
        raise RepositoryError('model_configuration_unavailable') from None
