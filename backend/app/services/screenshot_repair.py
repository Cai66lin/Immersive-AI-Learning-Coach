"""只修补本生成代次的缺图，绝不创建转写器或调用大模型。"""
import json
import os
from pathlib import Path
from app.services import task_queue
from app.services.media_health import MediaEnvironmentError
from app.services.screenshot_completion import summarize_completion
from app.services.task_files import output_dir, write_json
from app.utils.video_helper import generate_screenshot, read_video_duration
from app.services.screenshot_timeline import timestamp_failure, UNREPAIRABLE_TIMES
from app.services.task_control_state import TaskControlSignal


def execute_screenshot_repair(job):
    task_id, generation = job["task_id"], job["generation"]
    task_queue.control_checkpoint(task_id)
    from bilinote_runtime.note_repository.binding import current_run, storage_enabled
    binding = current_run()
    if storage_enabled() and binding is None:
        current_run(required=True)
    if binding is not None:
        from bilinote_runtime.note_repository.repair import prepare_repair
        from app.services.queue_runtime import context
        prepared = prepare_repair(binding, generate_screenshot, lambda: task_queue.control_checkpoint(task_id))
        if prepared is None:
            return {"state": "succeeded"}
        state = ("queued" if prepared.get("retryable", True) else "failed") if prepared["failed"] else "succeeded"
        if not prepared.get("unchanged"):
            with task_queue.current_guard(task_id) as current:
                if not current:
                    return {"state": "cancelled"}
                queue = context.repository
                binding.repository.publish_repair(binding.run_id, prepared["base_revision"], prepared["payload"],
                    resources=prepared["resources"], operation_id=prepared["operation_id"], connection=queue._transactions.connection)
                queue.finish(job["id"], state)
        return {"state": state, "message": "仍有业务缺图" if prepared["failed"] else "缺图已补齐"}
    result = json.loads((output_dir() / f"{task_id}.json").read_text(encoding="utf-8"))
    if result.get("generation") != generation or not task_queue.is_current(task_id):
        return {"state": "cancelled"}
    completion = result.get("completion") or {}
    source, items = completion.get("source", {}), completion.get("items", [])
    missing = [item for item in items if not item.get("url")]
    if not missing:
        return {"state": "succeeded"}
    video_path = source.get("video_path")
    try:
        if not video_path or not Path(video_path).is_file():
            from app.services.constant import SUPPORT_PLATFORM_MAP
            downloader = SUPPORT_PLATFORM_MAP.get(source.get("platform"))
            if not downloader or not source.get("video_url"):
                raise ValueError("没有可重新取得原片的地址")
            task_queue.set_phase("补图原片下载")
            video_path = downloader.download_video(source["video_url"])
            source["video_path"] = str(video_path)
            # 下载阶段先完整保存来源，暂停后补图无需重新获取原片。
            result["completion"] = summarize_completion(items, source)
            result["result_revision"] = result.get("result_revision", 1) + 1
            if not write_json(task_id, ".json", result):
                return {"state": "cancelled"}
            task_queue.control_checkpoint(task_id)
        image_base = os.getenv("IMAGE_BASE_URL", "/static/screenshots").rstrip("/")
        output = os.getenv("OUT_DIR", "./static/screenshots")
        task_queue.set_phase("缺图修补")
        try:
            duration = read_video_duration(video_path)
        except MediaEnvironmentError:
            raise
        except Exception:
            duration = None
        for item in missing:
            if not task_queue.is_current(task_id):
                return {"state": "cancelled"}
            try:
                failure = timestamp_failure(item.get("timestamp"), duration)
                if failure:
                    item["reason"] = failure
                    continue
                path = Path(generate_screenshot(str(video_path), output, item["timestamp"], item["index"]))
                if not path.is_file() or path.stat().st_size == 0:
                    raise ValueError("未生成有效截图")
                url = f"{image_base}/{path.name}"
                result["markdown"] = result["markdown"].replace(item["token"], f"![]({url})", 1)
                item.update(url=url, reason=None)
                item.pop("error_kind", None)
            except Exception as error:
                item["reason"] = str(error)
                if isinstance(error, MediaEnvironmentError):
                    item["error_kind"] = error.kind
                    break
    except TaskControlSignal:
        raise
    except Exception as error:
        for item in missing:
            if not item.get("url"):
                item["reason"] = str(error)
                if isinstance(error, MediaEnvironmentError):
                    item["error_kind"] = error.kind
    result["completion"] = summarize_completion(items, source)
    result["result_revision"] = result.get("result_revision", 1) + 1
    if not write_json(task_id, ".json", result):
        return {"state": "cancelled"}
    failed = result["completion"]["failed"]
    if failed:
        task_queue.control_checkpoint(task_id)
    retryable = any(not item.get("url") and item.get("reason") not in UNREPAIRABLE_TIMES for item in items)
    return {"state": ("queued" if retryable else "failed") if failed else "succeeded",
            "message": f"仍缺少 {failed} 张图片" if failed else "缺图已补齐"}
