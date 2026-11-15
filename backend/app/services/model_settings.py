"""统一配置管理的确定性入口；不会测试连接或自动调用模型。"""

from bilinote_runtime.model_registry import ModelRegistry, RegistryError
from bilinote_runtime.profile import is_desktop


def registry():
    if not is_desktop():
        raise RegistryError('project_only')
    return ModelRegistry()


def update_capabilities(model_id, capabilities, *, reset_fields=(), reset_all=False):
    # 覆盖是部分运行参数；未知模型无需先补齐全部真实能力。
    return registry().update_capabilities(model_id, capabilities, reset_fields=reset_fields, reset_all=reset_all)
