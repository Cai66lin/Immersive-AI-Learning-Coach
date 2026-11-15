

from app.db.model_dao import insert_model, get_all_models, get_model_by_provider_and_name, delete_model
from app.db.provider_dao import get_enabled_providers
from app.enmus.exception import ProviderErrorEnum
from app.exceptions.provider import ProviderError
from app.gpt.gpt_factory import GPTFactory
from app.gpt.provider.OpenAI_compatible_provider import OpenAICompatibleProvider
from app.models.model_config import ModelConfig
from app.services.provider import ProviderService
from app.utils.logger import get_logger

logger=get_logger(__name__)
class ModelService:

    @staticmethod
    def _build_model_config(provider: dict) -> ModelConfig:
        return ModelConfig(
            api_key=provider["api_key"],
            base_url=provider["base_url"],
            provider=provider["name"],
            model_name='',
            name=provider["name"],
        )

    @staticmethod
    def get_model_list(provider_id: int, verbose: bool = False):
        provider = ProviderService.get_provider_by_id(provider_id)
        if not provider:
            return []

        try:
            config = ModelService._build_model_config(provider)
            gpt = GPTFactory().from_config(config)
            models = gpt.list_models()
            if verbose:
                print(f"[{provider['name']}] 模型列表: {models}")
            return models
        except Exception as e:
            print(f"[{provider['name']}] 获取模型失败: {e}")
            return []

    @staticmethod
    def get_all_models(verbose: bool = False):
        try:
            raw_models = get_all_models()
            if verbose:
                print(f"所有模型列表: {raw_models}")
            return ModelService._format_models(raw_models)
        except Exception as e:
            print(f"获取所有模型失败: {e}")
            return []
    @staticmethod
    def get_all_models_safe(verbose: bool = False):
        try:
            raw_models = get_all_models()
            if verbose:
                print(f"所有模型列表: {raw_models}")
            return ModelService._format_models(raw_models)
        except Exception as e:
            print(f"获取所有模型失败: {e}")
            return []
    @staticmethod
    def _format_models(raw_models: list) -> list:
        """
        格式化模型列表
        """
        formatted = []
        for model in raw_models:
            formatted.append({
                "id": model.get("id"),
                "provider_id": model.get("provider_id"),
                "model_name": model.get("model_name"),
                "created_at": model.get("created_at", None),  # 如果有created_at字段
            })
        return formatted
    @staticmethod
    def get_enabled_models_by_provider( provider_id: str|int,):
        from app.db.model_dao import get_models_by_provider

        all_models = get_models_by_provider(provider_id)
        enabled_models = all_models
        return enabled_models
    @staticmethod
    def get_all_models_by_id(provider_id: str, verbose: bool = False):
        """明确刷新可选模型；内置参考与远端结果分开，异常只返回固定类别。

        保留SyncPage／列表兼容和参考兜底，但不能把参考清单当成远端发现成功。
        前端在刷新失败时保留原列表；模型有效性仍须实际请求另行验证。
        """
        from app.services.model_fallback import (
            builtin_fallback_models,
            normalize_models,
            as_model_dicts,
        )

        provider = ProviderService.get_provider_by_id(provider_id)
        if not provider:
            logger.warning(f"[{provider_id}] 供应商不存在")
            return {"models": []}

        models: list = []
        error: str | None = None
        source = 'remote'
        try:
            config = ModelService._build_model_config(provider)
            gpt = GPTFactory().from_config(config)
            models = normalize_models(gpt.list_models())
            if verbose:
                print(f"[{provider['name']}] 动态模型列表: {models}")
        except Exception as e:
            error = 'model_list_failed'
            logger.warning('动态模型列表获取失败；未记录供应商错误原文')

        if not models:
            fallback = builtin_fallback_models(provider)
            if fallback:
                source = 'reference'
                logger.info(f"[{provider['name']}] /models 为空，回退内置清单: {fallback}")
                models = as_model_dicts(fallback, owned_by=provider.get("name", ""))

        result = {"models": models, 'source': source,
                  'remote_succeeded': source == 'remote' and error is None}
        if error:
            result['error'] = error
        if source == 'reference':
            result['warning'] = 'reference_only'
        if source == 'remote' and not error:
            logger.info(f"[{provider['name']}] 获取模型成功，共 {len(models)} 个")
        return result
    @staticmethod
    def connect_test(id: str, model: str | None = None) -> bool:
        """兼容服务入口也只使用显式模型的一次工具综合测试。"""
        from app.services.model_management import probe
        return probe({'id': id, 'model': model, 'acknowledged': True},
                     ProviderService.get_provider_by_id)['passed']

    @staticmethod
    def delete_model_by_id( model_id: int) -> bool:
        try:
            delete_model(model_id)
            return True
        except Exception as e:
            print(f"[{model_id}] <UNK>: {e}")
            return False
    @staticmethod
    def add_new_model(provider_id: int, model_name: str) -> bool:
        try:
            # 先查供应商是否存在
            provider = ProviderService.get_provider_by_id(provider_id)
            if not provider:
                print(f"供应商ID {provider_id} 不存在，无法添加模型")
                return False

            # 查询是否已存在同名模型
            existing = get_model_by_provider_and_name(provider_id, model_name)
            if existing:
                print(f"模型 {model_name} 已存在于供应商ID {provider_id} 下，跳过插入")
                return False

            # 插入模型
            insert_model(provider_id=provider_id, model_name=model_name)
            print(f"模型 {model_name} 已成功添加到供应商ID {provider_id}")
            return True
        except Exception as e:
            print(f"添加模型失败: {e}")
            return False

if __name__ == '__main__':
    # 单个 Provider 测试
    print(ModelService.get_model_list(1, verbose=True))

    # 所有 Provider 模型测试
    # print(ModelService.get_all_models(verbose=True))
