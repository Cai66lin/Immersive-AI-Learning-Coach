"""只允许当前桌面侧车会话协调退出；凭据仅在内存和子进程环境中。"""
import os
import secrets
import asyncio

from fastapi import HTTPException
from app.services import task_queue

_bridge = None
_loop = None


def register_project_bridge(bridge, loop):
    global _bridge, _loop
    _bridge, _loop = bridge, loop


def coordinate_exit(action, attempt, session):
    expected = os.getenv("BILINOTE_DESKTOP_SESSION", "")
    if not expected or not session or not secrets.compare_digest(expected.encode("utf-8"), session.encode("utf-8")):
        raise HTTPException(status_code=403, detail="桌面会话已变化，请返回应用重试。")
    if action not in ("prepare", "cancel") or not isinstance(attempt, int) or attempt <= 0:
        raise HTTPException(status_code=400, detail="退出协调参数无效")
    if not task_queue.set_exit_gate(attempt, action == "prepare"):
        raise HTTPException(status_code=409, detail="本次退出已失效，请重新关闭窗口。")
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        from app.services.note_repository import get_runtime
        get_runtime(required=True).gate(action == "prepare")
    from bilinote_runtime.profile import is_desktop
    if is_desktop():
        from app.services.task_trash import service as trash_module
        if trash_module._service is not None:
            trash_module._service.closing(action == 'prepare')
        if _bridge is None or _loop is None:
            raise HTTPException(status_code=409, detail='学习服务尚未就绪，请检查服务状态。')
        _bridge.exit_attempt = attempt
        _bridge.closing = action == 'prepare'
        service = getattr(_bridge, 'transcript_service', None)
        if service is not None:
            service.closing = action == 'prepare'
        if action == 'prepare':
            future = asyncio.run_coroutine_threadsafe(_bridge.pause_busy(attempt), _loop)
            try:
                future.result(timeout=1.5)
            except Exception:
                future.cancel()
                raise HTTPException(status_code=409, detail='Agent暂停请求尚未确认，未按保存成功退出') from None
    return {"attempt": attempt, "preparing": action == "prepare"}
