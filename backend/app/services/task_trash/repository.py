"""小型操作账本与独立恢复快照；不在SQLite中堆积用户正文。"""
import json
import os
from pathlib import Path
import sqlite3
import threading
from contextlib import contextmanager
from .contracts import TrashError, canonical, identifier
from .inventory import safe_ancestors


class TrashRepository:
    def __init__(self, root):
        self.root = Path(root)
        if not safe_ancestors(self.root):
            raise TrashError("path_denied")
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "manifest.sqlite3"
        self._lock = threading.RLock()
        with self.connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("""CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, generation INTEGER,
                state TEXT NOT NULL, created_at REAL NOT NULL, archived_at REAL,
                expires_at REAL, snapshot_bytes INTEGER NOT NULL, payload_hash TEXT NOT NULL,
                mode TEXT NOT NULL, assets TEXT NOT NULL DEFAULT '[]',
                retained TEXT NOT NULL DEFAULT '[]', error TEXT NOT NULL DEFAULT '',
                removed_bytes INTEGER NOT NULL DEFAULT 0)""")
            if "refs" not in {row[1] for row in connection.execute("PRAGMA table_info(items)")}:
                connection.execute("ALTER TABLE items ADD COLUMN refs TEXT NOT NULL DEFAULT '{}'")

    @contextmanager
    def connect(self):
        if not safe_ancestors(self.path):
            raise TrashError("path_denied")
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def item_dir(self, operation_id):
        path = self.root / "items" / identifier(operation_id)
        if not safe_ancestors(path):
            raise TrashError("path_denied")
        return path

    def snapshot_path(self, operation_id):
        path = self.item_dir(operation_id) / "snapshot.json"
        if not safe_ancestors(path):
            raise TrashError("path_denied")
        return path

    def create(self, snapshot, payload_hash, now):
        operation_id = snapshot["operation_id"]
        raw = canonical(snapshot).encode("utf-8")
        with self._lock:
            previous = self.get(operation_id)
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise TrashError("operation_conflict")
                return previous
            path = self.snapshot_path(operation_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                # 可能是快照写成后账本尚未提交；只复用完全相同的同一操作。
                if path.read_bytes() != raw:
                    raise TrashError("snapshot_conflict")
            else:
                with path.open("xb") as output:
                    output.write(raw)
                    output.flush()
                    os.fsync(output.fileno())
            with self.connect() as connection:
                connection.execute("INSERT INTO items(id,task_id,generation,state,created_at,snapshot_bytes,payload_hash,mode) "
                    "VALUES(?,?,?,'preparing',?,?,?,?)", (operation_id, snapshot["task"]["id"],
                    snapshot["task"].get("generation"), now, len(raw), payload_hash, snapshot["mode"]))
            return self.get(operation_id)

    @staticmethod
    def decode(row):
        if row is None:
            return None
        value = dict(row)
        value["assets"] = json.loads(value["assets"])
        value["retained"] = json.loads(value["retained"])
        value["refs"] = json.loads(value["refs"])
        return value

    def get(self, operation_id):
        identifier(operation_id)
        with self._lock, self.connect() as connection:
            return self.decode(connection.execute("SELECT * FROM items WHERE id=?", (operation_id,)).fetchone())

    def list(self):
        with self._lock, self.connect() as connection:
            return [self.decode(row) for row in connection.execute("SELECT * FROM items ORDER BY created_at DESC,id")]

    def update(self, operation_id, **values):
        allowed = {"state", "archived_at", "expires_at", "assets", "retained", "error", "removed_bytes", "snapshot_bytes", "mode", "refs"}
        if not values or set(values) - allowed:
            raise TrashError("operation_invalid")
        fields = list(values)
        encoded = [canonical(values[key]) if key in ("assets", "retained", "refs") else values[key] for key in fields]
        with self._lock, self.connect() as connection:
            connection.execute("UPDATE items SET " + ",".join(key + "=?" for key in fields) + " WHERE id=?",
                               (*encoded, identifier(operation_id)))
        return self.get(operation_id)

    def snapshot(self, operation_id):
        with self.snapshot_path(operation_id).open("r", encoding="utf-8") as source:
            return json.load(source)

    def compact_payload(self, operation_id):
        """永久完成后不保留正文备份，仅保留幂等控制记录。"""
        self.snapshot_path(operation_id).unlink(missing_ok=True)
        result = self.update(operation_id, snapshot_bytes=0, assets=[], refs={})
        # 只移除本操作已空的容器，不递归，不碰共享或失败后仍有内容的目录。
        for path in (self.item_dir(operation_id) / "assets", self.item_dir(operation_id)):
            if not safe_ancestors(path):
                raise TrashError("path_denied")
            try:
                path.rmdir()
            except (FileNotFoundError, OSError):
                pass
        return result
