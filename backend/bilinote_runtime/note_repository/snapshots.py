"""固定已提交元数据及资源闭包，构包期间不持有全程写锁。"""

import json

from .contracts import PACKAGE_FORMAT, PACKAGE_FORMAT_V2, PROFILES, RepositoryError, canonical, identity
from .operations import Operations
from .provenance import SOURCE_KEYS, SOURCE_TABLES


TABLES_V1 = {
    "notes": "note_records", "revisions": "note_revisions", "runs": "note_runs",
    "resources": "note_resources", "references": "note_resource_refs", "stages": "note_stages",
    "calls": "note_calls", "groups": "note_groups", "memberships": "note_memberships",
    "reading": "note_reading", "drafts": "note_drafts", "conversations": "note_conversations",
    "messages": "note_messages", "receipts": "note_receipts", "trash": "note_trash",
}
TABLES = {**TABLES_V1, **SOURCE_TABLES}
KEYS = {
    "notes": ("id",), "revisions": ("id",), "runs": ("id",), "resources": ("id",),
    "references": ("owner_kind", "owner_id", "resource_id", "purpose"), "stages": ("run_id", "stage"),
    "calls": ("id",), "groups": ("id",), "memberships": ("note_id",),
    "reading": ("note_id", "revision_id", "kind"), "drafts": ("note_id", "revision_id", "kind"),
    "conversations": ("id",), "messages": ("id",), "receipts": ("id",), "trash": ("id",),
    **SOURCE_KEYS,
}


def record_key(family, row):
    return canonical([row[key] for key in KEYS[family]])


class Snapshots:
    def __init__(self, repository):
        self.repository = repository
        self.database = repository.database
        self.operations = Operations(repository)

    def capture(self, *, note_ids=None, profile="complete", operation_id=None):
        if profile not in PROFILES:
            raise RepositoryError("invalid_profile", 422)
        if note_ids is not None and (not isinstance(note_ids, list) or len(set(note_ids)) != len(note_ids)):
            raise RepositoryError("invalid_selection", 422)
        operation = self.operations.begin("export", {"note_ids": note_ids, "profile": profile}, operation_id=operation_id)
        operation_id = operation["id"]
        with self.database.transaction() as connection:
            operation = self.operations.get(operation_id, connection)
            if operation["state"] in ("cancelling", "cancelled"):
                from .operations import OperationCancelled
                raise OperationCancelled()
            if operation["phase"] != "queued":
                return operation
            selected = ([row[0] for row in connection.execute("SELECT id FROM note_records " +
                         ("WHERE head IS NOT NULL AND trashed IS NULL " if profile == "results" else "") + "ORDER BY id")]
                        if note_ids is None else [identity(value) for value in note_ids])
            family_rows = {family: [] for family in TABLES}
            revision_ids, run_ids, conversation_ids, group_ids = set(), set(), set(), set()
            for note_id in selected:
                note = dict(self.repository._note(connection, note_id, include_trash=profile == "complete"))
                if profile == "results" and not note["head"]:
                    raise RepositoryError("revision_unavailable")
                family_rows["notes"].append(note)
                revisions = connection.execute("SELECT * FROM note_revisions WHERE note_id=? " +
                                               ("AND id=? " if profile == "results" else "") + "ORDER BY ordinal",
                                               (note_id, note["head"]) if profile == "results" else (note_id,)).fetchall()
                for row in revisions:
                    value = dict(row)
                    if profile == "results":
                        value["run_id"] = None
                        value["parent"] = None
                    family_rows["revisions"].append(value)
                    revision_ids.add(value["id"])
                member = connection.execute("SELECT * FROM note_memberships WHERE note_id=?", (note_id,)).fetchone()
                if member:
                    family_rows["memberships"].append(dict(member))
                    if member["group_id"]:
                        group_ids.add(member["group_id"])
                origins = [dict(row) for row in connection.execute("SELECT * FROM note_provenance WHERE note_id=?", (note_id,))]
                family_rows["provenance"].extend(origins)
                if profile == "complete":
                    for origin in origins:
                        family_rows["source_details"].extend(dict(row) for row in connection.execute(
                            "SELECT * FROM note_source_details WHERE source_id=? AND task_id=? AND snapshot_id=?",
                            (origin["source_id"], origin["task_id"], origin["snapshot_id"])))
                if profile == "complete":
                    for family in ("runs", "reading", "drafts", "conversations", "trash"):
                        rows = [dict(row) for row in connection.execute(f"SELECT * FROM {TABLES[family]} WHERE note_id=?", (note_id,))]
                        family_rows[family].extend(rows)
                        if family == "runs":
                            run_ids.update(row["id"] for row in rows)
                        if family == "conversations":
                            conversation_ids.update(row["id"] for row in rows)
            for run_id in sorted(run_ids):
                for family in ("stages", "calls"):
                    family_rows[family].extend(dict(row) for row in connection.execute(f"SELECT * FROM {TABLES[family]} WHERE run_id=?", (run_id,)))
            for revision_id in sorted(revision_ids):
                family_rows["resource_maps"].extend(dict(row) for row in connection.execute(
                    "SELECT * FROM note_resource_maps WHERE revision_id=?", (revision_id,)))
            if note_ids is None and profile == "complete":
                family_rows["source_deletions"] = [dict(row) for row in connection.execute("SELECT * FROM note_source_deletions")]
            for conversation_id in sorted(conversation_ids):
                family_rows["messages"].extend(dict(row) for row in connection.execute("SELECT * FROM note_messages WHERE conversation_id=?", (conversation_id,)))
            if note_ids is None and profile == "complete":
                family_rows["groups"] = [dict(row) for row in connection.execute("SELECT * FROM note_groups")]
            else:
                family_rows["groups"] = [dict(connection.execute("SELECT * FROM note_groups WHERE id=?", (value,)).fetchone()) for value in sorted(group_ids)]
            resources = set()
            for kind, owners in (("revision", revision_ids), ("run", run_ids),
                                 ("note", selected)):
                for owner in owners:
                    for row in connection.execute("SELECT * FROM note_resource_refs WHERE owner_kind=? AND owner_id=?", (kind, owner)):
                        if kind == "note" and profile != "complete" and row["purpose"] != "cover":
                            continue
                        family_rows["references"].append(dict(row))
                        resources.add(row["resource_id"])
            for resource_id in sorted(resources):
                row, _ = self.repository.resources.require(connection, resource_id, verify=False)
                # 路径由新仓库重建，资料包中不传递源机器的物理位置。
                row.pop("path")
                family_rows["resources"].append(row)
                connection.execute("INSERT INTO note_resource_refs VALUES('operation',?,?,'snapshot')", (operation_id, resource_id))
            if profile == "complete":
                for row in connection.execute("SELECT * FROM note_receipts"):
                    result = json.loads(row["result"])
                    if isinstance(result, dict) and (result.get("note_id") in selected or result.get("run_id") in run_ids):
                        family_rows["receipts"].append(dict(row))
            # 导出也验证已声明记录，而不是把源库损坏封装成一个“成功”资料包。
            from .importer import Imports
            Imports(self.repository)._validate(family_rows, connection, profile)
            package_format = PACKAGE_FORMAT_V2 if any(family_rows[family] for family in SOURCE_TABLES) else PACKAGE_FORMAT
            counts = {}
            for family, rows in family_rows.items():
                if package_format == PACKAGE_FORMAT and family not in TABLES_V1:
                    continue
                counts[family] = len(rows)
                for row in rows:
                    connection.execute("INSERT INTO note_snapshot_rows VALUES(?,?,?,?)",
                                       (operation_id, family, record_key(family, row), canonical(row)))
            self.operations.update(operation_id, state="ready", phase="snapshot", progress={
                "counts": counts, "source_sequence": self.repository.sequence(connection), "profile": profile,
                "notes": len(selected), "resources": len(resources), "package_format": package_format}, connection=connection)
            self.repository.fault("snapshot_before_commit")
            return self.operations.get(operation_id, connection)
