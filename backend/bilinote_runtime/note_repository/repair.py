"""对原已发布修订逐项补图；已保存图片不重做，不调用下载／转写／模型。"""

from contextlib import closing
from copy import deepcopy
from pathlib import Path

from .contracts import RepositoryError, canonical, digest, internal_identity
from .media import media_inventory
from .stages import StageLedger


def prepare_repair(binding, screenshotter, checkpoint=lambda: None, duration_reader=None):
    from app.services.screenshot_timeline import timestamp_failure, UNREPAIRABLE_TIMES
    repository = binding.repository
    run = repository.run(binding.run_id)
    note = repository.get(run["note_id"])
    if note["head"] != run["revision_id"] or run["state"] != "succeeded":
        raise RepositoryError("revision_changed")
    original = next(row for row in note["revisions"] if row["id"] == note["head"])
    payload = deepcopy(original["payload"])
    items = payload["completion"].get("items", [])
    missing = [item for item in items if not item.get("url")]
    if not missing:
        return None
    ledger = StageLedger(binding)
    media = ledger.read("media")
    video = media.get("video_path") or media.get("audio_meta", {}).get("video_path")
    if not video or not Path(video).is_file():
        raise RepositoryError("repair_media_missing")
    if duration_reader is None:
        from app.utils.video_helper import read_video_duration
        duration_reader = read_video_duration
    from app.services.media_health import MediaEnvironmentError
    try:
        duration = duration_reader(video)
    except MediaEnvironmentError:
        raise
    except Exception:
        duration = None
    resources = set(original["resources"])
    output = binding.workspace / "repair-images"
    output.mkdir(parents=True, exist_ok=True)
    for item in missing:
        checkpoint()
        stage = internal_identity("repair", digest([original["id"], item["id"]]))
        saved = ledger._record(stage)
        if saved is not None:
            resource_id = saved["resource_id"]
            with closing(repository.database.connect()) as connection:
                repository.resources.require(connection, resource_id)
        else:
            failure = timestamp_failure(item.get("timestamp"), duration)
            if failure:
                item["reason"] = failure
                continue
            try:
                image = Path(screenshotter(str(video), str(output), item["timestamp"], item["index"]))
            except Exception:
                # 仅截图本身可按原补图规则有限重做，完整性／保存失败不能吞成业务缺图。
                item["reason"] = "screenshot_not_ready"
                continue
            from .paths import safe_path
            try:
                relative = image.absolute().relative_to(output)
            except ValueError:
                raise RepositoryError("path_denied") from None
            safe_path(output, *relative.parts)
            if not image.is_file() or image.stat().st_size == 0:
                raise RepositoryError("screenshot_not_ready")
            with image.open("rb") as stream:
                resource = repository.resources.put(stream, mime="image/jpeg", owner=("run", binding.run_id))
            resource_id = resource["id"]
            repository.save_stage(binding.run_id, stage, {"resource_id": resource_id}, resources=[resource_id])
        url = "/api/note-repository/resources/" + resource_id
        payload["markdown"] = payload["markdown"].replace(item["token"], "![](" + url + ")", 1)
        item.update(url=url, resource_id=resource_id, reason=None)
        item.pop("error_kind", None)
        resources.add(resource_id)
    failed = sum(not item.get("url") for item in items)
    retryable = any(not item.get("url") and item.get("reason") not in UNREPAIRABLE_TIMES for item in items)
    payload["completion"].update(status="partial" if failed else "complete", total=len(items), failed=failed, succeeded=len(items) - failed)
    with closing(repository.database.connect()) as connection:
        payload["source"]["media"] = media_inventory(connection, binding.run_id, run["request"], payload["completion"])
    if canonical(payload) == canonical(original["payload"]):
        return {"failed": failed, "unchanged": True, "retryable": retryable}
    return {"payload": payload, "resources": sorted(resources), "base_revision": original["id"], "failed": failed,
            "operation_id": internal_identity("repair-publish", digest([original["id"], payload])), "retryable": retryable}
