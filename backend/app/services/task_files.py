"""按生成代次原子写入结果，旧回调不能复活已删除任务。"""
import json
import os
import uuid
from pathlib import Path
from app.services import task_queue
from bilinote_runtime.note_repository.binding import current_run, storage_enabled
from bilinote_runtime.note_repository.contracts import RepositoryError


def output_dir():
    binding = current_run()
    if binding is not None:
        return binding.workspace
    if storage_enabled():
        current_run(required=True)
    return Path(os.getenv("NOTE_OUTPUT_DIR", "note_results"))


def write_json(task_id, suffix, data):
    binding = current_run()
    if binding is not None:
        from app.services.queue_runtime import context
        run = binding.repository.run(binding.run_id)
        if run["note_id"] != task_id:
            raise RepositoryError("run_identity_mismatch")
        if suffix == ".json":
            from bilinote_runtime.note_repository.results import generated_revision
            payload, resources = generated_revision(binding, data)
            with task_queue.current_guard(task_id) as current:
                if not current:
                    return False
                queue = context.repository
                connection = queue._transactions.connection
                binding.repository.publish(binding.run_id, payload, resources=resources, connection=connection)
                queue.finish(context.job["id"], "succeeded")
            return True
        if suffix == ".status.json":
            if run["state"] not in ("succeeded", "cancelled"):
                state = {"FAILED": "failed", "CANCELLED": "cancelled", "PAUSED": "paused"}.get(data["status"], run["state"])
                binding.repository.set_run_state(binding.run_id, state, phase=data["status"])
            return True
    elif storage_enabled():
        current_run(required=True)
    target = output_dir() / f"{task_id}{suffix}"
    with task_queue.current_guard(task_id) as current:
        if not current:
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    return True


def update_status(task_id, status, message=None):
    if not task_id:
        return False
    data = {"status": getattr(status, "value", status)}
    generation = task_queue.current_generation(task_id)
    if generation is not None:
        data["generation"] = generation
    if message:
        data["message"] = str(message)
    return write_json(task_id, ".status.json", data)


def write_cache(task_id, path, content, **kwargs):
    """缓存也校验代次，旧生成不能改写同任务的新转写或总结缓存。"""
    binding = current_run()
    if binding is not None:
        from bilinote_runtime.note_repository.paths import safe_path
        try:
            relative = Path(path).absolute().relative_to(binding.workspace)
        except ValueError:
            raise RepositoryError("path_denied") from None
        path = safe_path(binding.workspace, *relative.parts)
        path.parent.mkdir(parents=True, exist_ok=True)
    elif storage_enabled():
        current_run(required=True)
    with task_queue.current_guard(task_id) as current:
        if current:
            Path(path).write_text(content, encoding="utf-8")
