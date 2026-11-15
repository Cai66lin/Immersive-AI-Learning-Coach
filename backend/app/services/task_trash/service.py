"""项目回收事务：快照先行、同根移动、前端持久确认后才开始保留期。"""
import hashlib
import json
import threading
import time
import shutil
from pathlib import Path
from app.services.runtime_activity import RuntimeBusyError
from .assets import Assets, image_refs
from .contracts import (TrashError, canonical, identifier, validate_snapshot,
                        validate_references, RETENTION_SECONDS, QUOTA_BYTES)
from .repository import TrashRepository


class TrashService:
    def __init__(self, root, queue, activity, now=time.time, clear_index=None):
        self.assets = Assets(root)
        self.repository = TrashRepository(Path(root) / "task-trash")
        self.queue, self.activity, self.now = queue, activity, now
        self.assets.history_assets = getattr(queue, 'history_assets', None)
        self.clear_index = clear_index
        self.quota_bytes = QUOTA_BYTES
        self.free_bytes = lambda: shutil.disk_usage(self.repository.root).free
        self._lock = threading.RLock()
        self._closing = False

    def item(self, operation_id):
        value = self.repository.get(operation_id)
        if value is None:
            raise TrashError("item_missing")
        return value

    def public(self, item):
        # 不在列表返回恢复正文、路径清单、聊天或引用原文。
        has_snapshot = item["snapshot_bytes"] and item["state"] not in ("restored", "purged")
        if item["state"] == "compacting" and not self.repository.snapshot_path(item["id"]).exists():
            has_snapshot = False
        snapshot = self.repository.snapshot(item["id"]) if has_snapshot else {}
        return {key: item[key] for key in ("id", "task_id", "generation", "state", "created_at",
            "archived_at", "expires_at", "error", "removed_bytes", "mode")} | {
            "logical_bytes": item["snapshot_bytes"] + sum(a["bytes"] for a in item["assets"] if a["state"] == "moved"),
            "title": snapshot.get("task", {}).get("audioMeta", {}).get("title", item["task_id"]),
            "group_id": snapshot.get("context", {}).get("group_id"),
            "retained_count": len(item["retained"]), "retained_reasons": sorted({r["reason"] for r in item["retained"]})}

    def list(self):
        with self._lock:
            items = [self.public(item) for item in self.repository.list()]
            return {"items": items, "quota_bytes": self.quota_bytes,
                    "logical_bytes": sum(item["logical_bytes"] for item in items)}

    def references(self, references, excluded):
        references = validate_references(references)
        if not references["complete"]:
            raise TrashError("references_incomplete")
        rows = list(references["tasks"])
        for item in self.repository.list():
            if item["id"] == excluded or item["state"] in ("purged", "restored", "capacity", "compacting"):
                continue
            snapshot = self.repository.snapshot(item["id"])
            task = snapshot["task"]
            # 其他回收快照同样是有效引用；不能只检查当前历史。
            rows.append({"id": task["id"], "images": ["/" + p.removeprefix("backend/") for p in image_refs(snapshot)],
                         "video_ids": [task["audioMeta"]["video_id"]] if task.get("audioMeta", {}).get("video_id") else []})
        return {**references, "tasks": rows}

    def archive(self, value):
        snapshot, refs = validate_snapshot(value)
        digest = hashlib.sha256(canonical(snapshot).encode("utf-8")).hexdigest()
        with self._lock:
            if self._closing:
                raise TrashError("closing")
            if not self.repository.get(snapshot["operation_id"]) and self.free_bytes() < 2 * 1024 ** 3 + len(canonical(snapshot).encode("utf-8")):
                raise TrashError("disk_space")
            # 必须先保存；失败不取消任务、不移动任何文件。
            item = self.repository.create(snapshot, digest, self.now())
            if item["state"] not in ("preparing", "capacity", "waiting"):
                return self.public(item)
            self.repository.update(item["id"], refs=refs)
            return self.settle(item["id"], refs)

    def settle(self, operation_id, references=None):
        with self._lock:
            item = self.item(operation_id)
            if item["state"] not in ("preparing", "waiting", "capacity"):
                return self.public(item)
            refs = validate_references(references if references is not None else item["refs"])
            self.repository.update(operation_id, refs=refs)
            snapshot = self.repository.snapshot(operation_id)
            try:
                # 有写入时不打开结果文件；先登记取消，稍后使用新引用清单收尾。
                activity = self.activity.snapshot()
                if not refs["complete"]:
                    self.queue.hold_for_trash(item["task_id"], item["generation"], operation_id)
                    return self.public(self.repository.update(operation_id, state="waiting", error="references_incomplete"))
                if activity["active"] or activity["refreshing"]:
                    if item["snapshot_bytes"] > self.quota_bytes and item["mode"] != "permanent":
                        return self.public(self.repository.update(operation_id, state="capacity", error="capacity"))
                    self.queue.hold_for_trash(item["task_id"], item["generation"], operation_id)
                    return self.public(self.repository.update(operation_id, state="waiting", error="writers_active"))
                with self.activity.refresh():
                    protected = self.references(refs, operation_id)
                    planned, retained = self.assets.plan(snapshot, protected)
                    # 崩溃后已移动的文件仍在原账本中，不重新猜测归属。
                    previous = {asset["path"]: asset for asset in item["assets"]}
                    for asset in planned:
                        previous.setdefault(asset["path"], asset)
                    assets = list(previous.values())
                    current_bytes = self.list()["logical_bytes"] - self.public(item)["logical_bytes"]
                    required = item["snapshot_bytes"] + sum(a["bytes"] for a in assets)
                    if current_bytes + required > self.quota_bytes and item["mode"] != "permanent":
                        return self.public(self.repository.update(operation_id, state="capacity", error="capacity"))
                    self.queue.hold_for_trash(item["task_id"], item["generation"], operation_id)
                    self.repository.update(operation_id, state="waiting", assets=assets, retained=retained, error="")
                    for asset in assets:
                        if asset["state"] == "moved":
                            continue
                        self.assets.move(self.repository, operation_id, asset)
                        asset["state"] = "moved"
                        self.repository.update(operation_id, assets=assets)
                    item = self.item(operation_id)
                # 正常索引租约在独占移动结束后取得，避免嵌套独占死锁。
                if self.clear_index:
                    self.clear_index(item["task_id"])
                item = self.repository.update(operation_id, state="archive_ready", error="")
                return self.public(item)
            except RuntimeBusyError:
                return self.public(self.repository.update(operation_id, state="waiting", error="writers_active"))
            except Exception as error:
                category = error.code if isinstance(error, TrashError) else "operation_failed"
                return self.public(self.repository.update(operation_id, state="waiting", error=category))

    def remove_committed(self, operation_id, references):
        refs = validate_references(references)
        with self._lock:
            item = self.item(operation_id)
            if not refs["complete"] or any(row["id"] == item["task_id"] for row in refs["tasks"]):
                raise TrashError("removal_unconfirmed")
            if item["state"] in ("archived", "purged"):
                return self.public(item)
            if item["state"] != "archive_ready":
                raise TrashError("state_conflict")
            item = self.repository.update(operation_id, state="archived", archived_at=self.now(),
                                          expires_at=self.now() + RETENTION_SECONDS, refs=refs)
            if item["mode"] == "permanent":
                return self.purge(operation_id, refs)
            return self.public(item)

    def permanent_capacity(self, operation_id, value):
        """仅用户明确确认当前快照后越过容量保留门槛，不改变其他安全门。"""
        snapshot, refs = validate_snapshot(value)
        with self._lock:
            item = self.item(operation_id)
            if item["state"] != "capacity" or snapshot["operation_id"] != operation_id:
                raise TrashError("state_conflict")
            original = self.repository.snapshot(operation_id)
            snapshot["mode"] = original["mode"]
            if canonical(snapshot) != canonical(original):
                raise TrashError("snapshot_changed")
            self.repository.update(operation_id, mode="permanent")
            return self.settle(operation_id, refs)

    def cancel_capacity(self, operation_id):
        with self._lock:
            item = self.item(operation_id)
            if item["state"] != "capacity" or item["assets"]:
                raise TrashError("state_conflict")
            with self.activity.refresh():
                self.queue.restore_from_trash(item["task_id"], operation_id)
                self.repository.update(operation_id, state="restored", error="")
                return self.public(self.repository.compact_payload(operation_id))

    def restore(self, operation_id):
        with self._lock:
            item = self.item(operation_id)
            if item["state"] not in ("archived", "restoring"):
                raise TrashError("state_conflict")
            with self.activity.refresh():
                item = self.repository.update(operation_id, state="restoring")
                assets = item["assets"]
                # 先检查全部碰撞，避免已知冲突下只恢复半套。
                for asset in assets:
                    original = self.assets.path(asset["path"])
                    stored = self.assets.staging(self.repository, operation_id, asset)
                    if original.exists() and (stored.exists() or not self.assets.matches(original, asset)):
                        raise TrashError("file_conflict")
                for asset in assets:
                    self.assets.restore(self.repository, operation_id, asset)
                    asset["state"] = "restored"
                    self.repository.update(operation_id, assets=assets)
            return {**self.public(self.item(operation_id)), "snapshot": self.repository.snapshot(operation_id)}

    def restore_committed(self, operation_id):
        with self._lock:
            item = self.item(operation_id)
            if item["state"] == "restored":
                return self.public(item)
            if item["state"] != "restoring":
                raise TrashError("state_conflict")
            with self.activity.refresh():
                completed = None
                result = self.assets.path("backend/note_results/" + item["task_id"] + ".json")
                if result.exists():
                    data = json.loads(result.read_text(encoding="utf-8"))
                    if data.get("markdown") and data.get("generation") == item["generation"]:
                        completed = item["generation"]
                self.queue.restore_from_trash(item["task_id"], operation_id, completed)
                self.repository.update(operation_id, state="restored", error="")
                return self.public(self.repository.compact_payload(operation_id))

    def purge(self, operation_id, references):
        refs = validate_references(references)
        with self._lock:
            item = self.item(operation_id)
            if item["state"] == "purged":
                return self.public(item)
            if item["state"] == "compacting":
                try:
                    with self.activity.refresh():
                        return self.public(self.finish_purge(item))
                except (OSError, TrashError, RuntimeBusyError):
                    return self.public(self.repository.update(operation_id, error="cleanup_unconfirmed"))
            if item["state"] not in ("archived", "partial", "purging"):
                raise TrashError("state_conflict")
            if any(row["id"] == item["task_id"] for row in refs["tasks"]):
                raise TrashError("task_still_live")
            try:
                with self.activity.refresh():
                    protected, videos = self.assets.protections(self.references(refs, operation_id), item["task_id"])
                    snapshot = self.repository.snapshot(operation_id)
                    video = snapshot["task"].get("audioMeta", {}).get("video_id")
                    assets = item["assets"]
                    retained = item["retained"]
                    # 曾经共享的文件，在最后一项清空时重新核验，不让旧保留变成永久残留。
                    additional, retained_now = self.assets.plan(snapshot, self.references(refs, operation_id))
                    known = {asset["path"] for asset in assets}
                    for asset in additional:
                        if asset["path"] not in known:
                            assets.append(asset)
                    retained = retained_now
                    self.repository.update(operation_id, assets=assets, retained=retained)
                    self.repository.update(operation_id, state="purging", refs=refs)
                    removed = item["removed_bytes"]
                    for asset in assets:
                        if asset["state"] in ("removed", "retained"):
                            continue
                        stored = self.assets.staging(self.repository, operation_id, asset)
                        if asset["path"] in protected or (asset["path"].startswith("backend/data/") and video in videos):
                            self.assets.restore(self.repository, operation_id, asset)
                            retained.append({"path": asset["path"], "reason": "shared_reference"})
                            asset["state"] = "retained"
                        else:
                            if asset["state"] == "planned":
                                self.assets.move(self.repository, operation_id, asset)
                                asset["state"] = "moved"
                                self.repository.update(operation_id, assets=assets)
                            if stored.exists():
                                if not self.assets.matches(stored, asset) or self.assets.fingerprint(stored)["links"] > 1:
                                    raise TrashError("file_changed")
                                stored.unlink()
                            # 删除与日志之间崩溃时仍可核对，不把缺失文件再计作释放。
                                removed += asset["bytes"]
                            asset["state"] = "removed"
                        self.repository.update(operation_id, assets=assets, retained=retained, removed_bytes=removed)
                    item = self.repository.update(operation_id, state="compacting", error="")
                    item = self.finish_purge(item)
                return self.public(item)
            except (TrashError, OSError, ValueError, RuntimeBusyError) as error:
                category = error.code if isinstance(error, TrashError) else "cleanup_unconfirmed"
                state = "compacting" if self.item(operation_id)["state"] == "compacting" else "partial"
                return self.public(self.repository.update(operation_id, state=state, error=category))

    def finish_purge(self, item):
        """正文删除与账本压缩之间可重复收尾，不需要重新读取已删除正文。"""
        self.queue.finalize_trash(item["task_id"], item["id"])
        self.repository.compact_payload(item["id"])
        return self.repository.update(item["id"], state="purged", error="")

    def tick(self, references):
        refs = validate_references(references)
        with self._lock:
            if self._closing or not refs["complete"]:
                return self.list()
            for item in self.repository.list():
                if item["state"] in ("restored", "purged") and item["snapshot_bytes"]:
                    self.repository.compact_payload(item["id"])
                if item["state"] == "compacting":
                    self.purge(item["id"], refs)
                if item["state"] == "archived" and item["expires_at"] <= self.now():
                    self.purge(item["id"], refs)
            return self.list()

    def closing(self, value):
        # 退出只停止新增，既有调用由前端原9.5秒门禁等待；这里不无限等待文件锁。
        self._closing = value


_service = None
_guard = threading.Lock()


def get_service():
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        raise TrashError("repository_authority_required")
    from bilinote_runtime.profile import is_project, project_paths
    if not is_project():
        raise TrashError("project_only")
    global _service
    with _guard:
        if _service is None:
            from app.services.task_queue import get_repository
            from app.services.runtime_activity import runtime_activity
            from app.services.chat_index_service import get_chat_index_service
            _service = TrashService(project_paths().root, get_repository(), runtime_activity,
                                    clear_index=lambda task_id: get_chat_index_service().forget_for_trash(task_id))
        return _service
