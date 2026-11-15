"""新仓库HTTP的固定错误与实例投影，不导入应用或读取任何运行配置。"""

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool
import anyio

from .contracts import RepositoryError


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PinnedFileResponse(FileResponse):
    """正常、断流及发送异常都释放读取引用，不把浏览器断线当作永久持有。"""
    def __init__(self, *args, release, **kwargs):
        super().__init__(*args, **kwargs)
        self.release = release

    async def __call__(self, scope, receive, send):
        try:
            return await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(self.release)


class RepositoryRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()

        async def handle(request):
            try:
                return await original(request)
            except RepositoryError as error:
                return JSONResponse({"code": error.code, **({'details': error.details} if error.details else {})},
                                    status_code=error.status)
            except RequestValidationError:
                # 不回显错误参数，避免误填的认证信息进入响应或前端日志。
                return JSONResponse({"code": "invalid_request"}, status_code=422)
            except OSError:
                return JSONResponse({"code": "storage_unavailable"}, status_code=503)

        return handle


def runtime_for(request: Request):
    runtime = getattr(request.app.state, "note_repository_runtime", None)
    if runtime is None:
        raise RepositoryError("repository_disabled", 404)
    if runtime.closed:
        raise RepositoryError("repository_closed", 503)
    return runtime


def writable_runtime(request: Request, *, saving=False):
    runtime = runtime_for(request)
    activity = runtime.activity()
    if activity["save_sealed"] or (not saving and not activity["accepting"]):
        raise RepositoryError("repository_closing")
    return runtime
