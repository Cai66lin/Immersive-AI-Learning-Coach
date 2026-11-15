"""长交换请求只提交明确动作；进度和最终结果从持久操作ID核对。"""

import asyncio

from fastapi import APIRouter, Request
from pydantic import StrictBool, StrictStr

from bilinote_runtime.note_repository.contracts import RepositoryError
from bilinote_runtime.note_repository.http import Contract, RepositoryRoute, PinnedFileResponse, runtime_for, writable_runtime


router = APIRouter(prefix="/note-transfer", route_class=RepositoryRoute)


class Export(Contract):
    operation_id: StrictStr
    note_ids: list[StrictStr] | None = None
    profile: StrictStr = "complete"


class Import(Contract):
    operation_id: StrictStr


class Publish(Contract):
    confirmed: StrictBool
    decisions: dict[str, StrictStr] = {}
    confirmation_token: StrictStr | None = None


class Cleanup(Contract):
    confirmed: StrictBool


@router.get("/operations")
def operations(request: Request):
    return {"operations": runtime_for(request).operations.list()}


@router.get("/operations/{operation_id}")
def operation(operation_id: str, request: Request):
    return runtime_for(request).operations.get(operation_id)


@router.post("/exports", status_code=202)
def export(body: Export, request: Request):
    return writable_runtime(request).create_export(operation_id=body.operation_id, note_ids=body.note_ids, profile=body.profile)


@router.post("/imports", status_code=201)
def create_import(body: Import, request: Request):
    return writable_runtime(request).create_import(body.operation_id)


@router.put("/imports/{operation_id}/archive")
async def upload(operation_id: str, request: Request):
    runtime = writable_runtime(request)
    pipe, future = runtime.upload(operation_id)
    try:
        async for chunk in request.stream():
            if chunk:
                await asyncio.to_thread(pipe.write, chunk)
        await asyncio.to_thread(pipe.end)
        # 只等待上传文件落盘；预检和发布必须由后续独立明确动作发起。
        return await asyncio.shield(asyncio.wrap_future(future))
    except BaseException:
        pipe.abort()
        raise


@router.post("/imports/{operation_id}/validate", status_code=202)
def validate(operation_id: str, request: Request):
    return writable_runtime(request).validate(operation_id)


@router.post("/imports/{operation_id}/publish", status_code=202)
def publish(operation_id: str, body: Publish, request: Request):
    if body.confirmed is not True:
        raise RepositoryError("confirmation_required")
    return writable_runtime(request).publish(operation_id, decisions=body.decisions, confirmation_token=body.confirmation_token)


@router.post("/operations/{operation_id}/cancel")
def cancel(operation_id: str, request: Request):
    # 收尾门已关闭时仍可取消尚未发布的资料操作。
    return runtime_for(request).cancel(operation_id)


@router.get("/exports/{operation_id}/archive")
def download(operation_id: str, request: Request):
    archives = runtime_for(request).archives
    path = archives.pin_read(operation_id)
    return PinnedFileResponse(path, media_type="application/zip", filename="bilinote-notes-" + operation_id + ".zip",
                              release=lambda: archives.release_read(operation_id))


@router.post("/operations/{operation_id}/cleanup")
def cleanup(operation_id: str, body: Cleanup, request: Request):
    if body.confirmed is not True:
        raise RepositoryError("confirmation_required")
    runtime = writable_runtime(request)
    if operation_id in runtime.pipes or (operation_id in runtime.tasks and not runtime.tasks[operation_id][1].done()):
        raise RepositoryError("operation_busy")
    return runtime.archives.cleanup(operation_id)
