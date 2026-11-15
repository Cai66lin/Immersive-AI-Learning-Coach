"""统一图的唯一Agent Server入口；必须先在获批隔离数据目录启动。"""

import os
from importlib import import_module
from pathlib import Path
import sys
from bilinote_runtime.profile import is_project, is_desktop, bootstrap, runtime_paths, checked_path


PROJECT = Path(__file__).resolve().parent.parent
PROJECT_MODE = is_project()
DESKTOP_MODE = is_desktop()
if DESKTOP_MODE:
    bootstrap(change_cwd=False)
    BATCH = runtime_paths().root
    INSTANCE = 'development' if PROJECT_MODE else 'production'
    DATA = runtime_paths().agent
else:
    if not os.environ.get('BILINOTE_AGENT_ROOT') or not os.environ.get('BILINOTE_AGENT_FACTORY'):
        raise RuntimeError('隔离调试须显式提供资料根和模拟能力工厂')
    BATCH = checked_path(Path(os.environ['BILINOTE_AGENT_ROOT']))
    if (BATCH.is_relative_to(PROJECT / '.local-data')
            or BATCH.is_relative_to(Path(r'D:\software\BiliNote'))):
        raise RuntimeError('隔离调试目录不能使用正式资料')
    INSTANCE = 'debug'
    DATA = checked_path(BATCH, 'learning-agent')
if Path.cwd().resolve() != DATA.resolve():
    raise RuntimeError('请先在本批对应隔离数据目录启动Agent Server')

sys.path.insert(0, str(Path(__file__).resolve().parent / 'app' / 'services' / 'learning'))

from agent.graph import build_graph
from agent.instance import get_services
from agent.server import create_app


injected = None
if not DESKTOP_MODE:
    module, factory = os.environ['BILINOTE_AGENT_FACTORY'].rsplit(':', 1)
    injected = getattr(import_module(module), factory)(DATA, BATCH)
services = get_services(DATA, BATCH, project=PROJECT_MODE,
                        production=DESKTOP_MODE and not PROJECT_MODE, injected=injected)
# 业务用真实等待、有限纠正与无进展判定停止，不以框架默认25步截断整组准备。
graph = build_graph(services).with_config({'recursion_limit': 2147483647})
app = create_app(services, INSTANCE)
