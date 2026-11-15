"""持久化生成／补图调度入口，索引保留独立串行执行。"""
import os
import threading
from concurrent.futures import ThreadPoolExecutor, Future
from contextlib import contextmanager
from pathlib import Path
from app.services.media_health import get_media_health
from app.services.task_queue_repository import QueueRepository
from app.services.queue_runtime import QueueRuntime, context
from app.services.queue_lock import QueueLock
from app.services.runtime_activity import activity_guard

_runtime = None
_index_pool: ThreadPoolExecutor | None = None
_lock = threading.RLock()


def initialize(generation_runner, repair_runner, path=None):
    global _runtime
    with _lock:
        if _runtime is not None:
            return []
        from app.utils.path_helper import get_data_dir
        from bilinote_runtime.note_repository.binding import storage_enabled
        canonical = None
        if storage_enabled():
            from app.services.note_repository import get_runtime
            canonical = get_runtime(required=True).repository
        queue_path = canonical.database.path if canonical is not None else Path(path or Path(get_data_dir()) / "task_queue.sqlite3")
        ownership = QueueLock(str(queue_path) + ".lock")
        repository = QueueRepository(queue_path, note_repository=canonical)
        from app.services.task_files import output_dir
        if canonical is None:
            repository.recover_saved_results(output_dir())
        interrupted = repository.recover_interrupted()
        try:
            workers = int(os.getenv("TASK_MAX_WORKERS", "4") or 4)
        except ValueError:
            workers = 4
        _runtime = QueueRuntime(repository, {"generate": generation_runner, "repair": repair_runner},
                                get_media_health(), workers, on_success=_after_generation_success)
        _runtime.ownership = ownership
        from bilinote_runtime.profile import is_desktop
        if is_desktop():
            # 项目每次启动都等待用户显式继续，不恢复旧队列的运行意图。
            repository.set_manual_pause(True)
        _runtime.start()
        return interrupted


def get_repository():
    if _runtime is None:
        raise RuntimeError("生成队列尚未初始化，请稍后提交")
    return _runtime.repository


def set_exit_gate(attempt, preparing):
    if _runtime is None:
        raise RuntimeError("生成队列尚未就绪，请稍后重试。")
    return _runtime.exit_gate(attempt, preparing)


def submit_generation(task_id, payload):
    from app.services.transcriber_config_manager import TranscriberConfigManager
    payload = {**payload, "_transcriber_config": TranscriberConfigManager().get_config()}
    if getattr(get_repository(), 'note_repository', None) is not None:
        from bilinote_runtime.note_repository.resume import freeze_model_runtime
        frozen = freeze_model_runtime(payload)
        payload.update(_model_runtime=frozen, provider_id=frozen['provider_id'], model_name=frozen['model_name'])
    row = get_repository().enqueue_generation(task_id, payload)
    _runtime.notify()
    return row


def submit_repair(task_id, generation, payload, manual=False):
    row = get_repository().enqueue_repair(task_id, generation, payload, manual=manual)
    _runtime.notify()
    return row


def task_snapshot(task_id):
    return _runtime.repository.task_snapshot(task_id) if _runtime else None


def _after_generation_success(job):
    """当前代生成或受管补图提交后，让原索引服务核对当前修订。"""
    if job["kind"] not in ("generate", "repair"):
        return
    if job["kind"] == "repair" and getattr(get_repository(), "note_repository", None) is None:
        return
    snapshot = task_snapshot(job["task_id"])
    if (snapshot and not snapshot["cancelled"] and snapshot["state"] == "succeeded"
            and snapshot["generation"] == job["generation"]):
        from app.services.chat_index_service import get_chat_index_service
        get_chat_index_service().request(job["task_id"])


def queue_snapshot():
    return {"ready": _runtime is not None, **(_runtime.repository.queue_snapshot() if _runtime else {
        "paused": True, "reason": {"kind": "checking", "message": "等待队列初始化"}, "counts": {},
    })}


def cancel_task(task_id, generation=None):
    result = get_repository().control_task(task_id, "cancel", generation)
    _runtime.notify()
    if result["status"] == "failed":
        raise ValueError(result["message"])
    return result


def control_task(task_id, action, generation=None):
    result = get_repository().control_task(task_id, action, generation)
    _runtime.notify()
    return {**result, "queue": task_snapshot(task_id)}


def control_queue(paused):
    get_repository().set_manual_pause(paused)
    _runtime.notify()
    return queue_snapshot()


def control_checkpoint(task_id=None):
    """在阶段边界退出执行，不阻塞线程等待继续。"""
    from app.services.task_control_state import TaskPaused, TaskCancelled, TaskInterrupted
    job, repository = getattr(context, "job", None), getattr(context, "repository", None)
    if not job or not repository or (task_id is not None and task_id != job["task_id"]):
        return
    snapshot = repository.task_snapshot(job["task_id"])
    if not snapshot or snapshot["cancelled"] or snapshot["generation"] != job["generation"]:
        raise TaskCancelled("任务已取消或生成代次已失效")
    if getattr(repository, "note_repository", None) is not None:
        run = repository.canonical_run(job["task_id"], job["generation"])
        if run is None or run["state"] == "cancelled":
            raise TaskCancelled("笔记运行已取消，未进入下一阶段")
        if run["uncertain"]:
            raise TaskPaused("调用费用及结果不确定，未重新发送请求")
        if run["state"] == "pausing":
            raise TaskPaused("笔记正在安全暂停或回收，当前阶段已保存")
    if getattr(getattr(context, "runtime", None), "_stopped", False):
        raise TaskInterrupted("后端正在退出，已保存完整阶段；重启后请手动继续")
    if snapshot["paused"]:
        raise TaskPaused("；".join(reason["message"] for reason in snapshot["pause_reasons"]))


def set_phase(phase):
    """阶段提示只属于当前执行上下文，不包含正文或凭据。"""
    job, repository = getattr(context, "job", None), getattr(context, "repository", None)
    if job and repository:
        repository.set_phase(job["id"], phase)


def original_transcriber_config():
    job = getattr(context, "job", None)
    return (job or {}).get("payload", {}).get("_transcriber_config")


def generation_cache_key(task_id):
    generation = current_generation(task_id)
    if generation is None:
        return task_id
    import hashlib
    return f"{hashlib.sha256(task_id.encode('utf-8')).hexdigest()}_g{generation}"


def current_generation(task_id=None):
    job = getattr(context, "job", None)
    return job["generation"] if job and (task_id is None or job["task_id"] == task_id) else None


@contextmanager
def current_guard(task_id):
    job = getattr(context, "job", None)
    repository = getattr(context, "repository", None)
    if not job or job["task_id"] != task_id or repository is None:
        yield True
        return
    with repository.current_guard(task_id, job["generation"]) as current:
        yield current


def is_current(task_id):
    job = getattr(context, "job", None)
    repository = getattr(context, "repository", None)
    return not job or job["task_id"] != task_id or repository.is_current(task_id, job["generation"])


def shutdown():
    global _runtime, _index_pool
    with _lock:
        runtime, _runtime = _runtime, None
    if runtime:
        runtime.close()
        if getattr(runtime.repository, 'note_repository', None) is not None:
            with _lock:
                pool, _index_pool = _index_pool, None
            if pool is not None:
                pool.shutdown(wait=True)


@activity_guard("自动索引")
def _execute_index(fn, args, kwargs):
    return fn(*args, **kwargs)


def submit_index(fn, *args, **kwargs) -> Future:
    """把向量索引任务交给独立单线程队列（串行），不占用生成 worker。"""
    global _index_pool
    if _index_pool is None:
        with _lock:
            if _index_pool is None:
                _index_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="index-worker")
    return _index_pool.submit(_execute_index, fn, args, kwargs)
