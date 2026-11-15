"""项目限定回收协议；不接受服务器目录或任意文件删除参数。"""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.services.task_trash.contracts import TrashError
from app.services.task_trash.service import get_service
from app.utils.response import ResponseWrapper as R

router = APIRouter(prefix="/task-trash")


class ReferencesRequest(BaseModel):
    references: dict


def call(action):
    try:
        return R.success(action(get_service()))
    except TrashError as error:
        raise HTTPException(409, detail=error.code) from None
    except Exception:
        raise HTTPException(409, detail="trash_operation_unconfirmed") from None


@router.get("")
def listing():
    return call(lambda service: service.list())


@router.post("/archive")
def archive(value: dict):
    return call(lambda service: service.archive(value))


@router.post("/maintain")
def maintain(value: ReferencesRequest):
    return call(lambda service: service.tick(value.references))


@router.post("/{operation_id}/settle")
def settle(operation_id: str, value: ReferencesRequest):
    return call(lambda service: service.settle(operation_id, value.references))


@router.post("/{operation_id}/removed")
def removed(operation_id: str, value: ReferencesRequest):
    return call(lambda service: service.remove_committed(operation_id, value.references))


@router.post("/{operation_id}/restore")
def restore(operation_id: str):
    return call(lambda service: service.restore(operation_id))


@router.post("/{operation_id}/restored")
def restored(operation_id: str):
    return call(lambda service: service.restore_committed(operation_id))


@router.post("/{operation_id}/purge")
def purge(operation_id: str, value: ReferencesRequest):
    return call(lambda service: service.purge(operation_id, value.references))


@router.post("/{operation_id}/permanent")
def permanent(operation_id: str, value: dict):
    return call(lambda service: service.permanent_capacity(operation_id, value))


@router.post("/{operation_id}/cancel-capacity")
def cancel_capacity(operation_id: str):
    return call(lambda service: service.cancel_capacity(operation_id))
