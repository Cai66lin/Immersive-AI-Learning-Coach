"""独立 SQLite 作业账本：事务领取、代次取消及补图预算。"""

import json
import sqlite3
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path


class QueueRepository:
    def __init__(self, path, *, note_repository=None):
        self.path = str(path)
        self.note_repository = note_repository
        self._transactions = threading.local()
        if note_repository is not None and Path(self.path).resolve() != note_repository.database.path.resolve():
            from bilinote_runtime.note_repository.contracts import RepositoryError
            raise RepositoryError("multiple_authorities_denied")
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    task_id TEXT PRIMARY KEY, generation INTEGER NOT NULL,
                    cancelled INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL, generation INTEGER NOT NULL,
                    kind TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
                    automatic_attempts INTEGER NOT NULL DEFAULT 0,
                    manual INTEGER NOT NULL DEFAULT 0,
                    message TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    UNIQUE(task_id, generation, kind)
                );
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trash_holds (
                    task_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL,
                    snapshot TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS jobs_state_order ON jobs(state, kind, id);
                CREATE TABLE IF NOT EXISTS history_transfers (
                    task_id TEXT PRIMARY KEY, package_id TEXT NOT NULL, manifest_hash TEXT NOT NULL,
                    generation INTEGER NOT NULL, source_status TEXT NOT NULL, reason TEXT NOT NULL,
                    frontend_saved INTEGER NOT NULL DEFAULT 0, binding TEXT, relocation TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS history_assets (
                    task_id TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL,
                    PRIMARY KEY(task_id,path)
                );
                CREATE TABLE IF NOT EXISTS history_image_gaps (
                    task_id TEXT NOT NULL, path TEXT NOT NULL, package_id TEXT NOT NULL,
                    manifest_hash TEXT NOT NULL, generation INTEGER NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY(task_id,path)
                );
            """)
            # 只添加默认列，旧任务及取消标记原样保留。
            if "user_paused" not in {row[1] for row in connection.execute("PRAGMA table_info(runs)")}:
                connection.execute("ALTER TABLE runs ADD COLUMN user_paused INTEGER NOT NULL DEFAULT 0")
            if "phase" not in {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}:
                connection.execute("ALTER TABLE jobs ADD COLUMN phase TEXT NOT NULL DEFAULT ''")
            if "checkpoint_saved" not in {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}:
                connection.execute("ALTER TABLE jobs ADD COLUMN checkpoint_saved INTEGER NOT NULL DEFAULT 0")
        if self.note_repository is not None:
            self.note_repository.scheduler = self

    def forget_note(self, connection, task_id):
        """仅统一仓库已验收的永久清空借同事务调用，不另起取消／清理线程。"""
        from bilinote_runtime.note_repository.contracts import RepositoryError
        if self.note_repository is None:
            raise RepositoryError('repository_authority_required')
        if connection.execute("SELECT 1 FROM jobs WHERE task_id=? AND state='running'", (task_id,)).fetchone():
            raise RepositoryError('activity_not_settled')
        connection.execute("DELETE FROM jobs WHERE task_id=?", (task_id,))
        connection.execute("DELETE FROM runs WHERE task_id=?", (task_id,))
        connection.execute("DELETE FROM trash_holds WHERE task_id=?", (task_id,))

    @contextmanager
    def _connection(self, write=False):
        canonical = self.note_repository
        with self._lock, (canonical.database.write_lock if canonical is not None else nullcontext()):
            if write and canonical is not None and canonical.database.sealed:
                from bilinote_runtime.note_repository.contracts import RepositoryError
                raise RepositoryError("repository_closing")
            borrowed = getattr(self._transactions, "connection", None)
            if self.note_repository is not None and borrowed is not None:
                yield borrowed
                return
            connection = self.note_repository.database.connect() if self.note_repository is not None else sqlite3.connect(self.path, timeout=5)
            connection.row_factory = sqlite3.Row
            try:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                if self.note_repository is not None:
                    self._transactions.connection = connection
                yield connection
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                if self.note_repository is not None:
                    self._transactions.connection = None
                connection.close()

    def canonical_run(self, task_id, generation, connection=None):
        if self.note_repository is None:
            return None
        if connection is None:
            with self._connection() as current:
                return self.canonical_run(task_id, generation, current)
        value = connection.execute("SELECT id FROM note_runs WHERE note_id=? AND generation=?", (task_id, generation)).fetchone()
        return self.note_repository.run(value[0], connection) if value else None

    def _control_changed(self, connection, task_id):
        if self.note_repository is not None:
            sequence = self.note_repository.database.changed(connection)
            connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, task_id))

    def attach_saved_run(self, connection, run, payload, *, repair=False, budget=None):
        """仅接回同库核验过的最新运行；不派发、不新增生成代次、不重置已用预算。"""
        from bilinote_runtime.note_repository.contracts import RepositoryError
        current = connection.execute('SELECT * FROM runs WHERE task_id=?', (run['note_id'],)).fetchone()
        if current and (current['generation'] != run['generation'] or current['cancelled']):
            raise RepositoryError('scheduler_identity_changed')
        if connection.execute("SELECT 1 FROM jobs WHERE task_id=? AND state='running'", (run['note_id'],)).fetchone():
            raise RepositoryError('activity_not_settled')
        connection.execute('INSERT INTO runs(task_id,generation,cancelled,user_paused) VALUES(?,?,0,1) ON CONFLICT(task_id) DO UPDATE SET user_paused=1',
                           (run['note_id'], run['generation']))
        now = time.time()
        encoded = json.dumps(payload, ensure_ascii=False)
        connection.execute("INSERT INTO jobs(task_id,generation,kind,payload,state,created_at,updated_at,checkpoint_saved) VALUES(?,?,'generate',?,?,?,?,1) "
                           "ON CONFLICT(task_id,generation,kind) DO UPDATE SET payload=excluded.payload,state=excluded.state,updated_at=excluded.updated_at",
                           (run['note_id'], run['generation'], encoded, 'succeeded' if repair else 'queued', now, now))
        if repair:
            if type(budget.get('automatic_attempts')) is not int or budget['automatic_attempts'] < 0 or type(budget.get('manual')) is not bool:
                raise RepositoryError('repair_budget_unverified')
            repair_state = 'failed' if budget['state'] == 'failed' or (budget['automatic_attempts'] >= 2 and not budget['manual']) else 'interrupted'
            connection.execute("INSERT INTO jobs(task_id,generation,kind,payload,state,automatic_attempts,manual,created_at,updated_at,checkpoint_saved) "
                               "VALUES(?,?,'repair','{}',?,?,?,?,?,1) ON CONFLICT(task_id,generation,kind) DO UPDATE SET state=excluded.state",
                               (run['note_id'], run['generation'], repair_state, budget['automatic_attempts'], int(budget['manual']), now, now))
        self._control_changed(connection, run['note_id'])

    def _repair_budget(self, connection, row, **changes):
        run = self.canonical_run(row['task_id'], row['generation'], connection)
        if run is not None:
            from bilinote_runtime.note_repository.resume import repair_budget
            repair_budget(self.note_repository, connection, run['id'], automatic_attempts=changes.get('automatic_attempts', row['automatic_attempts']),
                          manual=changes.get('manual', row['manual']), state=changes.get('state', row['state']))

    @staticmethod
    def _row(row):
        if row is None:
            return None
        result = dict(row)
        if "payload" in result:
            result["payload"] = json.loads(result["payload"])
        if "manual" in result:
            result["manual"] = bool(result["manual"])
        return result

    def generation_submission(self, task_id, operation_id):
        """只读明确恢复操作的受理收据，不通过重新提交来探测结果。"""
        from bilinote_runtime.note_repository.contracts import RepositoryError, identity
        if self.note_repository is None:
            raise RepositoryError('repository_authority_required')
        with self._connection() as connection:
            row = connection.execute('SELECT kind,result FROM note_receipts WHERE id=?', (identity(operation_id),)).fetchone()
            if row is None:
                return {'found': False}
            result = json.loads(row['result'])
            if row['kind'] != 'uncertain_restart' or result.get('note_id') != task_id:
                raise RepositoryError('idempotency_conflict')
            return {'found': True, 'task_id': task_id, 'generation': result['generation'], 'run_id': result['run_id']}

    def enqueue_generation(self, task_id, payload):
        payload = dict(payload)
        restart = payload.pop('restart_confirmation', None)
        encoded = json.dumps(payload, ensure_ascii=False)
        with self._connection(write=True) as connection:
            if connection.execute("SELECT 1 FROM trash_holds WHERE task_id=?", (task_id,)).fetchone():
                raise ValueError("任务正在回收或已回收，请先完成恢复")
            previous = connection.execute("SELECT generation FROM runs WHERE task_id=?", (task_id,)).fetchone()
            generation = previous[0] + 1 if previous else 1
            if self.note_repository is not None:
                from bilinote_runtime.note_repository.contracts import FORM_FIELDS, RepositoryError, identity
                form = {key: value for key, value in payload.items() if key in FORM_FIELDS}
                restart_intent = None
                if restart is not None:
                    if not isinstance(restart, dict) or set(restart) != {'run_id', 'operation_id', 'confirmed'} or restart['confirmed'] is not True:
                        raise RepositoryError('restart_confirmation_required', 422)
                    previous_run_id, operation_id = identity(restart['run_id']), identity(restart['operation_id'])
                    self.note_repository._writable(connection, task_id)
                    restart_intent = {'note_id': task_id, 'previous_run_id': previous_run_id, 'request': form}
                    saved = self.note_repository.receipt(connection, operation_id, 'uncertain_restart', restart_intent)
                    if saved is not None:
                        row = connection.execute('SELECT * FROM jobs WHERE id=? AND task_id=? AND generation=?',
                                                 (saved['job_id'], task_id, saved['generation'])).fetchone()
                        if row is None:
                            raise RepositoryError('restart_receipt_unavailable')
                        result = self._row(row)
                        result['run_id'] = saved['run_id']
                        return result
                latest = connection.execute('SELECT id,state,uncertain FROM note_runs WHERE note_id=? ORDER BY generation DESC LIMIT 1', (task_id,)).fetchone()
                if restart is not None:
                    if latest is None or latest['id'] != previous_run_id or not latest['uncertain']:
                        raise RepositoryError('restart_confirmation_expired')
                    if latest['state'] not in ('paused', 'failed', 'interrupted', 'cancelled') or connection.execute(
                            "SELECT 1 FROM jobs WHERE task_id=? AND state='running'", (task_id,)).fetchone():
                        raise RepositoryError('activity_not_settled')
                elif latest is not None and latest['uncertain']:
                    raise RepositoryError('restart_confirmation_required')
                if not connection.execute("SELECT 1 FROM note_records WHERE id=?", (task_id,)).fetchone():
                    self.note_repository.create_note(note_id=task_id, connection=connection)
                canonical_run = self.note_repository.start_run(task_id, form, connection=connection)
                generation = canonical_run["generation"]
                if payload.get('_model_runtime') is not None:
                    from bilinote_runtime.note_repository.resume import validate_frozen_runtime
                    frozen = validate_frozen_runtime(payload['_model_runtime'])
                    self.note_repository.save_stage(canonical_run['run_id'], 'generation_runtime', frozen,
                                                    connection=connection)
                if form.get("platform") == 'local' and str(form.get('video_url', '')).startswith('note-upload:'):
                    from bilinote_runtime.note_repository.uploads import Uploads
                    Uploads(self.note_repository).claim(form['video_url'].removeprefix('note-upload:'), canonical_run['run_id'], connection)
                config = payload.get("_transcriber_config")
                if config is not None:
                    self.note_repository.save_stage(canonical_run["run_id"], "configuration", {
                        key: config[key] for key in ("transcriber_type", "whisper_model_size") if key in config}, connection=connection)
                transcript = payload.get("prefetched_transcript")
                if transcript is not None:
                    self.note_repository.save_stage(canonical_run["run_id"], "prefetched_transcript", transcript, connection=connection)
                self.note_repository.set_run_state(canonical_run["run_id"], "queued", connection=connection)
            elif restart is not None:
                raise ValueError('旧存储不接受不确定运行的恢复确认')
            connection.execute(
                "INSERT INTO runs(task_id,generation,cancelled) VALUES(?,?,0) "
                "ON CONFLICT(task_id) DO UPDATE SET generation=excluded.generation,cancelled=0,user_paused=0",
                (task_id, generation),
            )
            connection.execute(
                "UPDATE jobs SET state='cancelled',updated_at=? WHERE task_id=? AND state='queued'",
                (time.time(), task_id),
            )
            now = time.time()
            cursor = connection.execute(
                "INSERT INTO jobs(task_id,generation,kind,payload,state,created_at,updated_at) "
                "VALUES(?,?,'generate',?,'queued',?,?)",
                (task_id, generation, encoded, now, now),
            )
            if restart is not None:
                self.note_repository.save_receipt(connection, operation_id, 'uncertain_restart', restart_intent,
                                                 {'job_id': cursor.lastrowid, 'note_id': task_id, 'generation': generation,
                                                  'run_id': canonical_run['run_id']})
                self.note_repository.fault('uncertain_restart_before_commit')
            result = self._row(connection.execute("SELECT * FROM jobs WHERE id=?", (cursor.lastrowid,)).fetchone())
            if self.note_repository is not None:
                result['run_id'] = canonical_run['run_id']
            return result

    def check_history_transfer(self, package_id, manifest_hash, records):
        """只做冲突预检；登记时在写事务内重复验证，不接管已有任务。"""
        with self._connection() as connection:
            self._check_history_transfer(connection, package_id, manifest_hash, records)

    @staticmethod
    def _check_history_transfer(connection, package_id, manifest_hash, records):
        from bilinote_runtime.snapshots import SnapshotError
        if not connection.execute("SELECT 1 FROM settings WHERE key='user_pause'").fetchone():
            raise SnapshotError('project_not_globally_paused')
        if connection.execute("SELECT 1 FROM jobs WHERE state='running' LIMIT 1").fetchone():
            raise SnapshotError('project_has_running_jobs')
        for record in records:
            existing = connection.execute('SELECT * FROM history_transfers WHERE task_id=?', (record['task_id'],)).fetchone()
            if existing:
                if existing['package_id'] != package_id or existing['manifest_hash'] != manifest_hash:
                    raise SnapshotError('project_history_conflict')
            elif connection.execute('SELECT 1 FROM runs WHERE task_id=?', (record['task_id'],)).fetchone():
                raise SnapshotError('project_history_conflict')

    def import_history_transfer(self, package_id, manifest_hash, records, files=(), relocation=None, *, image_gaps=()):
        with self._connection(write=True) as connection:
            self._check_history_transfer(connection, package_id, manifest_hash, records)
            connection.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('user_pause','true')")
            for record in records:
                if connection.execute('SELECT 1 FROM history_transfers WHERE task_id=?', (record['task_id'],)).fetchone():
                    continue
                task_id, generation = record['task_id'], record['generation']
                connection.execute('INSERT INTO runs(task_id,generation,cancelled,user_paused) VALUES(?,?,?,1)',
                    (task_id, generation, int(record['source_status'] == 'CANCELLED')))
                connection.execute('INSERT INTO history_transfers(task_id,package_id,manifest_hash,generation,source_status,reason,relocation) VALUES(?,?,?,?,?,?,?)',
                    (task_id, package_id, manifest_hash, generation, record['source_status'], record['reason'], json.dumps(relocation or {}, ensure_ascii=False)))
                if record['reason'] not in ('model_mapping_required', 'source_job_terminal'):
                    continue
                for job in record['jobs']:
                    if job['generation'] != generation:
                        continue
                    connection.execute('INSERT INTO jobs(task_id,generation,kind,payload,state,automatic_attempts,manual,message,created_at,updated_at,phase,checkpoint_saved) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                        (task_id, generation, job['kind'], json.dumps(job['payload'], ensure_ascii=False), job['state'],
                         job['automatic_attempts'], job['manual'], '', time.time(), time.time(), job['phase'], job['checkpoint_saved']))
            for asset in files:
                for owner in asset['owners']:
                    connection.execute('INSERT OR IGNORE INTO history_assets(task_id,path,sha256) VALUES(?,?,?)',
                                       (owner, 'backend/' + asset['path'], asset['sha256']))
            for gap in image_gaps:
                for owner in gap['owners']:
                    record = connection.execute('SELECT generation,reason FROM history_transfers WHERE task_id=? AND package_id=? AND manifest_hash=?',
                                                (owner, package_id, manifest_hash)).fetchone()
                    if record and record['reason'] != 'purged':
                        connection.execute('INSERT OR IGNORE INTO history_image_gaps(task_id,path,package_id,manifest_hash,generation,reason) VALUES(?,?,?,?,?,?)',
                            (owner, gap['path'], package_id, manifest_hash, record['generation'], gap['reason']))

    def history_image_gaps(self, task_id):
        """迁入缺图的持久归属，不依赖原迁移包或网络。"""
        with self._connection() as connection:
            return [dict(row) for row in connection.execute('SELECT * FROM history_image_gaps WHERE task_id=? ORDER BY path', (task_id,))]

    def history_assets(self, task_id, *, others=False):
        with self._connection() as connection:
            operator = '!=' if others else '='
            return [row[0] for row in connection.execute('SELECT DISTINCT path FROM history_assets WHERE task_id ' + operator + ' ?', (task_id,))]

    def history_transfer(self, task_id):
        with self._connection() as connection:
            row = connection.execute('SELECT * FROM history_transfers WHERE task_id=?', (task_id,)).fetchone()
            return dict(row) if row else None

    def confirm_history_transfer(self, package_id, manifest_hash):
        with self._connection(write=True) as connection:
            connection.execute('UPDATE history_transfers SET frontend_saved=1 WHERE package_id=? AND manifest_hash=?',
                               (package_id, manifest_hash))

    def bind_history_model(self, task_id, generation, binding):
        from bilinote_runtime.snapshots import SnapshotError
        with self._connection(write=True) as connection:
            row = connection.execute('SELECT * FROM history_transfers WHERE task_id=?', (task_id,)).fetchone()
            run = connection.execute('SELECT user_paused FROM runs WHERE task_id=? AND generation=?', (task_id, generation)).fetchone()
            running = connection.execute("SELECT 1 FROM jobs WHERE task_id=? AND generation=? AND state='running'", (task_id, generation)).fetchone()
            if (not row or row['generation'] != generation or not row['frontend_saved']
                    or row['reason'] not in ('model_mapping_required', 'ready') or not run or not run['user_paused'] or running):
                raise SnapshotError('history_model_binding_not_available')
            connection.execute("UPDATE history_transfers SET binding=?,reason='ready' WHERE task_id=?",
                               (json.dumps(binding, ensure_ascii=False), task_id))

    def enqueue_repair(self, task_id, generation, payload, manual=False):
        with self._connection(write=True) as connection:
            self._control_changed(connection, task_id)
            current = connection.execute(
                "SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0", (task_id, generation)
            ).fetchone()
            if not current:
                return None
            existing = connection.execute(
                "SELECT * FROM jobs WHERE task_id=? AND generation=? AND kind='repair'", (task_id, generation)
            ).fetchone()
            if existing:
                if manual and existing["state"] in ("failed", "interrupted"):
                    encoded = json.dumps(payload or json.loads(existing["payload"]), ensure_ascii=False)
                    connection.execute(
                        "UPDATE jobs SET state='queued',manual=1,payload=?,message='',updated_at=? WHERE id=?",
                        (encoded, time.time(), existing["id"]),
                    )
                value = self._row(connection.execute("SELECT * FROM jobs WHERE id=?", (existing["id"],)).fetchone())
                self._repair_budget(connection, value)
                return value
            now = time.time()
            cursor = connection.execute(
                "INSERT INTO jobs(task_id,generation,kind,payload,state,manual,created_at,updated_at) "
                "VALUES(?,?,'repair',?,'queued',?,?,?)",
                (task_id, generation, json.dumps(payload, ensure_ascii=False), int(manual), now, now),
            )
            value = self._row(connection.execute("SELECT * FROM jobs WHERE id=?", (cursor.lastrowid,)).fetchone())
            self._repair_budget(connection, value)
            return value

    def pause(self, reason):
        with self._connection(write=True) as connection:
            connection.execute(
                "INSERT INTO settings(key,value) VALUES('pause',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (json.dumps(reason, ensure_ascii=False),),
            )

    def resume(self):
        with self._connection(write=True) as connection:
            connection.execute("DELETE FROM settings WHERE key='pause'")

    def set_manual_pause(self, paused):
        """用户全局意图与媒体健康门禁独立，健康回调不能解除它。"""
        with self._connection(write=True) as connection:
            if paused:
                connection.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('user_pause','true')")
            else:
                connection.execute("DELETE FROM settings WHERE key='user_pause'")
            if self.note_repository is not None:
                for row in connection.execute("SELECT DISTINCT task_id FROM jobs WHERE state IN ('queued','running','interrupted')").fetchall():
                    self._control_changed(connection, row[0])

    @staticmethod
    def _pause_flags(connection, task_paused=False):
        settings = dict(connection.execute("SELECT key,value FROM settings WHERE key IN ('pause','user_pause')").fetchall())
        reasons = []
        if task_paused:
            reasons.append({"kind": "task_manual", "message": "此任务已手动暂停"})
        if "user_pause" in settings:
            reasons.append({"kind": "global_manual", "message": "全局队列已手动暂停"})
        if "pause" in settings:
            reasons.append(json.loads(settings["pause"]))
        return {"task_paused": bool(task_paused), "manual_paused": "user_pause" in settings,
                "environment_paused": "pause" in settings, "paused": bool(reasons),
                "reason": reasons[0] if reasons else None, "pause_reasons": reasons}

    def queue_snapshot(self):
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT j.state,COUNT(*) AS total FROM jobs j JOIN runs r ON "
                "j.task_id=r.task_id AND j.generation=r.generation AND r.cancelled=0 GROUP BY j.state"
            ).fetchall()
            flags = self._pause_flags(connection)
            control_counts = {}
            # 单次联表统计，避免健康轮询和每次派发逐篇查询整个历史。
            controls = connection.execute(
                "SELECT r.user_paused,g.state AS note_state,b.state AS repair_state FROM runs r "
                "LEFT JOIN jobs g ON g.task_id=r.task_id AND g.generation=r.generation AND g.kind='generate' "
                "LEFT JOIN jobs b ON b.task_id=r.task_id AND b.generation=r.generation AND b.kind='repair' "
                "WHERE r.cancelled=0"
            ).fetchall()
            for run in controls:
                state = run["repair_state"] if run["note_state"] == "succeeded" and run["repair_state"] in ("queued", "running", "interrupted") else run["note_state"]
                if state is None:
                    continue
                if state in ("queued", "running") and (flags["paused"] or run["user_paused"]):
                    state = "pausing" if state == "running" else "paused"
                control_counts[state] = control_counts.get(state, 0) + 1
            return {**flags, "counts": {row["state"]: row["total"] for row in rows},
                    "control_counts": control_counts}

    def apply_environment_health(self, resolver):
        """先持仓库锁再读取最新健康，环境更新不持运行时通知锁。"""
        with self._connection(write=True) as connection:
            before = connection.execute("SELECT value FROM settings WHERE key='pause'").fetchone()
            snapshot = resolver()
            if snapshot["status"] == "ok":
                connection.execute("DELETE FROM settings WHERE key='pause'")
            elif snapshot["error"]:
                connection.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('pause',?)",
                                   (json.dumps(snapshot["error"], ensure_ascii=False),))
            elif not connection.execute("SELECT 1 FROM settings WHERE key='pause'").fetchone():
                connection.execute("INSERT INTO settings(key,value) VALUES('pause',?)",
                                   (json.dumps({"kind": "checking", "message": "等待媒体工具首次验证"}, ensure_ascii=False),))
            after = connection.execute("SELECT value FROM settings WHERE key='pause'").fetchone()
            if self.note_repository is not None and (before[0] if before else None) != (after[0] if after else None):
                for row in connection.execute("SELECT DISTINCT task_id FROM jobs WHERE state IN ('queued','running','interrupted')").fetchall():
                    self._control_changed(connection, row[0])

    def has_runnable(self):
        """仅核对领取资格，不解析恢复请求，不对稳定暂停任务反复领取。"""
        with self._connection() as connection:
            if connection.execute("SELECT 1 FROM settings WHERE key IN ('pause','user_pause')").fetchone():
                return False
            return connection.execute(
                "SELECT 1 FROM jobs j JOIN runs r ON j.task_id=r.task_id AND j.generation=r.generation "
                "AND r.cancelled=0 AND r.user_paused=0 WHERE j.state='queued' "
                "AND (j.kind!='repair' OR j.manual=1 OR j.automatic_attempts<2) "
                "AND (j.kind!='repair' OR EXISTS (SELECT 1 FROM jobs g WHERE g.task_id=j.task_id "
                "AND g.generation=j.generation AND g.kind='generate' AND g.state='succeeded')) "
                + self._canonical_filter() + "LIMIT 1"
            ).fetchone() is not None

    def _canonical_filter(self):
        return ("AND EXISTS (SELECT 1 FROM note_runs nr JOIN note_records n ON n.id=nr.note_id "
                "WHERE nr.note_id=j.task_id AND nr.generation=j.generation AND nr.uncertain=0 "
                "AND (j.kind!='generate' OR nr.state='queued') "
                "AND n.trashed IS NULL AND NOT EXISTS (SELECT 1 FROM note_trash t WHERE t.note_id=n.id "
                "AND t.state IN ('waiting','capacity','archived'))) " if self.note_repository is not None else "")

    def claim(self):
        with self._connection(write=True) as connection:
            if connection.execute("SELECT 1 FROM settings WHERE key IN ('pause','user_pause')").fetchone():
                return None
            row = connection.execute(
                "SELECT j.* FROM jobs j JOIN runs r ON j.task_id=r.task_id AND "
                "j.generation=r.generation AND r.cancelled=0 AND r.user_paused=0 WHERE j.state='queued' "
                "AND (j.kind!='repair' OR j.manual=1 OR j.automatic_attempts<2) "
                "AND (j.kind!='repair' OR EXISTS (SELECT 1 FROM jobs g WHERE g.task_id=j.task_id "
                "AND g.generation=j.generation AND g.kind='generate' AND g.state='succeeded')) "
                + self._canonical_filter() + "ORDER BY CASE j.kind WHEN 'generate' THEN 0 ELSE 1 END,j.id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            attempts = row["automatic_attempts"] + int(row["kind"] == "repair" and not row["manual"])
            connection.execute(
                "UPDATE jobs SET state='running',automatic_attempts=?,updated_at=? WHERE id=?",
                (attempts, time.time(), row["id"]),
            )
            canonical_run = self.canonical_run(row["task_id"], row["generation"], connection)
            if canonical_run and row["kind"] == "generate":
                self.note_repository.set_run_state(canonical_run["id"], "running", connection=connection)
            elif canonical_run:
                self._control_changed(connection, row["task_id"])
                self._repair_budget(connection, row, automatic_attempts=attempts, state='running')
            return self._row(connection.execute("SELECT * FROM jobs WHERE id=?", (row["id"],)).fetchone())

    def set_phase(self, job_id, phase):
        """只记录有效代次的当前阶段，供暂停中与中断提示读取。"""
        with self._connection(write=True) as connection:
            connection.execute("UPDATE jobs SET phase=? WHERE id=? AND EXISTS (SELECT 1 FROM runs r "
                               "WHERE r.task_id=jobs.task_id AND r.generation=jobs.generation AND r.cancelled=0)",
                               (phase, job_id))
            job = connection.execute("SELECT task_id,generation FROM jobs WHERE id=?", (job_id,)).fetchone()
            run = self.canonical_run(job["task_id"], job["generation"], connection) if job else None
            if run is not None and run["state"] != "succeeded":
                self.note_repository.set_run_state(run["id"], run["state"], phase=phase, connection=connection)
            elif run is not None:
                self._control_changed(connection, job["task_id"])

    def mark_checkpoint_saved(self, job_id):
        with self._connection(write=True) as connection:
            connection.execute("UPDATE jobs SET checkpoint_saved=1 WHERE id=? AND EXISTS (SELECT 1 FROM runs r "
                               "WHERE r.task_id=jobs.task_id AND r.generation=jobs.generation AND r.cancelled=0)",
                               (job_id,))

    def finish(self, job_id, state, message="", payload=None):
        if state not in ("queued", "succeeded", "failed", "cancelled", "interrupted"):
            raise ValueError("无效作业终态")
        with self._connection(write=True) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return
            self._control_changed(connection, row["task_id"])
            canonical_run = self.canonical_run(row["task_id"], row["generation"], connection)
            if canonical_run and row["kind"] == "generate":
                from bilinote_runtime.note_repository.contracts import RepositoryError
                if canonical_run["state"] == "succeeded":
                    state = "succeeded"
                elif canonical_run["state"] == "cancelled":
                    state = "cancelled"
                elif state == "succeeded":
                    raise RepositoryError("publication_receipt_required")
                else:
                    if canonical_run["uncertain"]:
                        state = "interrupted"
                    self.note_repository.set_run_state(canonical_run["id"], "paused" if state in ("interrupted", "queued") else state,
                                                       connection=connection)
            if not connection.execute("SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0",
                                      (row["task_id"], row["generation"])).fetchone():
                state = "cancelled"
            if state == "queued" and row["kind"] == "repair" and (row["manual"] or row["automatic_attempts"] >= 2):
                state = "failed"
            if row['kind'] == 'repair':
                self._repair_budget(connection, row, state=state)
            encoded = json.dumps(payload, ensure_ascii=False) if payload is not None else row["payload"]
            connection.execute(
                "UPDATE jobs SET state=?,message=?,payload=?,updated_at=? WHERE id=?",
                (state, message, encoded, time.time(), job_id),
            )

    def is_current(self, task_id, generation):
        with self._connection() as connection:
            return bool(connection.execute(
                "SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0", (task_id, generation)
            ).fetchone())

    def cancel_task(self, task_id):
        return self.control_task(task_id, "cancel")

    def control_task(self, task_id, action, generation=None):
        """精确代次下逐项控制；取消幂等，不物理删除用户文件。"""
        if action not in ("pause", "resume", "cancel"):
            raise ValueError("无效任务操作")
        if generation is not None and (not isinstance(generation, int) or generation < 0):
            raise ValueError("生成代次必须为非负整数")
        with self._connection(write=True) as connection:
            if action != "cancel" and connection.execute("SELECT 1 FROM trash_holds WHERE task_id=?", (task_id,)).fetchone():
                return {"task_id": task_id, "status": "failed", "message": "回收中的任务不能继续或改写"}
            run = connection.execute("SELECT * FROM runs WHERE task_id=?", (task_id,)).fetchone()
            imported = connection.execute('SELECT * FROM history_transfers WHERE task_id=?', (task_id,)).fetchone()
            if action == 'resume' and imported and imported['generation'] == (run['generation'] if run else generation):
                if not imported['frontend_saved'] or imported['reason'] != 'ready':
                    return {"task_id": task_id, "generation": imported['generation'], "status": "failed",
                            "message": "迁入资料尚未保存、断点不可用或模型映射未确认；未恢复执行"}
            result = {"task_id": task_id, "generation": run["generation"] if run else generation,
                      "status": "success", "message": ""}
            if run and generation is not None and run["generation"] != generation:
                return {**result, "status": "failed", "message": "任务生成代次已变化，请刷新后重新确认"}
            canonical_run = self.canonical_run(task_id, run["generation"], connection) if run else None
            if canonical_run:
                self._control_changed(connection, task_id)
            if canonical_run and action == "resume" and canonical_run["uncertain"]:
                return {**result, "status": "failed", "message": "上次调用费用及结果不确定，未重新发送模型请求"}
            if action == "cancel":
                if canonical_run and canonical_run["state"] != "succeeded":
                    self.note_repository.set_run_state(canonical_run["id"], "cancelled", connection=connection)
                if not run:
                    connection.execute("INSERT INTO runs(task_id,generation,cancelled) VALUES(?,?,1)",
                                       (task_id, generation or 0))
                else:
                    connection.execute("UPDATE runs SET cancelled=1,user_paused=0 WHERE task_id=?", (task_id,))
                connection.execute("UPDATE jobs SET state='cancelled',updated_at=? WHERE task_id=? "
                                   "AND state IN ('queued','interrupted')", (time.time(), task_id))
                return {**result, "message": "取消已登记，活动阶段到安全边界停止"}
            if not run or run["cancelled"]:
                return {**result, "status": "skipped", "message": "任务不存在或已取消"}
            jobs = connection.execute("SELECT * FROM jobs WHERE task_id=? AND generation=?",
                                      (task_id, run["generation"])).fetchall()
            active = any(job["state"] in ("queued", "running", "interrupted") for job in jobs)
            if not active:
                return {**result, "status": "skipped", "message": "任务已结束，无待执行生成或补图"}
            if action == "pause":
                if run["user_paused"]:
                    return {**result, "status": "skipped", "message": "此任务已经手动暂停"}
                connection.execute("UPDATE runs SET user_paused=1 WHERE task_id=?", (task_id,))
                if canonical_run and canonical_run["state"] != "succeeded":
                    self.note_repository.set_run_state(canonical_run["id"], "pausing" if any(job["state"] == "running" for job in jobs) else "paused",
                                                       connection=connection)
                return {**result, "message": "暂停已登记，活动阶段结束后释放执行名额"}
            if not run["user_paused"] and not any(job["state"] == "interrupted" for job in jobs) and not (
                    canonical_run and canonical_run["state"] == "paused"):
                return {**result, "status": "skipped", "message": "此任务没有可解除的单独暂停或中断"}
            connection.execute("UPDATE runs SET user_paused=0 WHERE task_id=?", (task_id,))
            if canonical_run and canonical_run["state"] != "succeeded":
                self.note_repository.set_run_state(canonical_run["id"], "queued", connection=connection)
            connection.execute("UPDATE jobs SET state='queued',message='',updated_at=? "
                               "WHERE task_id=? AND generation=? AND state='interrupted'",
                               (time.time(), task_id, run["generation"]))
            return {**result, "message": "继续请求已受理。重新执行中断阶段可能重复计费；队列暂停状态可在生成页查看。"}

    def hold_for_trash(self, task_id, generation, operation_id):
        """先保留服务端队列身份，再取消；不把取消登记当作写入已停止。"""
        with self._connection(write=True) as connection:
            held = connection.execute("SELECT * FROM trash_holds WHERE task_id=?", (task_id,)).fetchone()
            if held:
                if held["operation_id"] != operation_id:
                    raise ValueError("任务已有其他回收操作")
                return json.loads(held["snapshot"])
            run = connection.execute("SELECT * FROM runs WHERE task_id=?", (task_id,)).fetchone()
            if run and run["generation"] != (generation or 0):
                raise ValueError("任务代次已变化")
            jobs = connection.execute("SELECT * FROM jobs WHERE task_id=? AND generation=?",
                                      (task_id, run["generation"] if run else generation)).fetchall()
            snapshot = {"run": dict(run) if run else None, "jobs": [dict(row) for row in jobs]}
            connection.execute("INSERT INTO trash_holds VALUES(?,?,?)",
                               (task_id, operation_id, json.dumps(snapshot, ensure_ascii=False)))
            if run:
                connection.execute("UPDATE runs SET cancelled=1,user_paused=1 WHERE task_id=?", (task_id,))
            else:
                connection.execute("INSERT INTO runs(task_id,generation,cancelled,user_paused) VALUES(?,?,1,1)",
                                   (task_id, generation or 0))
            connection.execute("UPDATE jobs SET state='cancelled',updated_at=? WHERE task_id=? "
                               "AND state IN ('queued','interrupted')", (time.time(), task_id))
            return snapshot

    def restore_from_trash(self, task_id, operation_id, completed_generation=None):
        """仅恢复原队列身份；未完成作业保持单独暂停，绝不自动领取。"""
        with self._connection(write=True) as connection:
            held = connection.execute("SELECT * FROM trash_holds WHERE task_id=?", (task_id,)).fetchone()
            if not held:
                return
            if held["operation_id"] != operation_id:
                raise ValueError("回收操作不匹配")
            saved = json.loads(held["snapshot"])
            if "run" not in saved:
                raise ValueError("任务已永久清理，不能恢复队列")
            run = saved["run"]
            current = connection.execute("SELECT * FROM runs WHERE task_id=?", (task_id,)).fetchone()
            if not current or (run and current["generation"] != run["generation"]):
                raise ValueError("恢复身份冲突")
            if connection.execute("SELECT 1 FROM jobs WHERE task_id=? AND state='running'", (task_id,)).fetchone():
                raise ValueError("任务仍在收尾")
            if run is None:
                connection.execute("DELETE FROM runs WHERE task_id=?", (task_id,))
            else:
                connection.execute("UPDATE runs SET cancelled=?,user_paused=1 WHERE task_id=?",
                                   (run["cancelled"], task_id))
                for job in saved["jobs"]:
                    state = job["state"]
                    if job["kind"] == "generate" and completed_generation == run["generation"]:
                        state = "succeeded"
                    elif state in ("queued", "running", "interrupted"):
                        state = "queued"
                    connection.execute("UPDATE jobs SET state=?,message=?,updated_at=? WHERE id=?",
                                       (state, job["message"], time.time(), job["id"]))
            connection.execute("DELETE FROM trash_holds WHERE task_id=?", (task_id,))

    def finalize_trash(self, task_id, operation_id):
        """永久清理后只留防迟到写入的身份墓碑，不重复保存原请求。"""
        with self._connection(write=True) as connection:
            connection.execute("UPDATE trash_holds SET snapshot='{}' WHERE task_id=? AND operation_id=?",
                               (task_id, operation_id))
            if connection.execute("SELECT 1 FROM trash_holds WHERE task_id=? AND operation_id=?", (task_id, operation_id)).fetchone():
                connection.execute("DELETE FROM jobs WHERE task_id=?", (task_id,))
                connection.execute('DELETE FROM history_assets WHERE task_id=?', (task_id,))
                connection.execute('DELETE FROM history_image_gaps WHERE task_id=?', (task_id,))
                connection.execute("UPDATE history_transfers SET binding=NULL,reason='purged' WHERE task_id=?", (task_id,))

    def park(self, job_id, message="安全边界暂停"):
        """正常挂起作业释放名额，不消耗自动补图的失败预算。"""
        with self._connection(write=True) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or row["state"] != "running":
                return
            self._control_changed(connection, row["task_id"])
            current = connection.execute("SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0",
                                         (row["task_id"], row["generation"])).fetchone()
            attempts = max(0, row["automatic_attempts"] - int(row["kind"] == "repair" and not row["manual"]))
            connection.execute("UPDATE jobs SET state=?,message=?,automatic_attempts=?,updated_at=? WHERE id=?",
                               ("queued" if current else "cancelled", message, attempts, time.time(), job_id))
            run = self.canonical_run(row["task_id"], row["generation"], connection)
            if run is not None and row["kind"] == "generate" and run["state"] != "succeeded":
                self.note_repository.set_run_state(run["id"], "paused" if current else "cancelled", connection=connection)
            elif run is not None:
                self._repair_budget(connection, row, automatic_attempts=attempts, state='queued' if current else 'cancelled')

    def recover_interrupted(self):
        with self._connection(write=True) as connection:
            rows = connection.execute("SELECT * FROM jobs WHERE state='running'").fetchall()
            for row in rows:
                state = "interrupted"
                run = self.canonical_run(row["task_id"], row["generation"], connection)
                if run and run["state"] == "succeeded" and row["kind"] == "generate":
                    state = "succeeded"
                connection.execute(
                    "UPDATE jobs SET state=?,message='程序中断，请手动继续已保存进度',updated_at=? WHERE id=?",
                    (state, time.time(), row["id"]),
                )
            return [self._row(row) for row in rows if row["kind"] == "generate"]

    def task_snapshot(self, task_id):
        with self._connection() as connection:
            return self._task_snapshot(connection, task_id)

    def task_snapshots(self, task_ids):
        with self._connection() as connection:
            return {task_id: self._task_snapshot(connection, task_id) for task_id in task_ids}

    def _task_snapshot(self, connection, task_id):
        run = connection.execute("SELECT * FROM runs WHERE task_id=?", (task_id,)).fetchone()
        if not run:
            return None
        jobs = connection.execute("SELECT kind,state,phase,message,automatic_attempts,manual FROM jobs WHERE task_id=? AND generation=?",
                                  (task_id, run["generation"])).fetchall()
        indexed = {row["kind"]: self._row(row) for row in jobs}
        note, repair = indexed.get("generate", {}), indexed.get("repair")
        flags = self._pause_flags(connection, run["user_paused"])
        active = note
        if note.get("state") == "succeeded" and repair and repair["state"] in ("queued", "running", "interrupted"):
            active = repair
        state = active.get("state")
        imported = connection.execute('SELECT * FROM history_transfers WHERE task_id=? AND generation=?',
                                      (task_id, run['generation'])).fetchone()
        resume_allowed = not imported or bool(imported['frontend_saved'] and imported['reason'] == 'ready')
        canonical = self.canonical_run(task_id, run['generation'], connection)
        if canonical:
            blocked = bool(canonical['uncertain']) or connection.execute(
                "SELECT 1 FROM note_trash WHERE note_id=? AND state IN ('waiting','capacity','archived')", (task_id,)).fetchone() is not None
            resume_allowed = resume_allowed and not blocked
            if canonical['state'] == 'paused':
                flags = self._pause_flags(connection, True)
            if blocked:
                flags = {**flags, 'paused': True}
        if run["cancelled"]:
            control_state = "cancelled"
        elif state == "interrupted":
            control_state = "interrupted"
        elif flags["paused"] and state in ("queued", "running"):
            control_state = "pausing" if state == "running" else "paused"
        else:
            control_state = state
        return {"generation": run["generation"], "cancelled": bool(run["cancelled"]),
                "state": note.get("state"), "message": note.get("message", ""), **flags,
                "control_state": control_state, "active_kind": active.get("kind"), "phase": active.get("phase", ""), "repair": repair,
                "can_pause": not run["cancelled"] and not flags["task_paused"] and state in ("queued", "running", "interrupted"),
                "can_resume": not run["cancelled"] and state in ("queued", "running", "interrupted")
                              and bool(flags["task_paused"] or state == "interrupted") and resume_allowed}

    def get_job(self, task_id, generation, kind="generate"):
        with self._connection() as connection:
            return self._row(connection.execute(
                "SELECT * FROM jobs WHERE task_id=? AND generation=? AND kind=?", (task_id, generation, kind)
            ).fetchone())

    def freeze_runtime_config(self, job_id, config):
        """旧排队请求首次执行时冻结实际配置，后续继续不重新读取设置。"""
        from app.services.task_control_state import TaskCancelled
        with self._connection(write=True) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row or not connection.execute("SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0",
                                                (row["task_id"], row["generation"])).fetchone():
                raise TaskCancelled("请求已取消或代次失效")
            payload = json.loads(row["payload"])
            if "_transcriber_config" not in payload:
                payload["_transcriber_config"] = config
                connection.execute("UPDATE jobs SET payload=? WHERE id=?",
                                   (json.dumps(payload, ensure_ascii=False), job_id))
            return payload

    def recover_saved_results(self, output_dir):
        """结果已原子落盘而进程在登记终态前退出时，不把完成结果误判为中断。"""
        with self._connection(write=True) as connection:
            rows = connection.execute("SELECT * FROM jobs WHERE state='running' AND kind='generate'").fetchall()
            for row in rows:
                try:
                    result = json.loads((Path(output_dir) / f"{row['task_id']}.json").read_text(encoding="utf-8"))
                    if result.get("generation") != row["generation"] or not result.get("markdown"):
                        continue
                    connection.execute("UPDATE jobs SET state='succeeded',updated_at=? WHERE id=?", (time.time(), row["id"]))
                    completion = result.get("completion") or {}
                    if completion.get("status") == "partial":
                        now = time.time()
                        connection.execute(
                            "INSERT OR IGNORE INTO jobs(task_id,generation,kind,payload,state,created_at,updated_at) "
                            "VALUES(?,?,'repair','{}','queued',?,?)", (row["task_id"], row["generation"], now, now),
                        )
                except (OSError, ValueError):
                    continue

    @contextmanager
    def current_guard(self, task_id, generation):
        """小范围结果提交与取消共享事务，消除先检查后写入的竞态。"""
        with self._connection(write=True) as connection:
            current = connection.execute(
                "SELECT 1 FROM runs WHERE task_id=? AND generation=? AND cancelled=0", (task_id, generation)
            ).fetchone()
            yield bool(current)
