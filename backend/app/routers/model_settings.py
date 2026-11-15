"""项目唯一模型来源的公开元数据、能力与各业务选择。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, StrictBool, StrictInt
from app.services.model_settings import registry, update_capabilities
from app.utils.response import ResponseWrapper as R
from bilinote_runtime.model_registry import RegistryError
from bilinote_runtime.model_runtime_policy import RuntimePolicyError


router = APIRouter(prefix='/model-settings')


class Selection(BaseModel):
    business: str
    model_id: int


class CapabilitySettings(BaseModel):
    capabilities: dict
    reset_fields: list[str] = []
    reset_all: StrictBool = False


class RuntimeSettings(BaseModel):
    runtime_defaults: dict


class MetadataRefresh(BaseModel):
    force: StrictBool = False


class LearningRoutes(BaseModel):
    routes: dict[str, StrictInt | None]


@router.get('')
def settings():
    try:
        return R.success(registry().public())
    except RegistryError as error:
        raise HTTPException(409, error.code) from None


@router.post('/selection')
def select(value: Selection):
    try:
        registry().select(value.business, value.model_id)
        return R.success(registry().public())
    except RegistryError as error:
        raise HTTPException(409, error.code) from None


@router.put('/models/{model_id}/capabilities')
def capabilities(model_id: int, value: CapabilitySettings):
    try:
        return R.success(update_capabilities(model_id, value.capabilities,
                         reset_fields=value.reset_fields, reset_all=value.reset_all))
    except (RegistryError, RuntimePolicyError) as error:
        raise HTTPException(409, error.code) from None


@router.put('/runtime-defaults')
def runtime_defaults(value: RuntimeSettings):
    try:
        target = registry()
        target.set_runtime_defaults(value.runtime_defaults)
        return R.success(target.public())
    except (RegistryError, RuntimePolicyError) as error:
        raise HTTPException(409, error.code) from None


@router.get('/models/{model_id}/runtime')
def model_runtime(model_id: int):
    try:
        from app.services.model_capability_metadata import runtime_view
        return R.success(runtime_view(registry(), model_id))
    except (RegistryError, RuntimePolicyError) as error:
        raise HTTPException(409, error.code) from None


@router.post('/models/{model_id}/capability-metadata')
def model_metadata(model_id: int, value: MetadataRefresh):
    try:
        from app.services.model_capability_metadata import refresh_metadata
        return R.success(refresh_metadata(registry(), model_id, force=value.force))
    except (RegistryError, RuntimePolicyError) as error:
        raise HTTPException(409, error.code) from None


@router.put('/learning-routes')
def learning_routes(value: LearningRoutes):
    try:
        registry().set_learning_routes(value.routes)
        return R.success(registry().public())
    except RegistryError as error:
        raise HTTPException(409, error.code) from None
