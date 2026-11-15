"""隔离预检、资源准备与整批原子发布；不自动执行任何迁入任务。"""

import json
import os
import re
from contextlib import closing

from .archive import file_digest, operation_path
from .contracts import RepositoryError, canonical, digest, identity, internal_identity, number, public_request, revision_payload, require_public_metadata, strict_json
from .operations import Operations
from .package_reader import PackageReader
from .paths import sync_directory
from .snapshots import KEYS, TABLES, record_key


class Imports:
    def __init__(self, repository):
        self.repository = repository
        self.database = repository.database
        self.operations = Operations(repository)

    def create(self, operation_id=None):
        return self.operations.begin("import", {}, operation_id=operation_id)

    def upload(self, operation_id, stream):
        operation = self.operations.get(operation_id)
        if operation["kind"] != "import" or operation["state"] not in ("queued", "interrupted", "failed"):
            raise RepositoryError("operation_not_ready")
        self.operations.claim(operation_id, "uploading", state="uploading")
        temporary = operation_path(self.repository, operation_id, "input.part")
        target = operation_path(self.repository, operation_id, "input.zip")
        temporary.parent.mkdir(parents=True, exist_ok=True)
        try:
            if temporary.exists():
                temporary.unlink()
            size = 0
            with temporary.open("xb") as destination:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    self.operations.check(operation_id)
                    if self.repository.resources.free_bytes() < 2 * 1024 ** 3 + len(chunk):
                        raise RepositoryError("disk_space", 507)
                    destination.write(chunk)
                    size += len(chunk)
                destination.flush()
                os.fsync(destination.fileno())
            sha, size = file_digest(temporary)
            if target.exists():
                if file_digest(target) != (sha, size):
                    raise RepositoryError("idempotency_conflict")
                temporary.unlink()
            else:
                temporary.replace(target)
                sync_directory(target.parent)
            return self.operations.update(operation_id, state="ready", phase="uploaded", progress={"archive_sha256": sha, "archive_bytes": size})
        except BaseException as error:
            self.operations.stopped(operation_id, error)
            raise
        finally:
            if temporary.exists():
                temporary.unlink()

    def _rows(self, operation_id, connection):
        result = {family: [] for family in TABLES}
        for row in connection.execute("SELECT family,payload FROM note_snapshot_rows WHERE operation_id=? ORDER BY family,record_key", (operation_id,)):
            result[row["family"]].append(json.loads(row["payload"]))
        return result

    def _validate(self, rows, connection, profile):
        from .provenance import validate_sources
        for family, values in rows.items():
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({TABLES[family]})")}
            if family == "resources":
                columns.remove("path")
            for value in values:
                if set(value) != columns:
                    raise RepositoryError("archive_record_shape", 422)
                canonical(value)
                self._shape(family, value)
        by_id = {family: {row["id"]: row for row in rows[family]} for family in
                 ("notes", "revisions", "runs", "resources", "groups", "conversations", "calls")}
        for family in by_id:
            for value in by_id[family]:
                identity(value)
        for row in rows["revisions"]:
            if row["note_id"] not in by_id["notes"] or (row["parent"] is not None and (
                    row["parent"] not in by_id["revisions"] or by_id["revisions"][row["parent"]]["note_id"] != row["note_id"])):
                raise RepositoryError("archive_reference_invalid", 422)
            if row["run_id"] is not None and row["run_id"] not in by_id["runs"]:
                raise RepositoryError("archive_reference_invalid", 422)
            payload = revision_payload(json.loads(row["payload"]))
            ids = sorted({ref["resource_id"] for ref in rows["references"] if ref["owner_kind"] == "revision" and ref["owner_id"] == row["id"]})
            if digest({"payload": payload, "resources": ids}) != row["digest"]:
                raise RepositoryError("revision_integrity", 422)
        for note in rows["notes"]:
            if note["head"] is not None and (note["head"] not in by_id["revisions"] or by_id["revisions"][note["head"]]["note_id"] != note["id"]):
                raise RepositoryError("archive_reference_invalid", 422)
        for run in rows["runs"]:
            if run["note_id"] not in by_id["notes"] or type(run["generation"]) is not int or run["generation"] < 1:
                raise RepositoryError("archive_reference_invalid", 422)
            public_request(json.loads(run["request"]))
            if run["state"] not in ("paused", "queued", "running", "pausing", "interrupted", "failed", "cancelled", "succeeded"):
                raise RepositoryError("invalid_state", 422)
        used = set()
        for ref in rows["references"]:
            owners = {"note": by_id["notes"], "revision": by_id["revisions"], "run": by_id["runs"]}
            if ref["owner_kind"] not in owners or ref["owner_id"] not in owners[ref["owner_kind"]] or ref["resource_id"] not in by_id["resources"]:
                raise RepositoryError("archive_reference_invalid", 422)
            used.add(ref["resource_id"])
        if used != set(by_id["resources"]):
            raise RepositoryError("archive_resource_set", 422)
        for family in ("stages", "calls"):
            for row in rows[family]:
                if row["run_id"] not in by_id["runs"]:
                    raise RepositoryError("archive_reference_invalid", 422)
                if family == "stages" and digest(json.loads(row["payload"])) != row["digest"]:
                    raise RepositoryError("stage_conflict", 422)
                if family == "stages":
                    require_public_metadata(json.loads(row["payload"]))
                if family == "calls" and row["state"] not in ("intent", "saved", "rejected", "uncertain"):
                    raise RepositoryError("invalid_state", 422)
                if family == "calls":
                    require_public_metadata(json.loads(row["result"]) if row["result"] is not None else None)
                    require_public_metadata(json.loads(row["usage"]))
        for conversation in rows["conversations"]:
            if conversation["note_id"] not in by_id["notes"] or conversation["revision_id"] not in by_id["revisions"] or by_id["revisions"][conversation["revision_id"]]["note_id"] != conversation["note_id"]:
                raise RepositoryError("archive_reference_invalid", 422)
        from .media import verify_stage_closure
        verify_stage_closure(rows, by_id)
        for message in rows["messages"]:
            payload = json.loads(message["payload"])
            require_public_metadata(payload)
            if message["conversation_id"] not in by_id["conversations"] or digest(payload) != message["digest"] or not isinstance(payload, dict) or set(payload) - {"role", "content", "status", "sources", "request_id", "context_eligible", "knowledge_token"}:
                raise RepositoryError("message_conflict", 422)
        for receipt in rows["receipts"]:
            value = json.loads(receipt["result"])
            if isinstance(value, dict) and value.get("note_id") is not None and value["note_id"] not in by_id["notes"]:
                raise RepositoryError("archive_reference_invalid", 422)
        for family in ("memberships", "reading", "drafts", "trash"):
            for row in rows[family]:
                if row["note_id"] not in by_id["notes"]:
                    raise RepositoryError("archive_reference_invalid", 422)
                if family in ("reading", "drafts") and row["revision_id"] and (
                        row["revision_id"] not in by_id["revisions"] or by_id["revisions"][row["revision_id"]]["note_id"] != row["note_id"]):
                    raise RepositoryError("archive_reference_invalid", 422)
                if family == "memberships" and row["group_id"] is not None and row["group_id"] not in by_id["groups"]:
                    raise RepositoryError("archive_reference_invalid", 422)
        validate_sources(rows)
        if profile == "results" and any(rows[family] for family in ("runs", "stages", "calls", "reading", "drafts", "conversations", "messages", "receipts", "trash", "source_details", "source_deletions")):
            raise RepositoryError("archive_profile_mismatch", 422)

    @staticmethod
    def _shape(family, row):
        def integer(key, minimum=0, optional=False):
            value = row[key]
            if optional and value is None:
                return
            if type(value) is not int or value < minimum:
                raise RepositoryError("archive_record_type", 422)
        def text(key, optional=False):
            if optional and row[key] is None:
                return
            if not isinstance(row[key], str):
                raise RepositoryError("archive_record_type", 422)
        def document(key):
            text(key)
            try:
                value = strict_json(row[key])
            except (ValueError, TypeError):
                raise RepositoryError("archive_record_type", 422) from None
            require_public_metadata(value)
            return value
        for key in ("created", "updated", "expires", "trashed"):
            if key in row and row[key] is not None:
                number(row[key])
        for key in ("sequence", "position", "bytes"):
            if key in row:
                integer(key)
        for key in ("ordinal", "generation", "version"):
            if key in row:
                integer(key, 1)
        for key in ("source_ordinal", "source_generation"):
            if key in row:
                integer(key, 1, True)
        if family == "runs":
            document('request')
            if type(row["uncertain"]) is not int or row["uncertain"] not in (0, 1):
                raise RepositoryError("archive_record_type", 422)
            text("phase")
        if family == "resources":
            text("sha256")
            text("mime")
            if row["id"] != row["sha256"] or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) or row["state"] != "ready":
                raise RepositoryError("archive_resource_set", 422)
            if not re.fullmatch(r"[a-zA-Z0-9!#$&^_.+-]+/[a-zA-Z0-9!#$&^_.+-]+", row["mime"]):
                raise RepositoryError("archive_record_type", 422)
        if family == "groups":
            text("name")
            if not row["name"].strip():
                raise RepositoryError("archive_record_type", 422)
            metadata = document("metadata")
            if not isinstance(metadata, dict) or set(metadata) - {"kind", "name", "bv", "fallbackName"} or metadata.get("kind", "manual") not in ("auto", "manual") or any(not isinstance(value, str) for value in metadata.values()):
                raise RepositoryError("archive_record_type", 422)
        if family == "memberships" and (type(row["automatic"]) is not int or row["automatic"] not in (0, 1)):
            raise RepositoryError("archive_record_type", 422)
        if family in ("reading", "drafts"):
            if row["kind"] not in ("markdown", "transcript", "chat"):
                raise RepositoryError("archive_record_type", 422)
            document("value")
        if family in ("stages", "calls"):
            identity(row["stage"] if family == "stages" else row["call_key"])
        if family in ('stages', 'revisions'):
            document('payload')
        if family == "calls":
            text("request_digest")
            if not isinstance(document('binding'), dict):
                raise RepositoryError('archive_record_type', 422)
            if row["result"] is not None:
                document("result")
            if not isinstance(document("usage"), dict) or (row["state"] == "saved" and row["result"] is None):
                raise RepositoryError("archive_record_type", 422)
        if family == "messages":
            value = document("payload")
            if not isinstance(value, dict) or value.get("role") not in ("user", "assistant") or not isinstance(value.get("content"), str):
                raise RepositoryError("archive_record_type", 422)
        if family == "receipts":
            value = document("result")
            if row["kind"] == "conversation_deleted":
                if not isinstance(value, dict) or set(value) != {"note_id", "conversation_id", "deleted"} or value["deleted"] is not True:
                    raise RepositoryError("archive_record_type", 422)
                conversation_id = identity(value["conversation_id"])
                if row["id"] != internal_identity("conversation-deleted", conversation_id) or row["request_digest"] != digest({"conversation_id": conversation_id}):
                    raise RepositoryError("archive_record_type", 422)
        if family == "trash":
            if row["state"] not in ("waiting", "capacity", "archived", "restored", "cancelled") or not isinstance(document("snapshot"), dict):
                raise RepositoryError("archive_record_type", 422)
        if family in ("provenance", "source_details"):
            document("payload")
            for key in ("source_id", "task_id", "snapshot_id"):
                identity(row[key])
        if family == "resource_maps":
            text("original")
            document("evidence")
        if family == "source_deletions":
            identity(row["source_id"])
            identity(row["task_id"])

    @staticmethod
    def _existing(connection, family, row):
        keys = KEYS[family]
        where = " AND ".join(key + "=?" for key in keys)
        value = connection.execute(f"SELECT * FROM {TABLES[family]} WHERE {where}", tuple(row[key] for key in keys)).fetchone()
        return dict(value) if value else None

    def conflicts(self, rows, connection):
        result = []
        for family in ("revisions", "runs", "stages", "calls", "conversations", "messages", "receipts", "groups", "memberships", "reading", "drafts", "notes", "trash"):
            for row in rows[family]:
                existing = self._existing(connection, family, row)
                deletion_conflict = (family == "conversations" and connection.execute(
                    "SELECT 1 FROM note_receipts WHERE id=? AND kind='conversation_deleted'", (internal_identity("conversation-deleted", row["id"]),)).fetchone())
                if family == "receipts" and row["kind"] == "conversation_deleted":
                    value = json.loads(row["result"])
                    deletion_conflict = connection.execute("SELECT 1 FROM note_conversations WHERE id=?", (value["conversation_id"],)).fetchone()
                if deletion_conflict:
                    record = record_key(family, row)
                    result.append({"key": family + ":" + record, "family": family, "record_key": record,
                                   "blocking": False, "choices": ["local"], "default": "local"})
                    continue
                if existing is None:
                    continue
                blocking = False
                different = False
                if family == "revisions":
                    blocking = existing["digest"] != row["digest"] or existing["note_id"] != row["note_id"]
                elif family == "runs":
                    blocking = existing["note_id"] != row["note_id"] or existing["request"] != row["request"]
                    different = existing != row
                elif family == "calls":
                    blocking = existing["run_id"] != row["run_id"] or existing["request_digest"] != row["request_digest"] or (
                        existing["state"] == row["state"] == "saved" and existing["result"] != row["result"])
                    blocking = blocking or existing['binding'] != row['binding']
                    different = existing != row
                elif family == "conversations":
                    blocking = existing["note_id"] != row["note_id"] or existing["revision_id"] != row["revision_id"]
                elif family in ("messages", "stages"):
                    blocking = existing["digest"] != row["digest"] or (family == "messages" and existing["conversation_id"] != row["conversation_id"])
                elif family == "receipts":
                    blocking = any(existing[key] != row[key] for key in ("kind", "request_digest", "result"))
                elif family == "groups":
                    different = existing["name"] != row["name"] or existing["metadata"] != row["metadata"]
                elif family in ("reading", "drafts"):
                    different = existing["value"] != row["value"]
                elif family == "memberships":
                    different = existing != row
                elif family == "notes":
                    different = existing["head"] != row["head"] or existing["trashed"] != row["trashed"]
                elif family == "trash":
                    different = existing != row
                if blocking or different:
                    key = record_key(family, row)
                    result.append({"key": family + ":" + key, "family": family, "record_key": key,
                                   "blocking": blocking, "choices": ["local", "incoming"] if family in (
                                       "groups", "memberships", "reading", "drafts") else ["local"], "default": "local"})
        from .provenance import SOURCE_TABLES, blocked_notes
        for family in SOURCE_TABLES:
            for row in rows[family]:
                existing = self._existing(connection, family, row)
                blocking = existing is not None and any(existing[key] != row[key] for key in row if key != "sequence")
                if family == 'provenance' and existing is None:
                    # 同时刻但互相矛盾的源观察没有先后证据，不能按快照摘要排序猜“最新”。
                    for previous in connection.execute('SELECT snapshot_id,digest FROM note_provenance WHERE source_id=? AND task_id=? AND exported=?',
                                                       (row['source_id'], row['task_id'], row['exported'])):
                        if previous['digest'] != row['digest']:
                            blocking = True
                        incoming_details = next((value for value in rows['source_details'] if all(value[key] == row[key] for key in ('source_id', 'task_id', 'snapshot_id'))), None)
                        previous_details = connection.execute('SELECT digest FROM note_source_details WHERE source_id=? AND task_id=? AND snapshot_id=?',
                                                              (row['source_id'], row['task_id'], previous['snapshot_id'])).fetchone()
                        if incoming_details is not None and previous_details is not None and incoming_details['digest'] != previous_details[0]:
                            blocking = True
                if family == "provenance" and existing is None and connection.execute("SELECT 1 FROM note_records WHERE id=?", (row["note_id"],)).fetchone():
                    blocking = blocking or not connection.execute("SELECT 1 FROM note_provenance WHERE note_id=? AND source_id=? AND task_id=?",
                                                      (row["note_id"], row["source_id"], row["task_id"])).fetchone()
                if blocking:
                    key = record_key(family, row)
                    result.append({"key": family + ":" + key, "family": family, "record_key": key,
                                   "blocking": True, "choices": ["local"], "default": "local"})
        for note_id in sorted(blocked_notes(rows, connection)):
            key = record_key("notes", {"id": note_id})
            result.append({"key": "notes:" + key, "family": "notes", "record_key": key,
                           "blocking": False, "choices": ["local"], "default": "local", "reason": "source_deleted"})
        return result

    def preflight(self, operation_id):
        if self.operations.get(operation_id)["kind"] != "import":
            raise RepositoryError("invalid_operation", 422)
        operation = self.operations.claim(operation_id, "validating")
        if operation["state"] == "completed":
            return operation
        path = operation_path(self.repository, operation_id, "input.zip")
        try:
            if file_digest(path) != (operation["progress"].get("archive_sha256"), operation["progress"].get("archive_bytes")):
                raise RepositoryError("archive_integrity", 422)
            with self.database.transaction() as connection:
                self.operations.release(connection, operation_id)
            with PackageReader(path) as package:
                for family, row in package.records():
                    self.operations.check(operation_id)
                    with self.database.transaction() as connection:
                        connection.execute("INSERT INTO note_snapshot_rows VALUES(?,?,?,?)",
                                           (operation_id, family, record_key(family, row), canonical(row)))
                with closing(self.database.connect()) as connection:
                    rows = self._rows(operation_id, connection)
                    self._validate(rows, connection, package.manifest["profile"])
                completed = 0
                for resource_id, resource in package.resources.items():
                    self.operations.check(operation_id)
                    with package.archive.open("resources/" + resource_id) as stream:
                        prepared = self.repository.resources.put(stream, mime=resource["mime"], expected_hash=resource["sha256"],
                                                                 expected_size=resource["bytes"], owner=("operation", operation_id))
                    with self.database.transaction() as connection:
                        self.repository._claim_resources(connection, "operation", operation_id, [prepared])
                    completed += 1
                    self.operations.update(operation_id, progress={**operation["progress"], "resources_done": completed})
                with self.database.transaction() as connection:
                    conflicts = self.conflicts(rows, connection)
                    from .provenance import source_summary
                    progress = {**operation["progress"], "profile": package.manifest["profile"], "counts": package.manifest["counts"],
                                "base_sequence": self.repository.sequence(connection), "conflicts": conflicts,
                                "resources_done": completed, "package_format": package.manifest["format"],
                                "source_summary": source_summary(rows, connection)}
                    if package.manifest["format"] != "bilinote-notes-zip-v1":
                        from .provenance import confirmation_digest
                        progress["confirmation_token"] = confirmation_digest(rows, progress["archive_sha256"], progress["base_sequence"], conflicts)
                    self.operations.update(operation_id, state="ready", phase="awaiting_confirmation", progress=progress, connection=connection)
                    return self.operations.get(operation_id, connection)
        except BaseException as error:
            self.operations.stopped(operation_id, error)
            raise

    @staticmethod
    def _insert(connection, family, row):
        columns = list(row)
        connection.execute(f"INSERT INTO {TABLES[family]} (" + ",".join(columns) + ") VALUES(" + ",".join("?" for _ in columns) + ")",
                           tuple(row[column] for column in columns))

    def publish(self, operation_id, *, decisions=None, confirmation_token=None):
        decisions = decisions or {}
        operation = self.operations.get(operation_id)
        if operation["progress"].get("package_format") == "bilinote-notes-zip-v2" and (
                not isinstance(confirmation_token, str) or confirmation_token != operation["progress"].get("confirmation_token")):
            raise RepositoryError("confirmation_changed")
        if operation["state"] == "completed":
            if operation["result"].get("decisions_digest") != digest(decisions):
                raise RepositoryError("idempotency_conflict")
            return operation
        preparation = (operation["state"], operation["phase"]) in (
            ("ready", "awaiting_confirmation"), ("working", "preparing_publication"))
        if operation["kind"] != "import" or not preparation:
            raise RepositoryError("operation_not_ready")
        request_digest = operation["progress"].get("publication_request")
        if request_digest is not None and request_digest != digest({"decisions": decisions, "confirmation_token": confirmation_token}):
            raise RepositoryError("idempotency_conflict")
        with closing(self.database.connect()) as connection:
            rows = self._rows(operation_id, connection)
            # 大文件校验在发布事务前完成；持有关系阻止受管回收，事务内再核对引用仍可用。
            for resource in rows["resources"]:
                self.operations.check(operation_id)
                self.repository.resources.require(connection, resource["id"])
        try:
            with self.database.transaction() as connection:
                operation = self.operations.get(operation_id, connection)
                if operation["state"] == "completed":
                    if operation["result"].get("decisions_digest") != digest(decisions):
                        raise RepositoryError("idempotency_conflict")
                    return operation
                if operation["state"] in ("cancelling", "cancelled"):
                    from .operations import OperationCancelled
                    raise OperationCancelled()
                if operation["state"] not in ("ready", "working") or self.repository.sequence(connection) != operation["progress"]["base_sequence"]:
                    raise RepositoryError("preflight_changed")
                conflicts = self.conflicts(rows, connection)
                if operation["progress"].get("package_format") == "bilinote-notes-zip-v2":
                    from .provenance import confirmation_digest
                    self._validate(rows, connection, operation["progress"]["profile"])
                    if confirmation_digest(rows, operation["progress"]["archive_sha256"], self.repository.sequence(connection), conflicts) != confirmation_token:
                        raise RepositoryError("confirmation_changed")
                if any(row["blocking"] for row in conflicts):
                    raise RepositoryError("import_identity_conflict")
                if set(decisions) - {row["key"] for row in conflicts} or any(
                        decisions.get(row["key"], "local") not in row["choices"] for row in conflicts):
                    raise RepositoryError("invalid_conflict_decision", 422)
                self.operations.update(operation_id, state="publishing", phase="publishing", connection=connection)
                by_conflict = {row["key"]: row for row in conflicts}
                from .provenance import blocked_notes, filtered_sources
                blocked = blocked_notes(rows, connection)
                rows = filtered_sources(rows, blocked)
                deleted_conversations = {row["id"] for row in rows["conversations"] if connection.execute(
                    "SELECT 1 FROM note_receipts WHERE id=? AND kind='conversation_deleted'", (internal_identity("conversation-deleted", row["id"]),)).fetchone()}
                new_notes = set()
                for note in rows["notes"]:
                    if self._existing(connection, "notes", note) is None:
                        row = {**note, "head": None, "sequence": self.database.changed(connection)}
                        self._insert(connection, "notes", row)
                        new_notes.add(note["id"])
                order = ("groups", "runs", "revisions", "conversations", "messages", "stages", "calls", "memberships", "reading", "drafts", "trash", "receipts", "references", "provenance", "source_details", "resource_maps", "source_deletions")
                for family in order:
                    values = sorted(rows[family], key=lambda value: value.get("ordinal", value.get("generation", 0)))
                    for incoming in values:
                        row = dict(incoming)
                        existing = self._existing(connection, family, row)
                        key = family + ":" + record_key(family, row)
                        conflict = by_conflict.get(key)
                        decision = decisions.get(key, "local")
                        if (family == "conversations" and row["id"] in deleted_conversations) or (family == "messages" and row["conversation_id"] in deleted_conversations) or (
                                family == "receipts" and row["kind"] == "conversation_deleted" and conflict):
                            connection.execute("INSERT OR REPLACE INTO note_import_differences VALUES(?,?,?,?,?)",
                                               (operation_id, family, record_key(family, row), canonical(incoming), "local"))
                            continue
                        if conflict:
                            connection.execute("INSERT OR REPLACE INTO note_import_differences VALUES(?,?,?,?,?)",
                                               (operation_id, family, record_key(family, row), canonical(incoming), decision))
                        if existing is not None:
                            if conflict and decision == "incoming" and family in ("groups", "memberships", "reading", "drafts"):
                                where = " AND ".join(value + "=?" for value in KEYS[family])
                                if family in ("reading", "drafts"):
                                    row["version"] = existing["version"] + 1
                                columns = [value for value in row if value not in KEYS[family]]
                                connection.execute(f"UPDATE {TABLES[family]} SET " + ",".join(value + "=?" for value in columns) + " WHERE " + where,
                                                   tuple(row[value] for value in columns) + tuple(row[value] for value in KEYS[family]))
                            continue
                        if family == "runs":
                            maximum = connection.execute("SELECT COALESCE(MAX(generation),0) FROM note_runs WHERE note_id=?", (row["note_id"],)).fetchone()[0]
                            row["source_generation"] = row["source_generation"] or row["generation"]
                            row["generation"] = max(maximum + 1, row["generation"])
                            row["source_state"] = row["source_state"] or row["state"]
                            if row["state"] not in ("succeeded", "cancelled"):
                                row["state"] = "paused"
                            if any(call["run_id"] == row["id"] and call["state"] in ("intent", "uncertain") for call in rows["calls"]):
                                row["uncertain"], row["state"], row["phase"] = 1, "paused", "charge_uncertain"
                        elif family == "revisions":
                            maximum = connection.execute("SELECT COALESCE(MAX(ordinal),0) FROM note_revisions WHERE note_id=?", (row["note_id"],)).fetchone()[0]
                            row["source_ordinal"] = row["source_ordinal"] or row["ordinal"]
                            row["ordinal"] = max(maximum + 1, row["ordinal"])
                        elif family == "calls" and row["state"] == "intent":
                            row["state"] = "uncertain"
                        elif family == "trash" and row["note_id"] not in new_notes:
                            connection.execute("INSERT OR REPLACE INTO note_import_differences VALUES(?,?,?,?,'local')",
                                               (operation_id, family, record_key(family, row), canonical(incoming)))
                            continue
                        elif family == "source_deletions":
                            if connection.execute("SELECT 1 FROM note_records WHERE id=?", (row["note_id"],)).fetchone():
                                connection.execute("INSERT OR REPLACE INTO note_import_differences VALUES(?,?,?,?,'local')",
                                                   (operation_id, family, record_key(family, row), canonical(incoming)))
                                continue
                            row["sequence"] = self.database.changed(connection)
                        if family == "references":
                            self.repository.resources.require(connection, row["resource_id"], verify=False)
                        self._insert(connection, family, row)
                for note in rows["notes"]:
                    sequence = self.database.changed(connection)
                    if note["id"] in new_notes:
                        connection.execute("UPDATE note_records SET head=?,sequence=? WHERE id=?", (note["head"], sequence, note["id"]))
                    else:
                        connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, note["id"]))
                    # 保留原导入笔记差异，当前头或回收状态不自动覆盖。
                    key = "notes:" + record_key("notes", note)
                    if key in by_conflict:
                        connection.execute("INSERT OR REPLACE INTO note_import_differences VALUES(?,?,?,?,'local')",
                                           (operation_id, "notes", record_key("notes", note), canonical(note)))
                result = {"saved": True, "counts": operation["progress"]["counts"], "profile": operation["progress"]["profile"],
                          "new_notes": len(new_notes), "sequence": self.repository.sequence(connection), "tasks_resumed": 0,
                          "deleted_blocked": len(blocked),
                          "decisions_digest": digest(decisions)}
                finished = self.operations.finish(connection, operation_id, result)
                self.operations.release(connection, operation_id)
                self.repository.fault("import_before_commit")
            self.repository.fault("import_after_commit")
            return finished
        except BaseException as error:
            self.operations.stopped(operation_id, error)
            raise
