"""长操作以持久状态及收据恢复；断线和取消不冒充回滚。"""

import json
from contextlib import closing

from .contracts import RepositoryError, canonical, digest, identity, internal_identity


class OperationCancelled(RepositoryError):
    def __init__(self):
        super().__init__("operation_cancelled")


class Operations:
    def __init__(self, repository):
        self.repository = repository
        self.database = repository.database

    @staticmethod
    def decode(row):
        value = dict(row)
        for key in ("request", "progress", "result"):
            value[key] = json.loads(value[key]) if value[key] is not None else None
        return value

    def get(self, operation_id, connection=None):
        if connection is None:
            with closing(self.database.connect()) as current:
                return self.get(operation_id, current)
        row = connection.execute("SELECT * FROM note_operations WHERE id=?", (identity(operation_id),)).fetchone()
        if row is None:
            raise RepositoryError("operation_unavailable", 404)
        return self.decode(row)

    def begin(self, kind, request, *, operation_id=None):
        if kind not in ("import", "export"):
            raise RepositoryError("invalid_operation", 422)
        operation_id = identity(operation_id)
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM note_operations WHERE id=?", (operation_id,)).fetchone()
            if row:
                if row["kind"] != kind or row["request_digest"] != digest(request):
                    raise RepositoryError("idempotency_conflict")
                return self.decode(row)
            now = self.repository.clock()
            connection.execute("INSERT INTO note_operations VALUES(?,?,? ,?,?,?,'{}',NULL,NULL,?,?)",
                               (operation_id, kind, "queued", "queued", canonical(request), digest(request), now, now))
            return self.get(operation_id, connection)

    def update(self, operation_id, *, state=None, phase=None, progress=None, error=None, connection=None):
        with self.database.transaction(connection) as current:
            operation = self.get(operation_id, current)
            if operation["state"] in ("completed", "cancelled"):
                return operation
            if operation["state"] == "cancelling" and state not in ("cancelled", "failed"):
                raise OperationCancelled()
            current.execute("UPDATE note_operations SET state=?,phase=?,progress=?,error=?,updated=? WHERE id=?",
                            (state or operation["state"], phase or operation["phase"],
                             canonical(progress if progress is not None else operation["progress"]),
                             error, self.repository.clock(), operation_id))
            return self.get(operation_id, current)

    def check(self, operation_id):
        value = self.get(operation_id)
        if value["state"] in ("cancelling", "cancelled"):
            raise OperationCancelled()
        return value

    def claim(self, operation_id, phase, *, state="working"):
        with self.database.transaction() as connection:
            value = self.get(operation_id, connection)
            if value["state"] in ("cancelling", "cancelled"):
                raise OperationCancelled()
            if value["state"] in ("working", "uploading", "publishing"):
                raise RepositoryError("operation_busy")
            if value["state"] == "completed":
                return value
            return self.update(operation_id, state=state, phase=phase, connection=connection)

    def finish(self, connection, operation_id, result):
        value = self.get(operation_id, connection)
        if value["state"] == "completed":
            if value["result"] != result:
                raise RepositoryError("receipt_conflict")
            return value
        request = {"request_digest": value["request_digest"]}
        self.repository.save_receipt(connection, internal_identity("operation", operation_id), value["kind"], request, result)
        connection.execute("UPDATE note_operations SET state='completed',phase='completed',result=?,error=NULL,updated=? WHERE id=?",
                           (canonical(result), self.repository.clock(), operation_id))
        return self.get(operation_id, connection)

    def cancel(self, operation_id):
        with self.database.transaction() as connection:
            value = self.get(operation_id, connection)
            if value["state"] in ("completed", "cancelled", "publishing"):
                return {**value, "cancelled": value["state"] == "cancelled", "publication_in_progress": value["state"] == "publishing"}
            state = "cancelling" if value["state"] in ("working", "uploading") else "cancelled"
            connection.execute("UPDATE note_operations SET state=?,updated=? WHERE id=?",
                               (state, self.repository.clock(), operation_id))
            if state == "cancelled":
                self.release(connection, operation_id)
            return self.get(operation_id, connection)

    @staticmethod
    def release(connection, operation_id):
        connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='operation' AND owner_id=?", (operation_id,))
        connection.execute("DELETE FROM note_snapshot_rows WHERE operation_id=?", (operation_id,))

    def stopped(self, operation_id, error):
        with self.database.transaction() as connection:
            value = self.get(operation_id, connection)
            if value["state"] == "completed":
                return value
            cancelled = isinstance(error, OperationCancelled)
            connection.execute("UPDATE note_operations SET state=?,error=?,updated=? WHERE id=?",
                               ("cancelled" if cancelled else "failed", "operation_cancelled" if cancelled else
                                error.code if isinstance(error, RepositoryError) else "operation_failed",
                                self.repository.clock(), operation_id))
            if cancelled:
                self.release(connection, operation_id)
            return self.get(operation_id, connection)

    def recover(self, *, exclusive=False):
        if exclusive is not True:
            raise RepositoryError("exclusive_ownership_required")
        # 只有运行层取得本库独占实例锁后调用，不凭一个超时猜测其他进程已退出。
        with self.database.transaction() as connection:
            cancelled = [row[0] for row in connection.execute("SELECT id FROM note_operations WHERE state='cancelling'")]
            for operation_id in cancelled:
                connection.execute("UPDATE note_operations SET state='cancelled',error='operation_cancelled',updated=? WHERE id=?",
                                   (self.repository.clock(), operation_id))
                self.release(connection, operation_id)
            connection.execute("UPDATE note_operations SET state='interrupted',error='interrupted',updated=? "
                               "WHERE state IN ('working','uploading','publishing')",
                               (self.repository.clock(),))
        return self.list()

    def list(self):
        with closing(self.database.connect()) as connection:
            return [self.decode(row) for row in connection.execute("SELECT * FROM note_operations ORDER BY created DESC,id")]
