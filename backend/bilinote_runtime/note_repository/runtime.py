"""本库独占实例与本地资料操作；重启只核对，不自动发布或调用模型。"""

import os
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from .archive import Archives
from .contracts import PROFILES, RepositoryError, digest, identity
from .importer import Imports
from .operations import Operations
from .paths import safe_path
from .repository import NoteRepository
from .trash import Trash


class InstanceLock:
    """持有操作系统文件锁，进程异常退出后由系统释放，不凭时间猜测空闲。"""

    def __init__(self, root):
        self.root = safe_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        path = safe_path(self.root, ".instance.lock")
        self.stream = path.open("a+b")
        try:
            if path.stat().st_size == 0:
                self.stream.write(b"\0")
                self.stream.flush()
            self.stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, ValueError):
            self.stream.close()
            raise RepositoryError("repository_in_use") from None

    def close(self):
        if self.stream.closed:
            return
        try:
            self.stream.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        finally:
            self.stream.close()


class UploadPipe:
    """固定缓冲窗口提供背压，不把完整ZIP或全部资源放进HTTP进程内存。"""

    def __init__(self):
        self.chunks = queue.Queue(maxsize=4)
        self.error = None
        self.finished = threading.Event()
        self.remainder = b""

    def write(self, chunk):
        # HTTP框架可能一次给出大块，按传输窗口拆开，不限制资料总量。
        for start in range(0, len(chunk), 1024 * 1024):
            self._offer(chunk[start:start + 1024 * 1024])

    def _offer(self, value):
        while not self.finished.is_set():
            if self.error:
                raise self.error
            try:
                self.chunks.put(value, timeout=0.1)
                return
            except queue.Full:
                continue
        raise self.error or RepositoryError("upload_stopped")

    def end(self):
        self._offer(None)

    def abort(self, error=None):
        self.error = error or RepositoryError("upload_interrupted")

    def read(self, size):
        if size <= 0:
            raise RepositoryError("invalid_stream", 422)
        if self.error:
            raise self.error
        if self.remainder:
            result, self.remainder = self.remainder[:size], self.remainder[size:]
            return result
        while True:
            if self.error:
                raise self.error
            try:
                chunk = self.chunks.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None:
                return b""
            self.remainder = chunk[size:]
            return chunk[:size]


class NoteRuntime:
    """一套权威、一处持久操作账本；仅处理已明确发起的本地交换动作。"""

    def __init__(self, root, **repository_options):
        self.instance = InstanceLock(root)
        try:
            self.repository = NoteRepository(root, **repository_options)
            self.operations = Operations(self.repository)
            self.archives = Archives(self.repository)
            self.imports = Imports(self.repository)
            self.trash = Trash(self.repository)
            from .preparations import recover_preparations
            with closing(self.repository.database.connect()) as connection:
                interrupted_covers = [row[0] for row in connection.execute(
                    "SELECT DISTINCT owner_id FROM note_resource_preparations WHERE owner_kind='note'")]
            recover_preparations(self.repository.resources, exclusive=True)
            self.repository.covers.recover_interrupted(interrupted_covers)
            from .uploads import Uploads
            self.uploads = Uploads(self.repository)
            self.uploads.recover()
            self.operations.recover(exclusive=True)
            # 未取得确定模型结果的意图不可在重启后自动重新发送。
            with self.repository.database.transaction() as connection:
                # 独占实例锁已取得，上一进程的只读流不可能仍存活；只释放这类瞬时持有者。
                connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='reader'")
                changed_notes = {row[0] for row in connection.execute(
                    "SELECT note_id FROM note_runs WHERE state IN ('queued','running','pausing') OR uncertain=1 "
                    "OR id IN (SELECT run_id FROM note_calls WHERE state IN ('intent','uncertain'))")}
                connection.execute("UPDATE note_calls SET state='uncertain' WHERE state='intent'")
                connection.execute("UPDATE note_runs SET uncertain=1,phase='charge_uncertain' "
                                   "WHERE id IN (SELECT run_id FROM note_calls WHERE state='uncertain')")
                connection.execute("UPDATE note_runs SET state='paused' WHERE state IN ('queued','running','pausing') OR uncertain=1")
                for note_id in changed_notes:
                    connection.execute("UPDATE note_records SET sequence=? WHERE id=?",
                                       (self.repository.database.changed(connection), note_id))
            self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="note-transfer")
            self.guard = threading.RLock()
            self.tasks = {}
            self.pipes = {}
            self.queue_snapshots = None
            self.model_resolver = None
            self.accepting = True
            self.closed = False
        except BaseException:
            self.instance.close()
            raise

    def activity(self):
        with self.guard:
            active = sum(not value[1].done() for value in self.tasks.values())
            with self.repository.activities.guard:
                leases = sum(self.repository.activities.counts.values())
            return {"accepting": self.accepting, "active_operations": active, "active_notes": leases,
                    "active_readers": len(self.repository.resources.readers) + sum(self.archives.readers.values()),
                    "active_uploads": len(self.uploads.active),
                    "save_sealed": self.repository.database.sealed, "closed": self.closed}

    def gate(self, preparing):
        with self.guard:
            if self.closed:
                raise RepositoryError("repository_closed")
            self.accepting = not preparing
            with self.repository.activities.guard:
                self.repository.activities.accepting = not preparing
            if not preparing:
                with self.repository.database.write_lock:
                    self.repository.database.sealed = False
            return self.activity()

    def seal(self):
        """前端已排空保存后核对本地活动和持久提交，失败保留实例，不当作已退出。"""
        with self.guard, self.repository.activities.guard, self.repository.database.write_lock:
            if self.accepting or self.activity()["active_operations"] or self.activity()["active_readers"] or self.activity()["active_uploads"] or self.repository.activities.counts:
                raise RepositoryError("activity_not_settled")
            with closing(self.repository.database.connect()) as connection:
                if connection.execute("SELECT 1 FROM note_runs WHERE state IN ('running','pausing') LIMIT 1").fetchone():
                    raise RepositoryError("activity_not_settled")
                if connection.execute("PRAGMA wal_checkpoint(FULL)").fetchone()[0]:
                    raise RepositoryError("save_not_settled")
            self.repository.database.sealed = True
            return {"saved": True}

    def _submit(self, operation_id, action, callback, *, arguments=None, after=None):
        key = digest({"action": action, "arguments": arguments})
        with self.guard:
            if not self.accepting or self.closed:
                raise RepositoryError("repository_closing")
            previous = self.tasks.get(operation_id)
            if previous and not previous[1].done():
                if previous[1] is after:
                    pass
                elif previous[0] != key:
                    raise RepositoryError("operation_busy")
                else:
                    return previous[1]
            def execute():
                if after is not None:
                    after.result()
                return callback()
            future = self.executor.submit(self._execute, operation_id, execute)
            self.tasks[operation_id] = (key, future)
            return future

    def _execute(self, operation_id, callback):
        try:
            self.operations.check(operation_id)
            return callback()
        except BaseException as error:
            self.operations.stopped(operation_id, error)
            # 仅持久固定错误类别；不向日志回显资料包路径或正文。
            return self.operations.get(operation_id)

    def create_export(self, *, operation_id, note_ids=None, profile="complete"):
        if profile not in PROFILES or (note_ids is not None and (
                not isinstance(note_ids, list) or any(not isinstance(value, str) for value in note_ids)
                or len(set(note_ids)) != len(note_ids))):
            raise RepositoryError("invalid_selection", 422)
        for value in note_ids or ():
            identity(value)
        with self.guard:
            if not self.accepting:
                raise RepositoryError("repository_closing")
            value = self.operations.begin("export", {"note_ids": note_ids, "profile": profile}, operation_id=operation_id)
            if value["state"] != "completed":
                self._submit(operation_id, "export", lambda: self.archives.export(
                    operation_id=operation_id, note_ids=note_ids, profile=profile))
            return self.operations.get(operation_id)

    def create_import(self, operation_id):
        with self.guard:
            if not self.accepting:
                raise RepositoryError("repository_closing")
            return self.imports.create(operation_id)

    def upload(self, operation_id):
        with self.guard:
            if operation_id in self.pipes:
                raise RepositoryError("operation_busy")
            operation = self.operations.get(operation_id)
            if operation["kind"] != "import" or operation["state"] not in ("queued", "interrupted", "failed"):
                raise RepositoryError("operation_not_ready")
            pipe = UploadPipe()
            def receive():
                return self.imports.upload(operation_id, pipe)
            def finished(_):
                pipe.finished.set()
                with self.guard:
                    self.pipes.pop(operation_id, None)
            self.pipes[operation_id] = pipe
            try:
                future = self._submit(operation_id, "upload", receive)
            except BaseException:
                self.pipes.pop(operation_id, None)
                raise
            future.add_done_callback(finished)
            return pipe, future

    def validate(self, operation_id):
        value = self.operations.get(operation_id)
        if value["kind"] != "import" or not value["progress"].get("archive_sha256"):
            raise RepositoryError("operation_not_ready")
        if value["state"] == "completed":
            return value
        self._submit(operation_id, "preflight", lambda: self.imports.preflight(operation_id))
        return self.operations.get(operation_id)

    def publish(self, operation_id, *, decisions=None, confirmation_token=None):
        decisions = decisions or {}
        arguments = {"decisions": decisions, "confirmation_token": confirmation_token}
        with self.guard:
            value = self.operations.get(operation_id)
            if value['progress'].get('package_format') == 'bilinote-notes-zip-v2' and (
                    not isinstance(confirmation_token, str) or confirmation_token != value['progress'].get('confirmation_token')):
                raise RepositoryError('confirmation_changed')
            if value["state"] == "completed":
                return self.imports.publish(operation_id, **arguments)
            if not self.accepting or self.closed:
                raise RepositoryError("repository_closing")
            accepted = value["state"] == "working" and value["phase"] == "preparing_publication"
            if accepted:
                if value["progress"].get("publication_request") != digest(arguments):
                    raise RepositoryError("idempotency_conflict")
            elif value["kind"] != "import" or value["state"] != "ready" or value["phase"] != "awaiting_confirmation":
                raise RepositoryError("operation_not_ready")
            else:
                # 先持久确认受理，再排队核验大资源；界面不再收到看似未操作的ready。
                self.operations.update(operation_id, state="working", phase="preparing_publication",
                                       progress={**value["progress"], "publication_request": digest(arguments)})
            previous = self.tasks.get(operation_id)
            preflight_key = digest({"action": "preflight", "arguments": None})
            predecessor = previous[1] if previous and previous[0] == preflight_key and not previous[1].done() else None
            try:
                # 预检结果已提交但其线程尚在返回时，首次确认仍受理，发布等同次预检收尾。
                self._submit(operation_id, "publish", lambda: self.imports.publish(operation_id, **arguments), arguments=arguments, after=predecessor)
            except BaseException as error:
                # 已持久受理但执行器未接手时留下可核对失败，不能永久冒充进行中。
                self.operations.stopped(operation_id, error)
                raise
            return self.operations.get(operation_id)

    def cancel(self, operation_id):
        with self.guard:
            result = self.operations.cancel(operation_id)
            pipe = self.pipes.get(operation_id)
            if pipe and result["state"] in ("cancelling", "cancelled"):
                from .operations import OperationCancelled
                pipe.abort(OperationCancelled())
            return result

    def wait(self, operation_id, timeout=None):
        """测试及正常收尾复用；HTTP查询不等待整项操作完成。"""
        with self.guard:
            value = self.tasks.get(operation_id)
        if value:
            value[1].result(timeout=timeout)
        return self.operations.get(operation_id)

    def close(self):
        with self.guard, self.repository.activities.guard, self.repository.database.write_lock:
            if self.closed:
                return
            self.accepting = False
            with self.repository.activities.guard:
                self.repository.activities.accepting = False
            if self.activity()["active_operations"] or self.activity()["active_notes"] or self.activity()["active_readers"] or self.activity()["active_uploads"]:
                raise RepositoryError("activity_not_settled")
            self.executor.shutdown(wait=True)
            with closing(self.repository.database.connect()) as connection:
                result = connection.execute("PRAGMA wal_checkpoint(FULL)").fetchone()
                if result[0]:
                    raise RepositoryError("save_not_settled")
            self.repository.database.sealed = True
            self.instance.close()
            self.closed = True
