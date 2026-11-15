"""回收只改变统一仓库可见性；原资源由同一引用账本保护。"""

import json
from contextlib import closing

from .contracts import RepositoryError, canonical, identity, internal_identity


class Trash:
    def __init__(self, repository, *, quota_bytes=5 * 1024 ** 3, retention_seconds=30 * 86400):
        self.repository = repository
        self.database = repository.database
        self.quota_bytes = quota_bytes
        self.retention_seconds = retention_seconds

    def _item(self, connection, item_id):
        row = connection.execute("SELECT * FROM note_trash WHERE id=?", (identity(item_id),)).fetchone()
        if row is None:
            raise RepositoryError("trash_unavailable", 404)
        result = dict(row)
        result["snapshot"] = json.loads(result["snapshot"])
        payload = connection.execute("SELECT payload FROM note_revisions WHERE id=(SELECT head FROM note_records WHERE id=?)", (result['note_id'],)).fetchone()
        result['title'] = json.loads(payload[0]).get('audio_meta', {}).get('title', '') if payload else ''
        result['logical_bytes'] = self.logical_bytes(connection, only_note=result['note_id'])
        return result

    def item(self, item_id):
        with closing(self.database.connect()) as connection:
            return self._item(connection, item_id)

    def logical_bytes(self, connection, extra_note=None, only_note=None):
        notes = {only_note} if only_note else {row[0] for row in connection.execute("SELECT id FROM note_records WHERE trashed IS NOT NULL")}
        if extra_note:
            notes.add(extra_note)
        size, resources = 0, set()
        for note_id in notes:
            for row in connection.execute("SELECT id,payload FROM note_revisions WHERE note_id=?", (note_id,)):
                size += len(row["payload"].encode("utf-8"))
                resources.update(value[0] for value in connection.execute(
                    "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (row["id"],)))
            for run in connection.execute("SELECT id FROM note_runs WHERE note_id=?", (note_id,)):
                resources.update(value[0] for value in connection.execute(
                    "SELECT resource_id FROM note_resource_refs WHERE owner_kind='run' AND owner_id=?", (run[0],)))
            # 计入全部直接业务文本；这是逻辑量，不声称涵盖SQLite页和索引开销。
            for query in ("SELECT request AS value FROM note_runs WHERE note_id=?",
                          "SELECT payload AS value FROM note_provenance WHERE note_id=?",
                          "SELECT d.payload AS value FROM note_source_details d JOIN note_provenance p USING(source_id,task_id,snapshot_id) WHERE p.note_id=?",
                          "SELECT value FROM note_reading WHERE note_id=?", "SELECT value FROM note_drafts WHERE note_id=?",
                          "SELECT s.payload AS value FROM note_stages s JOIN note_runs r ON s.run_id=r.id WHERE r.note_id=?",
                          "SELECT COALESCE(c.result,'') || c.usage AS value FROM note_calls c JOIN note_runs r ON c.run_id=r.id WHERE r.note_id=?",
                          "SELECT m.payload AS value FROM note_messages m JOIN note_conversations c ON m.conversation_id=c.id WHERE c.note_id=?"):
                size += sum(len(row[0].encode('utf-8')) for row in connection.execute(query, (note_id,)))
            resources.update(value[0] for value in connection.execute(
                "SELECT resource_id FROM note_resource_refs WHERE owner_kind='note' AND owner_id=?", (note_id,)))
        for resource_id in resources:
            row = connection.execute("SELECT bytes FROM note_resources WHERE id=?", (resource_id,)).fetchone()
            if row:
                size += row[0]
        # 这是逻辑保留量，不冒称独占磁盘占用或清空后可释放量。
        return size

    def archive(self, note_id, *, item_id=None, confirm_capacity=False,
                expected_head=None, expected_generation=None, check_identity=False, connection=None):
        item_id = identity(item_id)
        with self.repository.activities.guard, self.database.transaction(connection) as connection:
            existing = connection.execute("SELECT * FROM note_trash WHERE id=?", (item_id,)).fetchone()
            if existing:
                if existing["note_id"] != note_id:
                    raise RepositoryError("idempotency_conflict")
                if existing["state"] in ("archived", "restored"):
                    return self._item(connection, item_id)
                if existing["state"] == "cancelled":
                    raise RepositoryError("trash_cancelled")
            note = self.repository._note(connection, note_id)
            run = connection.execute("SELECT generation FROM note_runs WHERE note_id=? ORDER BY generation DESC LIMIT 1", (note_id,)).fetchone()
            generation = run[0] if run else 0
            if existing is None and check_identity and (note["head"] != expected_head or generation != expected_generation):
                raise RepositoryError("note_identity_changed")
            membership = connection.execute("SELECT * FROM note_memberships WHERE note_id=?", (note_id,)).fetchone()
            snapshot = {"head": note["head"], "generation": generation, "membership": dict(membership) if membership else None}
            now = self.repository.clock()
            if existing is None:
                other = connection.execute("SELECT id FROM note_trash WHERE note_id=? AND state IN ('waiting','capacity','archived')", (note_id,)).fetchone()
                if other:
                    raise RepositoryError("note_recycling")
                connection.execute("INSERT INTO note_trash VALUES(?,?,'waiting',?,?,?,NULL)",
                                   (item_id, note_id, canonical(snapshot), now, now + self.retention_seconds))
            # 排队也须停派发；取消回收或恢复后只能明确继续，不自动启动生成。
            paused = connection.execute("UPDATE note_runs SET state='paused' WHERE note_id=? AND state='queued'", (note_id,)).rowcount
            if paused:
                sequence = self.database.changed(connection)
                connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, note_id))
            active = connection.execute("SELECT id FROM note_runs WHERE note_id=? AND state IN ('running','pausing')", (note_id,)).fetchall()
            if active or self.repository.activities.busy(note_id):
                connection.execute("UPDATE note_runs SET state='pausing' WHERE note_id=? AND state='running'", (note_id,))
                return self._item(connection, item_id)
            if self.logical_bytes(connection, note_id) > self.quota_bytes and not confirm_capacity:
                connection.execute("UPDATE note_trash SET state='capacity' WHERE id=?", (item_id,))
                return self._item(connection, item_id)
            connection.execute("UPDATE note_trash SET state='archived',snapshot=?,created=?,expires=? WHERE id=?",
                               (canonical(snapshot), now, now + self.retention_seconds, item_id))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET trashed=?,sequence=? WHERE id=?", (now, sequence, note_id))
            self.repository.fault("trash_before_commit")
            return self._item(connection, item_id)

    def restore(self, item_id, *, target_group=None, group_confirmed=False):
        with self.database.transaction() as connection:
            item = self._item(connection, item_id)
            if item["state"] == "restored":
                return item
            if item["state"] != "archived":
                raise RepositoryError("trash_not_settled")
            note = self.repository._note(connection, item["note_id"], include_trash=True)
            if note["trashed"] is None:
                raise RepositoryError("restore_conflict")
            previous = item["snapshot"].get("membership")
            old_group = previous["group_id"] if previous else None
            exists = old_group is None or connection.execute("SELECT 1 FROM note_groups WHERE id=?", (old_group,)).fetchone()
            if not exists and group_confirmed is not True:
                raise RepositoryError("restore_group_required")
            group = target_group if group_confirmed else old_group
            if group is not None and not connection.execute("SELECT 1 FROM note_groups WHERE id=?", (identity(group),)).fetchone():
                raise RepositoryError("group_unavailable")
            position = previous["position"] if previous and group == old_group else connection.execute(
                "SELECT COALESCE(MAX(position),-1)+1 FROM note_memberships WHERE group_id IS ?", (group,)).fetchone()[0]
            connection.execute("UPDATE note_memberships SET position=position+1 WHERE group_id IS ? AND position>=? AND note_id<>?",
                               (group, position, item["note_id"]))
            automatic = previous.get("automatic", 0) if previous and not group_confirmed else 0
            connection.execute("INSERT INTO note_memberships VALUES(?,?,?,?) ON CONFLICT(note_id) DO UPDATE "
                               "SET group_id=excluded.group_id,position=excluded.position,automatic=excluded.automatic", (item["note_id"], group, position, automatic))
            connection.execute("UPDATE note_runs SET state='paused' WHERE note_id=? AND state NOT IN ('succeeded','cancelled')", (item["note_id"],))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET trashed=NULL,sequence=? WHERE id=?", (sequence, item["note_id"]))
            connection.execute("UPDATE note_trash SET state='restored' WHERE id=?", (item_id,))
            self.repository.fault("restore_before_commit")
            return self._item(connection, item_id)

    def purge(self, item_id, *, operation_id, confirmed=False, connection=None):
        if confirmed is not True:
            raise RepositoryError("confirmation_required")
        request = {"item_id": identity(item_id)}
        with self.repository.activities.guard, self.database.transaction(connection) as connection:
            saved = self.repository.receipt(connection, operation_id, "purge", request)
            if saved is not None:
                return saved
            item = self._item(connection, item_id)
            if item["state"] != "archived":
                raise RepositoryError("trash_not_settled")
            note_id = item["note_id"]
            if self.repository.activities.busy(note_id):
                raise RepositoryError("activity_not_settled")
            if connection.execute("SELECT 1 FROM note_runs WHERE note_id=? AND state IN ('running','pausing')", (note_id,)).fetchone():
                raise RepositoryError("activity_not_settled")
            if self.repository.scheduler is not None:
                self.repository.scheduler.forget_note(connection, note_id)
            origins = connection.execute("SELECT DISTINCT source_id,task_id FROM note_provenance WHERE note_id=?", (note_id,)).fetchall()
            for origin in origins:
                connection.execute("DELETE FROM note_source_details WHERE source_id=? AND task_id=?", (origin[0], origin[1]))
            connection.execute("DELETE FROM note_provenance WHERE note_id=?", (note_id,))
            connection.execute("DELETE FROM note_resource_maps WHERE revision_id IN (SELECT id FROM note_revisions WHERE note_id=?)", (note_id,))
            for row in connection.execute("SELECT id FROM note_conversations WHERE note_id=?", (note_id,)).fetchall():
                connection.execute("DELETE FROM note_messages WHERE conversation_id=?", (row[0],))
            connection.execute("DELETE FROM note_conversations WHERE note_id=?", (note_id,))
            for family in ("reading", "drafts", "memberships"):
                connection.execute(f"DELETE FROM note_{family} WHERE note_id=?", (note_id,))
            for kind, table in (("run", "note_runs"), ("revision", "note_revisions")):
                for row in connection.execute(f"SELECT id FROM {table} WHERE note_id=?", (note_id,)).fetchall():
                    connection.execute("DELETE FROM note_resource_refs WHERE owner_kind=? AND owner_id=?", (kind, row[0]))
                    if kind == "run":
                        connection.execute("INSERT OR REPLACE INTO note_workspace_cleanup VALUES(?,?,'ready')", (row[0], note_id))
                        connection.execute("DELETE FROM note_calls WHERE run_id=?", (row[0],))
                        connection.execute("DELETE FROM note_stages WHERE run_id=?", (row[0],))
                connection.execute(f"DELETE FROM {table} WHERE note_id=?", (note_id,))
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='note' AND owner_id=?", (note_id,))
            connection.execute("DELETE FROM note_trash WHERE note_id=?", (note_id,))
            connection.execute("DELETE FROM note_records WHERE id=?", (note_id,))
            connection.execute("DELETE FROM repository_meta WHERE key=?", ("cover-failure:" + note_id,))
            sequence = self.database.changed(connection)
            connection.execute("INSERT INTO note_deletions VALUES(?,?) ON CONFLICT(note_id) DO UPDATE SET sequence=excluded.sequence", (note_id, sequence))
            for origin in origins:
                connection.execute("INSERT INTO note_source_deletions VALUES(?,?,?,?) ON CONFLICT(source_id,task_id) DO UPDATE SET sequence=excluded.sequence",
                                   (origin[0], origin[1], note_id, sequence))
            connection.execute("INSERT OR REPLACE INTO note_index_cleanup VALUES(?,'ready')", (note_id,))
            result = {"note_id": note_id, "purged": True, "physical_bytes_released": 0,
                      "sequence": sequence}
            self.repository.save_receipt(connection, operation_id, "purge", request, result)
            self.repository.fault("purge_before_commit")
            return result

    def capacity(self, item_id, *, permanent=False, operation_id=None):
        """容量选择只作用于原项；取消不恢复派发，永久删除与移除历史共同提交。"""
        with self.repository.activities.guard, self.database.transaction() as connection:
            if permanent:
                request = {"item_id": identity(item_id)}
                saved = self.repository.receipt(connection, operation_id, "purge", request)
                if saved is not None:
                    return saved
            item = self._item(connection, item_id)
            if not permanent and item["state"] == "cancelled":
                return item
            if item["state"] != "capacity":
                raise RepositoryError("capacity_not_pending")
            if not permanent:
                connection.execute("UPDATE note_trash SET state='cancelled' WHERE id=?", (item_id,))
                sequence = self.database.changed(connection)
                connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, item["note_id"]))
                return self._item(connection, item_id)
            self.archive(item["note_id"], item_id=item_id, confirm_capacity=True, connection=connection)
            return self.purge(item_id, operation_id=operation_id, confirmed=True, connection=connection)

    def maintain(self):
        """只由活动应用明确维护；逐项结果保留，不在关闭后另启任务。"""
        outcomes = []
        for item in self.list()["items"]:
            try:
                if item["state"] == "waiting":
                    self.archive(item["note_id"], item_id=item["id"])
                elif item["state"] == "archived" and item["expires"] <= self.repository.clock():
                    self.purge(item["id"], operation_id=internal_identity("expiry", item["id"]), confirmed=True)
            except RepositoryError as error:
                outcomes.append({"id": item["id"], "error": error.code})
            except OSError:
                outcomes.append({"id": item["id"], "error": "save_not_confirmed"})
        released = 0
        from .indexes import trim_indexes
        indexes = trim_indexes(self.repository)
        outcomes.extend(indexes['unconfirmed'])
        from .archive import Archives
        exchanges = Archives(self.repository).trim_intermediates()
        outcomes.extend(exchanges['unconfirmed'])
        temporary = {"deleted_file_bytes": 0, "unconfirmed": []}
        try:
            from .workspaces import Workspaces
            temporary = Workspaces(self.repository).trim()
            outcomes.extend(temporary['unconfirmed'])
            released = sum(item["physical_bytes_released"] for item in self.repository.resources.collect(before=self.repository.clock()))
        except RepositoryError as error:
            outcomes.append({"id": "resources", "error": error.code})
        except OSError:
            outcomes.append({"id": "resources", "error": "cleanup_not_confirmed"})
        return {**self.list(), "unconfirmed": outcomes, "physical_bytes_released": released,
                "temporary_file_bytes_deleted": temporary['deleted_file_bytes'] + exchanges['temporary_file_bytes_deleted'],
                "removed_index_notes": indexes['removed_index_notes']}

    def list(self):
        with closing(self.database.connect()) as connection:
            return {"items": [self._item(connection, row[0]) for row in connection.execute("SELECT id FROM note_trash WHERE state NOT IN ('restored','cancelled') ORDER BY created DESC,id")],
                    "logical_bytes": self.logical_bytes(connection), "quota_bytes": self.quota_bytes}
