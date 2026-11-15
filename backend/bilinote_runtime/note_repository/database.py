"""SQLite是笔记记录、资源关系、操作和收据的唯一权威。"""

import sqlite3
import threading
from contextlib import closing, contextmanager

from .contracts import RepositoryError
from .paths import safe_path


SCHEMA = """
CREATE TABLE IF NOT EXISTS repository_meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS note_deletions(note_id TEXT PRIMARY KEY,sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS note_uploads(id TEXT PRIMARY KEY,state TEXT NOT NULL,resource_id TEXT,
 extension TEXT NOT NULL,label TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_workspace_cleanup(run_id TEXT PRIMARY KEY,note_id TEXT NOT NULL,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS note_index_cleanup(note_id TEXT PRIMARY KEY,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS note_resource_preparations(
 id TEXT PRIMARY KEY,resource_id TEXT,bytes INTEGER,mime TEXT NOT NULL,owner_kind TEXT,owner_id TEXT);
CREATE TABLE IF NOT EXISTS note_records(
 id TEXT PRIMARY KEY,head TEXT,created REAL NOT NULL,updated REAL NOT NULL,trashed REAL,sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS note_revisions(
 id TEXT PRIMARY KEY,note_id TEXT NOT NULL REFERENCES note_records(id),parent TEXT,
 ordinal INTEGER NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL,run_id TEXT,created REAL NOT NULL,
 source_ordinal INTEGER,UNIQUE(note_id,ordinal));
CREATE TABLE IF NOT EXISTS note_runs(
 id TEXT PRIMARY KEY,note_id TEXT NOT NULL REFERENCES note_records(id),generation INTEGER NOT NULL,
 request TEXT NOT NULL,state TEXT NOT NULL,phase TEXT NOT NULL,uncertain INTEGER NOT NULL DEFAULT 0,base_head TEXT,
 revision_id TEXT,created REAL NOT NULL,updated REAL NOT NULL,source_state TEXT,source_generation INTEGER,
 UNIQUE(note_id,generation));
CREATE TABLE IF NOT EXISTS note_resources(
 id TEXT PRIMARY KEY,sha256 TEXT NOT NULL UNIQUE,bytes INTEGER NOT NULL,path TEXT NOT NULL,
 mime TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_resource_refs(
 owner_kind TEXT NOT NULL,owner_id TEXT NOT NULL,resource_id TEXT NOT NULL REFERENCES note_resources(id),
 purpose TEXT NOT NULL,PRIMARY KEY(owner_kind,owner_id,resource_id,purpose));
CREATE INDEX IF NOT EXISTS note_resource_holders ON note_resource_refs(resource_id);
CREATE TABLE IF NOT EXISTS note_stages(
 run_id TEXT NOT NULL REFERENCES note_runs(id),stage TEXT NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL,
 created REAL NOT NULL,PRIMARY KEY(run_id,stage));
CREATE TABLE IF NOT EXISTS note_calls(
 id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES note_runs(id),call_key TEXT NOT NULL,
 request_digest TEXT NOT NULL,state TEXT NOT NULL,result TEXT,usage TEXT NOT NULL,created REAL NOT NULL,
 updated REAL NOT NULL,binding TEXT NOT NULL,UNIQUE(run_id,call_key));
CREATE TABLE IF NOT EXISTS note_groups(id TEXT PRIMARY KEY,name TEXT NOT NULL,created REAL NOT NULL,metadata TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS note_memberships(
 note_id TEXT PRIMARY KEY REFERENCES note_records(id),group_id TEXT REFERENCES note_groups(id),position INTEGER NOT NULL,
 automatic INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS note_reading(
 note_id TEXT NOT NULL REFERENCES note_records(id),revision_id TEXT NOT NULL,kind TEXT NOT NULL,
 value TEXT NOT NULL,version INTEGER NOT NULL,updated REAL NOT NULL,PRIMARY KEY(note_id,revision_id,kind));
CREATE TABLE IF NOT EXISTS note_drafts(
 note_id TEXT NOT NULL REFERENCES note_records(id),revision_id TEXT NOT NULL,kind TEXT NOT NULL,
 value TEXT NOT NULL,version INTEGER NOT NULL,updated REAL NOT NULL,PRIMARY KEY(note_id,revision_id,kind));
CREATE TABLE IF NOT EXISTS note_conversations(
 id TEXT PRIMARY KEY,note_id TEXT NOT NULL REFERENCES note_records(id),revision_id TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_messages(
 id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES note_conversations(id),
 payload TEXT NOT NULL,digest TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_receipts(
 id TEXT PRIMARY KEY,kind TEXT NOT NULL,request_digest TEXT NOT NULL,result TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_operations(
 id TEXT PRIMARY KEY,kind TEXT NOT NULL,state TEXT NOT NULL,phase TEXT NOT NULL,request TEXT NOT NULL,
 request_digest TEXT NOT NULL,progress TEXT NOT NULL,result TEXT,error TEXT,created REAL NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS note_snapshot_rows(
 operation_id TEXT NOT NULL REFERENCES note_operations(id),family TEXT NOT NULL,record_key TEXT NOT NULL,
 payload TEXT NOT NULL,PRIMARY KEY(operation_id,family,record_key));
CREATE TABLE IF NOT EXISTS note_import_differences(
 operation_id TEXT NOT NULL REFERENCES note_operations(id),family TEXT NOT NULL,record_key TEXT NOT NULL,
 incoming TEXT NOT NULL,decision TEXT NOT NULL,PRIMARY KEY(operation_id,family,record_key));
CREATE TABLE IF NOT EXISTS note_trash(
 id TEXT PRIMARY KEY,note_id TEXT NOT NULL REFERENCES note_records(id),state TEXT NOT NULL,
 snapshot TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,error TEXT);
"""


class Database:
    def __init__(self, root):
        self.write_lock = threading.RLock()
        self.sealed = False
        self.root = safe_path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = safe_path(self.root, "catalog.sqlite3")
        with closing(self.connect()) as connection:
            from .schema_upgrade import upgrade_schema
            upgrade_schema(connection, SCHEMA)

    def connect(self):
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def transaction(self, connection=None):
        with self.write_lock:
            if self.sealed:
                raise RepositoryError("repository_closing")
            with self._transaction(connection) as current:
                yield current

    @contextmanager
    def _transaction(self, connection=None):
        if connection is not None:
            yield connection
            return
        current = self.connect()
        try:
            current.execute("BEGIN IMMEDIATE")
            yield current
            current.commit()
        except BaseException:
            current.rollback()
            raise
        finally:
            current.close()

    def changed(self, connection):
        connection.execute("UPDATE repository_meta SET value=CAST(value AS INTEGER)+1 WHERE key='sequence'")
        return int(connection.execute("SELECT value FROM repository_meta WHERE key='sequence'").fetchone()[0])
