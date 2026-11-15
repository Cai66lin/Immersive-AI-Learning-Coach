"""按固定名称只读复用旧版纯能力，不导入完整后端或旧教学服务。"""

import importlib
from pathlib import Path
import sys
import types


def shared_module(name: str):
    if name not in ('credential_store', 'model_capabilities', 'model_protocol'):
        raise ValueError('非允许的共享基础模块')
    package = '_bilinote_learning_shared'
    if package not in sys.modules:
        module = types.ModuleType(package)
        module.__path__ = [str(Path(__file__).resolve().parents[1])]
        sys.modules[package] = module
    return importlib.import_module(f'{package}.{name}')
