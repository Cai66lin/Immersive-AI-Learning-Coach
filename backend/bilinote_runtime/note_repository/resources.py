"""资源先持久就位，再发布数据库引用；孤儿只在受控核对后清理。"""

import hashlib
import os
import shutil
import time
import uuid
from pathlib import Path

from .contracts import RepositoryError, identity, number
from .paths import safe_path, sync_directory


class Resources:
    def __init__(self, database, fault=None, free_bytes=None):
        self.database = database
        self.root = database.root
        self.fault = fault or (lambda point: None)
        self.free_bytes = free_bytes or (lambda: shutil.disk_usage(self.root).free)
        self.readers = set()

    def pin_read(self, resource_id):
        """HTTP传输也持有独立引用，同时清空笔记不能删掉正在读取的实体。"""
        reader_id = uuid.uuid4().hex
        with self.database.transaction() as connection:
            resource, path = self.require(connection, resource_id)
            connection.execute("INSERT INTO note_resource_refs VALUES('reader',?,?,'stream')", (reader_id, resource_id))
            self.readers.add(reader_id)
        return reader_id, resource, path

    def release_read(self, reader_id):
        with self.database.transaction() as connection:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='reader' AND owner_id=?", (reader_id,))
            self.readers.discard(reader_id)

    def put(self, stream, *, mime="application/octet-stream", expected_hash=None, expected_size=None,
            reserve_bytes=2 * 1024 ** 3, owner=None):
        if owner is not None and (not isinstance(owner, tuple) or len(owner) != 2 or owner[0] not in ("run", "operation", "upload", "note")):
            raise RepositoryError("invalid_resource_owner", 422)
        if self.free_bytes() < reserve_bytes:
            raise RepositoryError("disk_space", 507)
        preparation = uuid.uuid4().hex
        staging = safe_path(self.root, "staging", preparation)
        staging.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        # 意图先于暂存文件；进程中断后只核对这份精确登记，不扫描未知实体。
        with self.database.transaction() as connection:
            connection.execute('INSERT INTO note_resource_preparations VALUES(?,NULL,NULL,?,?,?)',
                               (preparation, mime, owner[0] if owner else None, owner[1] if owner else None))
        try:
            with staging.open("xb") as output:
                while True:
                    chunk = stream.read(1024 * 1024)
                    if not chunk:
                        break
                    if not isinstance(chunk, bytes):
                        raise RepositoryError("invalid_resource", 422)
                    if self.free_bytes() < reserve_bytes + len(chunk):
                        raise RepositoryError("disk_space", 507)
                    size += len(chunk)
                    if expected_size is not None and size > expected_size:
                        raise RepositoryError("resource_size_mismatch", 422)
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            sha = digest.hexdigest()
            if (expected_hash is not None and sha != expected_hash) or (
                    expected_size is not None and size != expected_size):
                raise RepositoryError("resource_integrity", 422)
            target = safe_path(self.root, "objects", sha[:2], sha)
            target.parent.mkdir(parents=True, exist_ok=True)
            with self.database.transaction() as connection:
                connection.execute('UPDATE note_resource_preparations SET resource_id=?,bytes=? WHERE id=?', (sha, size, preparation))
            self.fault("resource_before_install")
            with self.database.transaction() as connection:
                # 安装与登记期间排除同库GC；事务不包含前面的流式写入。
                if target.exists():
                    self.verify_path(target, sha, size)
                    staging.unlink()
                else:
                    staging.replace(target)
                    sync_directory(target.parent)
                self.fault("resource_installed")
                if owner is not None:
                    table = {"run": "note_runs", "operation": "note_operations", "upload": "note_uploads", "note": "note_records"}[owner[0]]
                    if not connection.execute(f"SELECT 1 FROM {table} WHERE id=?", (identity(owner[1]),)).fetchone():
                        raise RepositoryError("resource_owner_unavailable")
                row = connection.execute("SELECT * FROM note_resources WHERE id=?", (sha,)).fetchone()
                if row and (row["bytes"] != size or row["state"] != "ready"):
                    raise RepositoryError("resource_conflict")
                connection.execute("INSERT OR IGNORE INTO note_resources VALUES(?,?,?,?,?,?,?)",
                                   (sha, sha, size, target.relative_to(self.root).as_posix(), mime, "ready", time.time()))
                if owner is None:
                    connection.execute("INSERT INTO note_resource_refs VALUES('prepared',?,?,?)",
                                       (preparation, sha, "required"))
                else:
                    connection.execute("INSERT OR IGNORE INTO note_resource_refs VALUES(?,?,?,?)",
                                       (owner[0], owner[1], sha, "cover" if owner[0] == "note" else "required"))
                    if owner[0] == "note":
                        # 封面安装与归属、变更水位同事务；进程中断不遗留无主prepared持有者。
                        connection.execute("DELETE FROM repository_meta WHERE key=?", ("cover-failure:" + owner[1],))
                        connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (self.database.changed(connection), owner[1]))
                connection.execute('DELETE FROM note_resource_preparations WHERE id=?', (preparation,))
            self.fault("resource_registered")
            return {"id": sha, "sha256": sha, "bytes": size, "mime": mime,
                    **({"preparation_id": preparation} if owner is None else {})}
        finally:
            # 只清理本次创建的随机暂存文件；已就位实体由引用核对管理。
            if staging.exists():
                staging.unlink()

    @staticmethod
    def verify_path(path, sha, size):
        if not path.is_file() or path.stat().st_size != size:
            raise RepositoryError("resource_missing")
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != sha:
            raise RepositoryError("resource_integrity")

    def require(self, connection, resource_id, verify=True):
        row = connection.execute("SELECT * FROM note_resources WHERE id=?", (identity(resource_id),)).fetchone()
        if row is None or row["state"] != "ready":
            raise RepositoryError("resource_missing")
        path = safe_path(self.root, *Path(row["path"]).parts)
        if verify:
            self.verify_path(path, row["sha256"], row["bytes"])
        return dict(row), path

    def reference(self, connection, kind, owner, resource_ids, purpose="required"):
        for resource_id in set(resource_ids):
            self.require(connection, resource_id)
            connection.execute("INSERT OR IGNORE INTO note_resource_refs VALUES(?,?,?,?)",
                               (kind, identity(owner), resource_id, purpose))

    def collect(self, *, before, limit=100):
        """保守回收登记过且无任何持有者的实体；未登记磁盘文件不猜归属。"""
        before = float(number(before))
        if type(limit) is not int or limit < 1:
            raise RepositoryError("invalid_cursor", 422)
        removed = []
        pending = []
        with self.database.transaction() as connection:
            rows = connection.execute("SELECT * FROM note_resources r WHERE r.created<? AND r.state IN ('ready','deleting') "
                                      "AND NOT EXISTS(SELECT 1 FROM note_resource_refs h WHERE h.resource_id=r.id) "
                                      "ORDER BY r.created LIMIT ?", (before, limit)).fetchall()
            for row in rows:
                connection.execute("UPDATE note_resources SET state='deleting' WHERE id=?", (row["id"],))
                pending.append(dict(row))
        # 先持久登记deleting；异常退出后能区分尚未删除与已删待收尾。
        for row in pending:
            path = safe_path(self.root, *Path(row["path"]).parts)
            self.fault("resource_before_gc")
            released_bytes = 0
            if path.exists():
                self.verify_path(path, row["sha256"], row["bytes"])
                if path.stat().st_nlink > 1:
                    raise RepositoryError('resource_not_exclusive')
                path.unlink()
                released_bytes = row["bytes"]
                sync_directory(path.parent)
            self.fault("resource_unlinked")
            with self.database.transaction() as connection:
                connection.execute("DELETE FROM note_resources WHERE id=? AND state='deleting' "
                                   "AND NOT EXISTS(SELECT 1 FROM note_resource_refs WHERE resource_id=?)",
                                   (row["id"], row["id"]))
            removed.append({"id": row["id"], "bytes": row["bytes"], "physical_bytes_released": released_bytes})
        return removed
