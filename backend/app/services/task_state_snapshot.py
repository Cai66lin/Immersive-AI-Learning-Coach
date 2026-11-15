"""轻量状态读回：不读取正文，不解析恢复请求，只提供结果文件变化标记。"""
import json
from pathlib import Path


def task_state_snapshot(task_id, queue, directory, *, repository=None):
    from bilinote_runtime.note_repository.binding import storage_enabled
    if repository is not None or storage_enabled():
        if repository is None:
            from app.services.note_repository import get_runtime
            repository = get_runtime(required=True).repository
        from bilinote_runtime.note_repository.contracts import RepositoryError
        try:
            saved = repository.state(task_id)
        except RepositoryError as error:
            if error.code != "note_unavailable":
                raise
            return {"task_id": task_id, "status": "CANCELLED", "message": "笔记不存在或已回收", "queue": queue,
                    "generation": 0, "result_token": None}
        run = saved["run"]
        from bilinote_runtime.note_repository.call_failures import message
        status = {"succeeded": "SUCCESS", "running": "RUNNING", "pausing": "PAUSING", "paused": "PAUSED",
                  "queued": "PAUSED" if queue and queue.get("paused") else "PENDING", "failed": "FAILED",
                  "interrupted": "INTERRUPTED", "cancelled": "CANCELLED"}.get(run["state"] if run else "", "SUCCESS" if saved["head"] else "PAUSED")
        return {"task_id": task_id, "generation": run["generation"] if run else 0, "status": status,
                "uncertain": bool(run and run['uncertain']),
                "message": message(run.get('failure')) if run and run["uncertain"] else "", "queue": queue,
                "result_token": saved["head"], "head_revision_id": saved["head"], "saved": True}
    directory = Path(directory)
    try:
        status_file = json.loads((directory / f"{task_id}.status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status_file = {}
    try:
        info = (directory / f"{task_id}.json").stat()
        token = f"{info.st_mtime_ns}:{info.st_size}"
    except OSError:
        token = None
    status = status_file.get("status", "SUCCESS" if token else "PENDING")
    message = status_file.get("message", "")
    generation = queue["generation"] if queue else status_file.get("generation", 0)
    if queue:
        queue = {**queue}
        repair = queue.get("repair")
        queue["repair"] = {key: repair[key] for key in ("state", "automatic_attempts", "manual", "message")} if repair else None
        if queue["cancelled"]:
            status, message = "CANCELLED", "任务已取消"
        elif queue["state"] == "interrupted":
            status, message = "INTERRUPTED", "上次生成已中断，请手动继续已保存进度"
        elif queue["state"] == "failed":
            status, message = "FAILED", queue.get("message") or "任务失败"
        elif queue["state"] == "queued":
            status = "PAUSED" if queue["paused"] else "PENDING"
            message = "；".join(item["message"] for item in queue.get("pause_reasons", [])) if queue["paused"] else "任务排队中"
        elif queue["state"] == "succeeded":
            status = "SUCCESS"
        elif queue.get("control_state") == "pausing":
            status, message = "PAUSING", "当前阶段结束后安全暂停"
        elif status == "SUCCESS":
            status = "SAVING"
    if status == "SUCCESS" and not token:
        status, message = "FAILED", "已登记完成，但结果文件不存在或不可访问"
    return {"task_id": task_id, "generation": generation, "status": status,
            "message": message, "queue": queue, "result_token": token if status == "SUCCESS" else None}
