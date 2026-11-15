"""回收协议只校验结构、身份与引用，不执行存档中的内容。"""
import json
import re

RETENTION_SECONDS = 30 * 86400
QUOTA_BYTES = 5 * 1024 ** 3


class TrashError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", value):
        raise TrashError("identifier_invalid")
    return value


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise TrashError("snapshot_invalid") from None


def validate_references(value):
    if not isinstance(value, dict) or not isinstance(value.get("complete"), bool):
        raise TrashError("references_invalid")
    if not isinstance(value.get("revision"), str) or not isinstance(value.get("tasks"), list):
        raise TrashError("references_invalid")
    seen = set()
    rows = []
    for row in value["tasks"]:
        if not isinstance(row, dict):
            raise TrashError("references_invalid")
        task_id = identifier(row.get("id"))
        if task_id in seen:
            raise TrashError("references_invalid")
        seen.add(task_id)
        for name in ("images", "video_ids"):
            if not isinstance(row.get(name, []), list) or any(not isinstance(item, str) for item in row.get(name, [])):
                raise TrashError("references_invalid")
        rows.append({"id": task_id, "images": row.get("images", []), "video_ids": row.get("video_ids", [])})
    return {"complete": value["complete"], "revision": value["revision"], "tasks": rows}


def validate_snapshot(value):
    if not isinstance(value, dict) or set(value) - {"operation_id", "task", "context", "reading", "chat", "references", "mode"}:
        raise TrashError("snapshot_invalid")
    operation_id = identifier(value.get("operation_id"))
    task = value.get("task")
    if not isinstance(task, dict):
        raise TrashError("snapshot_invalid")
    task_id = identifier(task.get("id"))
    generation = task.get("generation")
    if generation is not None and (type(generation) is not int or generation < 0):
        raise TrashError("generation_invalid")
    if not isinstance(task.get("markdown"), (str, list)):
        raise TrashError("snapshot_invalid")
    context, reading, chat = value.get("context"), value.get("reading"), value.get("chat")
    if not isinstance(context, dict) or not isinstance(reading, list) or not isinstance(chat, dict):
        raise TrashError("snapshot_invalid")
    if not isinstance(chat.get("messages"), list) or not isinstance(chat.get("draft", ""), str):
        raise TrashError("snapshot_invalid")
    for row in reading:
        try:
            key = json.loads(row["key"])
            if not isinstance(key, list) or len(key) != 3 or key[0] != task_id or not isinstance(row["value"], dict):
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise TrashError("reading_invalid") from None
    mode = value.get("mode", "trash")
    if mode not in ("trash", "permanent"):
        raise TrashError("mode_invalid")
    refs = validate_references(value.get("references"))
    if not any(row["id"] == task_id for row in refs["tasks"]):
        raise TrashError("references_missing_target")
    snapshot = {"operation_id": operation_id, "task": task, "context": context,
                "reading": reading, "chat": chat, "mode": mode}
    canonical(snapshot)
    return snapshot, refs
