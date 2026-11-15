"""问答索引统一协调：复用现有单线程池，只保留同任务最新目标。"""

import logging
import threading
from pathlib import Path

from app.services.chat_result_snapshot import ChatKnowledgeError, read_result_snapshot
from app.services.vector_store import VectorStoreManager

logger = logging.getLogger(__name__)


def _status(state, token=None, reason=None):
    return {"status": state, "indexed": state == "indexed", "knowledge_token": token,
            "reason": reason or {"idle": "index_missing", "indexing": "index_pending",
                                  "indexed": "ready", "stale": "knowledge_changed",
                                  "failed": "index_failed", "unavailable": "result_unavailable"}[state]}


class ChatIndexService:
    def __init__(self, reader=read_result_snapshot, store_factory=VectorStoreManager, submit=None):
        self.reader = reader
        self._factory = store_factory
        self._store = None
        self._submit = submit
        self._lock = threading.RLock()
        self._jobs = {}
        self._scheduled = set()

    @property
    def store(self):
        with self._lock:
            if self._store is None:
                self._store = self._factory()
            return self._store

    def status(self, task_id, snapshot=None):
        try:
            snapshot = snapshot or self.reader(task_id)
            with self._lock:
                job = self._jobs.get(task_id)
                if job and job["token"] == snapshot.knowledge_token and job["state"] in ("indexing", "failed"):
                    return _status(job["state"], snapshot.knowledge_token)
            state = self.store.index_state(task_id, snapshot)
            return _status(state, snapshot.knowledge_token)
        except ChatKnowledgeError as error:
            return _status(error.status, reason=error.reason)
        except Exception as error:
            logger.warning("索引状态检查失败，类别=%s", type(error).__name__)
            return _status("failed")

    def request(self, task_id, retry=False):
        try:
            snapshot = self.reader(task_id)
        except ChatKnowledgeError as error:
            return _status(error.status, reason=error.reason)
        token = snapshot.knowledge_token
        state = self.status(task_id, snapshot)
        if state["status"] == "indexed" or (state["status"] == "failed" and not retry):
            return state
        with self._lock:
            # 状态读取可能较慢；旧请求不能在较新请求后覆盖待处理目标。
            try:
                snapshot.ensure_current()
            except ChatKnowledgeError as error:
                return _status(error.status, reason=error.reason)
            job = self._jobs.get(task_id)
            if job and job["token"] == token and (job["state"] == "indexing" or (job["state"] == "failed" and not retry)):
                return _status(job["state"], token)
            if (job and job["token"] == token and job["state"] == "indexed"
                    and self.store.index_state(task_id, snapshot) == "indexed"):
                return _status("indexed", token)
            self._jobs[task_id] = {"token": token, "state": "indexing"}
            if task_id not in self._scheduled:
                self._scheduled.add(task_id)
                try:
                    submit = self._submit
                    if submit is None:
                        from app.services.task_queue import submit_index
                        submit = submit_index
                    submit(self._run, task_id)
                except Exception as error:
                    self._scheduled.discard(task_id)
                    self._jobs[task_id] = {"token": token, "state": "failed"}
                    logger.warning("索引提交失败，类别=%s", type(error).__name__)
                    return _status("failed", token)
        return _status("indexing", token)

    def _run(self, task_id):
        while True:
            with self._lock:
                token = self._jobs[task_id]["token"]
            state = "failed"
            try:
                snapshot = self.reader(task_id)
                if snapshot.knowledge_token != token:
                    raise ChatKnowledgeError()
                self.store.index_task(task_id, snapshot=snapshot)
                snapshot.ensure_current()
                state = "indexed"
            except ChatKnowledgeError as error:
                state = error.status if error.status in ("stale", "unavailable") else "failed"
            except Exception as error:
                logger.warning("索引执行失败，类别=%s", type(error).__name__)
            with self._lock:
                # 较新请求只替换同任务待处理目标；迟到作业不得覆盖它。
                if self._jobs[task_id]["token"] != token:
                    continue
                self._jobs[task_id] = {"token": token, "state": state}
                self._scheduled.discard(task_id)
                return

    def query(self, snapshot, question):
        snapshot.ensure_current()
        state = self.status(snapshot.task_id, snapshot)
        if not state["indexed"]:
            raise ChatKnowledgeError("index_failed" if state["status"] == "failed" else "index_not_ready", state["status"])
        return self.store.query(snapshot.task_id, question, snapshot=snapshot)

    def forget_for_trash(self, task_id):
        """仅删目标集合；结果已移走后，迟到索引作业不能再次通过来源校验。"""
        from app.services.runtime_activity import runtime_activity
        with runtime_activity.operation("回收索引"):
            if self._store is None and self._factory is VectorStoreManager:
                from app.services.vector_store import VECTOR_DB_DIR
                root = Path(VECTOR_DB_DIR)
                from bilinote_runtime.note_repository.binding import storage_enabled
                if storage_enabled():
                    from app.services.note_repository import get_runtime
                    from bilinote_runtime.note_repository.paths import safe_path
                    root = safe_path(get_runtime(required=True).repository.root, 'indexes', 'chat')
                if root.exists() and any(root.iterdir()):
                    from app.services.task_trash.inventory import scan_roots
                    safety = scan_roots({"project_index": root})["summary"]
                    if safety["skipped_reparse"] or safety["errors"]:
                        raise RuntimeError("索引边界未确认，未清理")
                    if not (root / "chroma.sqlite3").is_file():
                        raise RuntimeError("索引目录格式未知，未清理")
                    self.store.delete_index(task_id)
            else:
                self.store.delete_index(task_id)
            with self._lock:
                job = self._jobs.get(task_id)
                if job:
                    self._jobs[task_id] = {**job, "state": "unavailable"}


_service = None
_service_guard = threading.Lock()


def get_chat_index_service():
    global _service
    with _service_guard:
        if _service is None:
            _service = ChatIndexService()
        return _service
