"""同一进程的图与HTTP扩展共享基础能力，不各自缓存一份模型配置。"""

from pathlib import Path
from threading import RLock
from bilinote_runtime.profile import is_desktop, is_project, runtime_paths, runtime_component

from .model import Model
from .observation import Observer
from .retrieval import E5Embedding, Retrieval
from .runtime import Services
from .settings import Settings
from .mcp_tools import MCPFiles


_instances = {}
_lock = RLock()


def get_services(data: Path, batch: Path, project=False, *, production=False, injected=None) -> Services:
    data.resolve().relative_to(batch.resolve())
    if production:
        paths = runtime_paths()
        if (project or not is_desktop() or is_project() or
                data.resolve() != paths.agent.resolve() or batch.resolve() != paths.root.resolve()):
            raise ValueError('安装实例身份或资料根不符')
    if not project and not production:
        if (injected is None or injected.settings.model_config()['mode'] != 'mock'
                or injected.settings.status().get('tracing_enabled') is not False):
            raise ValueError('隔离调试必须显式注入模拟能力')
        return injected
    if injected is not None:
        raise ValueError('桌面实例使用统一配置')
    key = str(data.resolve())
    with _lock:
        if key not in _instances:
            from bilinote_runtime.model_registry import ModelRegistry
            from .project_sources import ProjectCatalogue
            settings = Settings(data / 'settings', batch,
                registry=ModelRegistry(batch / 'settings' / 'models', readonly=True))
            catalogue = ProjectCatalogue(batch / 'sources')
            retrieval = Retrieval(data / 'index', catalogue,
                E5Embedding(runtime_component('e5') if production else
                    Path(r'D:\software\BiliNoteLearningAgent\models\multilingual-e5-small'),
                    cache_dir=batch / 'cache' / 'fastembed'))
            _instances[key] = Services(catalogue, settings, retrieval, Model(settings), Observer(settings),
                                      mcp=MCPFiles(data / 'note-workspaces', settings.mcp_config()))
        return _instances[key]
