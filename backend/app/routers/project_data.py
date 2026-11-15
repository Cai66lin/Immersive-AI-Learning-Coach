"""人工白名单导入及已选笔记冻结，不接受本机任意文件路径。"""

from fastapi import APIRouter, HTTPException, Request
import os
import secrets
from pydantic import BaseModel, StrictBool
from app.services.project_data import inbox, freeze_sources
from app.utils.response import ResponseWrapper as R
from bilinote_runtime.snapshots import SnapshotError

router = APIRouter(prefix='/project-data')


class StageRequest(BaseModel):
    snapshot: dict
    confirm_import: bool


class SourceRequest(BaseModel):
    notes: list[dict]
    confirm_scope: bool


class HistoryPackageRequest(BaseModel):
    package_id: str
    manifest_hash: str


class HistoryModelRequest(BaseModel):
    task_id: str
    generation: int
    model_id: str
    confirm_equivalent: bool


class HistoryActivateRequest(HistoryPackageRequest):
    confirm_image_gaps: StrictBool = False


@router.get('/history-packages')
def history_packages():
    from app.services.project_data import history_packages as list_packages
    try:
        return R.success({'packages': list_packages()})
    except Exception as error:
        raise failure(error) from None


@router.post('/history-packages/activate')
def history_activate(value: HistoryActivateRequest):
    from app.services.project_data import activate_history
    try:
        return R.success(activate_history(value.package_id, value.manifest_hash, value.confirm_image_gaps))
    except Exception as error:
        raise failure(error) from None


@router.post('/history-packages/saved')
def history_saved(value: HistoryPackageRequest):
    from app.services.project_data import confirm_history
    try:
        return R.success(confirm_history(value.package_id, value.manifest_hash))
    except Exception as error:
        raise failure(error) from None


@router.post('/history-packages/model')
def history_model(value: HistoryModelRequest):
    from app.services.project_data import bind_history
    try:
        return R.success(bind_history(value.task_id, value.generation, value.model_id, value.confirm_equivalent))
    except Exception as error:
        raise failure(error) from None


def failure(error):
    from bilinote_runtime.note_repository.contracts import RepositoryError
    category = error.code if isinstance(error, RepositoryError) else str(error) if isinstance(error, SnapshotError) else 'project_data_failed'
    return HTTPException(409, detail=category)


@router.post('/stage')
def stage(value: StageRequest):
    try:
        if value.confirm_import is not True:
            raise SnapshotError('import_confirmation_required')
        return R.success(inbox().stage(value.snapshot))
    except Exception as error:
        raise failure(error) from None


@router.post('/imports/{identifier}/activate')
def activate(identifier: str):
    try:
        return R.success(inbox().activate(identifier))
    except Exception as error:
        raise failure(error) from None


@router.post('/sources')
def sources(value: SourceRequest):
    try:
        if value.confirm_scope is not True:
            raise SnapshotError('source_confirmation_required')
        return R.success({'items': freeze_sources(value.notes)})
    except Exception as error:
        raise failure(error) from None


@router.post('/close-ready')
async def close_ready(request: Request):
    expected = os.getenv('BILINOTE_DESKTOP_SESSION', '')
    supplied = request.headers.get('X-BiliNote-Desktop-Session', '')
    if not expected or not supplied or not secrets.compare_digest(expected.encode(), supplied.encode()):
        raise HTTPException(403, '非当前项目桌面会话')
    bridge = request.app.state.bridge
    value = await request.json()
    if not bridge.closing or bridge.exit_attempt != value.get('attempt') or not await bridge.idle():
        raise HTTPException(409, '学习服务仍在收尾，尚未确认保存退出')
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        from app.services.note_repository import get_runtime
        try:
            get_runtime(required=True).seal()
        except Exception:
            raise HTTPException(409, '统一笔记仓库仍在保存，尚未确认退出') from None
    return R.success({'ready': True, 'attempt': bridge.exit_attempt})
