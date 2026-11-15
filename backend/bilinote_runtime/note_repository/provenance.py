"""新协议的规范化来源证据；不解析旧协议、不加载配置或回源。"""

import json
import hashlib
import re
from contextlib import closing
from urllib.parse import unquote, urlsplit

from .contracts import RepositoryError, canonical, digest, identity, number, require_public_metadata, strict_json


SOURCE_TABLES = {
    "provenance": "note_provenance", "source_details": "note_source_details",
    "resource_maps": "note_resource_maps", "source_deletions": "note_source_deletions",
}
SOURCE_KEYS = {
    "provenance": ("source_id", "task_id", "snapshot_id"),
    "source_details": ("source_id", "task_id", "snapshot_id"),
    "resource_maps": ("revision_id", "original"), "source_deletions": ("source_id", "task_id"),
}
SOURCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS note_provenance(
 source_id TEXT NOT NULL,task_id TEXT NOT NULL,note_id TEXT NOT NULL REFERENCES note_records(id),
 snapshot_id TEXT NOT NULL,exported REAL NOT NULL,payload TEXT NOT NULL,digest TEXT NOT NULL,
 PRIMARY KEY(source_id,task_id,snapshot_id),UNIQUE(note_id,snapshot_id));
CREATE TABLE IF NOT EXISTS note_source_details(
 source_id TEXT NOT NULL,task_id TEXT NOT NULL,snapshot_id TEXT NOT NULL,
 payload TEXT NOT NULL,digest TEXT NOT NULL,PRIMARY KEY(source_id,task_id,snapshot_id),
 FOREIGN KEY(source_id,task_id,snapshot_id) REFERENCES note_provenance(source_id,task_id,snapshot_id));
CREATE TABLE IF NOT EXISTS note_resource_maps(
 revision_id TEXT NOT NULL REFERENCES note_revisions(id),original TEXT NOT NULL,
 resource_id TEXT REFERENCES note_resources(id),state TEXT NOT NULL,evidence TEXT NOT NULL,
 PRIMARY KEY(revision_id,original));
CREATE TABLE IF NOT EXISTS note_source_deletions(
 source_id TEXT NOT NULL,task_id TEXT NOT NULL,note_id TEXT NOT NULL,sequence INTEGER NOT NULL,
 PRIMARY KEY(source_id,task_id));
"""
SOURCE_STATES = {"PENDING", "RUNNING", "SUCCESS", "FAILD", "FAILED", "PARSING", "DOWNLOADING",
                 "TRANSCRIBING", "SUMMARIZING", "SAVING", "PAUSING", "PAUSED", "INTERRUPTED", "CANCELLED"}


def source_note_id(source_id, task_id):
    if not isinstance(source_id, str) or not isinstance(task_id, str):
        raise RepositoryError("source_identity_conflict", 422)
    return "origin-" + digest([identity(source_id), identity(task_id)])


def local_image_path(original):
    """只把显式旧本机截图引用规范化为身份，不解析任意目录或访问URL。"""
    if not isinstance(original, str) or not original or any(ord(char) < 32 for char in original):
        raise RepositoryError("source_reference_invalid", 422)
    try:
        parsed = urlsplit(original)
    except ValueError:
        raise RepositoryError("source_reference_invalid", 422) from None
    if parsed.scheme or parsed.netloc:
        try:
            if (parsed.scheme not in ("http", "https") or parsed.hostname not in ("localhost", "127.0.0.1")
                    or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 8483)):
                raise ValueError()
        except ValueError:
            raise RepositoryError("source_reference_invalid", 422) from None
    try:
        path = unquote(parsed.path, errors="strict")
    except (UnicodeError, ValueError):
        raise RepositoryError("source_reference_invalid", 422) from None
    if (not re.fullmatch(r"/static/screenshots/[\w./-]+\.(?:png|jpe?g|gif|webp)", path, re.I)
            or any(part in ("", ".", "..") for part in path.split("/")[1:])):
        raise RepositoryError("source_reference_invalid", 422)
    return path


def validate_sources(rows):
    """校验规范化记录及闭包，不把公开字典当成未经检查的协议扩展。"""
    notes = {row["id"]: row for row in rows["notes"]}
    revisions = {row["id"]: row for row in rows["revisions"]}
    origins = {}
    for row in rows["provenance"]:
        for key in ("source_id", "task_id", "snapshot_id"):
            identity(row[key])
        if row["note_id"] != source_note_id(row["source_id"], row["task_id"]) or row["note_id"] not in notes:
            raise RepositoryError("source_identity_conflict", 422)
        number(row["exported"])
        payload = strict_json(row["payload"])
        require_public_metadata(payload)
        if (not isinstance(payload, dict) or set(payload) - {"source_status", "source_generation", "title", "created_at", "resume_reason"}
                or payload.get("source_status") not in SOURCE_STATES or not isinstance(payload.get("title", ""), str)
                or payload.get("resume_reason") not in ("evidence_unavailable", "verified_paused", "source_terminal")):
            raise RepositoryError("source_provenance_invalid", 422)
        if payload.get("source_generation") is not None and (type(payload["source_generation"]) is not int or payload["source_generation"] < 0):
            raise RepositoryError("source_provenance_invalid", 422)
        if digest(payload) != row["digest"]:
            raise RepositoryError("source_provenance_integrity", 422)
        key = row["source_id"], row["task_id"], row["snapshot_id"]
        if key in origins:
            raise RepositoryError("source_identity_conflict", 422)
        origins[key] = row
    for row in rows["source_details"]:
        if (row["source_id"], row["task_id"], row["snapshot_id"]) not in origins:
            raise RepositoryError("source_provenance_invalid", 422)
        payload = strict_json(row["payload"])
        require_public_metadata(payload)
        if not isinstance(payload, dict) or set(payload) - {"form", "transcript", "audio_meta", "message", "repair", "created_at", "version_evidence"} or digest(payload) != row["digest"]:
            raise RepositoryError("source_provenance_integrity", 422)
        evidence = payload.get('version_evidence', {})
        if not isinstance(evidence, dict):
            raise RepositoryError('source_provenance_invalid', 422)
        files = evidence.get('files', [])
        if not isinstance(files, list):
            raise RepositoryError('source_reference_invalid', 422)
        owner = origins[(row['source_id'], row['task_id'], row['snapshot_id'])]['note_id']
        for file in files:
            if (not isinstance(file, dict) or set(file) != {'path', 'resource_id'} or not isinstance(file['path'], str)
                    or not any(ref['owner_kind'] == 'note' and ref['owner_id'] == owner and ref['resource_id'] == file['resource_id']
                               for ref in rows['references'])):
                raise RepositoryError('source_reference_invalid', 422)
    for row in rows["resource_maps"]:
        revision = revisions.get(row["revision_id"])
        if revision is None or row["original"] not in strict_json(revision["payload"])["markdown"]:
            raise RepositoryError("source_reference_invalid", 422)
        path = local_image_path(row["original"])
        evidence = strict_json(row["evidence"])
        if evidence != {"path": path, "reason": "verified_source" if row["state"] == "ready" else "source_not_found"}:
            raise RepositoryError("source_reference_invalid", 422)
        if row["state"] == "ready":
            if not any(ref["owner_kind"] == "revision" and ref["owner_id"] == row["revision_id"]
                       and ref["resource_id"] == row["resource_id"] for ref in rows["references"]):
                raise RepositoryError("source_reference_invalid", 422)
        elif row["state"] != "source_missing" or row["resource_id"] is not None:
            raise RepositoryError("source_reference_invalid", 422)
    for row in rows["source_deletions"]:
        if (row["note_id"] != source_note_id(row["source_id"], row["task_id"])
                or type(row["sequence"]) is not int or row["sequence"] < 0):
            raise RepositoryError("source_identity_conflict", 422)
        if row["note_id"] in notes:
            raise RepositoryError("source_deletion_conflict", 422)


def blocked_notes(rows, connection):
    return {row["id"] for row in rows["notes"] if connection.execute(
        "SELECT 1 FROM note_source_deletions WHERE note_id=?", (row["id"],)).fetchone()}


def source_summary(rows, connection):
    blocked = blocked_notes(rows, connection)
    incoming = {row["id"] for row in rows["notes"]}
    existing = {note_id for note_id in incoming if connection.execute("SELECT 1 FROM note_records WHERE id=?", (note_id,)).fetchone()}
    source_ids = {row["source_id"] for row in rows["provenance"]}
    absent = {row[0] for source_id in source_ids for row in connection.execute(
        "SELECT DISTINCT note_id FROM note_provenance WHERE source_id=?", (source_id,)) if row[0] not in incoming}
    return {"new": len(incoming - existing - blocked), "existing": len(existing), "deleted_blocked": len(blocked),
            "not_in_package": len(absent), "source_missing": sum(row["state"] == "source_missing" for row in rows["resource_maps"]),
            "resume_unverified": len({row["note_id"] for row in rows["provenance"]
                                      if strict_json(row["payload"])["resume_reason"] == "evidence_unavailable"})}


def filtered_sources(rows, blocked):
    """明确预检拦截的清空项不发布；其他记录仍在一个事务内发布。"""
    result = {family: list(values) for family, values in rows.items()}
    result["notes"] = [row for row in rows["notes"] if row["id"] not in blocked]
    for family in ("revisions", "runs", "memberships", "reading", "drafts", "conversations", "trash", "provenance"):
        result[family] = [row for row in rows[family] if row["note_id"] not in blocked]
    revisions = {row["id"] for row in result["revisions"]}
    runs = {row["id"] for row in result["runs"]}
    conversations = {row["id"] for row in result["conversations"]}
    origins = {(row["source_id"], row["task_id"], row["snapshot_id"]) for row in result["provenance"]}
    result["source_details"] = [row for row in rows["source_details"] if (row["source_id"], row["task_id"], row["snapshot_id"]) in origins]
    result["resource_maps"] = [row for row in rows["resource_maps"] if row["revision_id"] in revisions]
    for family in ("stages", "calls"):
        result[family] = [row for row in rows[family] if row["run_id"] in runs]
    result["messages"] = [row for row in rows["messages"] if row["conversation_id"] in conversations]
    owners = {"note": {row["id"] for row in result["notes"]}, "revision": revisions, "run": runs}
    result["references"] = [row for row in rows["references"] if row["owner_id"] in owners[row["owner_kind"]]]
    resource_ids = {row["resource_id"] for row in result["references"]}
    result["resources"] = [row for row in rows["resources"] if row["id"] in resource_ids]
    result["receipts"] = [row for row in rows["receipts"] if not isinstance(strict_json(row["result"]), dict)
                          or (strict_json(row["result"]).get("note_id") not in blocked
                              and (strict_json(row["result"]).get("run_id") is None or strict_json(row["result"])["run_id"] in runs))]
    return result


def confirmation_digest(rows, archive_hash, sequence, conflicts):
    """确认绑定已核验整包、规范化行集与目标水位，不输出正文。"""
    checksum = hashlib.sha256()
    for family in sorted(rows):
        for row in sorted(rows[family], key=canonical):
            checksum.update((canonical({"family": family, "record": row}) + "\n").encode("utf-8"))
    return digest({"archive": archive_hash, "rows": checksum.hexdigest(), "sequence": sequence, "conflicts": conflicts})


class Provenance:
    def __init__(self, repository):
        self.repository = repository

    def view(self, connection, note_id, *, details=False):
        row = connection.execute("SELECT * FROM note_provenance WHERE note_id=? ORDER BY exported DESC,snapshot_id DESC LIMIT 1", (note_id,)).fetchone()
        if row is None:
            return None
        value = {**dict(row), "payload": strict_json(row["payload"])}
        if digest(value["payload"]) != row["digest"]:
            raise RepositoryError("source_provenance_integrity")
        if details:
            detail = connection.execute("SELECT payload,digest FROM note_source_details WHERE source_id=? AND task_id=? AND snapshot_id=?",
                                        (row["source_id"], row["task_id"], row["snapshot_id"])).fetchone()
            value["details"] = strict_json(detail["payload"]) if detail else {}
            if detail and digest(value["details"]) != detail["digest"]:
                raise RepositoryError("source_provenance_integrity")
        return value

    def form_preview(self, connection, note_id):
        """冷列表仅投影同视频与分P所需身份，来源正文及生成配置留在详情。"""
        origin = self.view(connection, note_id, details=True)
        form = (origin or {}).get('details', {}).get('form', {})
        if not isinstance(form, dict):
            return {}
        return {key: form[key] for key in ('video_url', 'platform') if isinstance(form.get(key), str)}

    @staticmethod
    def maps(connection, revision_id):
        maps = [dict(row) for row in connection.execute(
            "SELECT * FROM note_resource_maps WHERE revision_id=? ORDER BY original", (revision_id,))]
        if maps:
            revision = connection.execute('SELECT * FROM note_revisions WHERE id=?', (revision_id,)).fetchone()
            if revision is None:
                raise RepositoryError('revision_unavailable')
            validate_sources({'notes': [], 'provenance': [], 'source_details': [], 'source_deletions': [],
                              'revisions': [dict(revision)], 'resource_maps': maps,
                              'references': [dict(row) for row in connection.execute(
                                  "SELECT * FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (revision_id,))]})
        return [{**row, 'evidence': strict_json(row['evidence'])} for row in maps]

    def markers(self):
        with closing(self.repository.database.connect()) as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM note_source_deletions ORDER BY source_id,task_id")]

    def clear_marker(self, source_id, task_id, *, operation_id, confirmed=False, expected_sequence=None):
        if confirmed is not True:
            raise RepositoryError("confirmation_required")
        if type(expected_sequence) is not int or expected_sequence < 0:
            raise RepositoryError('source_marker_changed')
        request = {"source_id": identity(source_id), "task_id": identity(task_id), 'expected_sequence': expected_sequence}
        with self.repository.database.transaction() as connection:
            saved = self.repository.receipt(connection, operation_id, "source_marker_cleared", request)
            if saved is not None:
                return saved
            marker = connection.execute('SELECT sequence FROM note_source_deletions WHERE source_id=? AND task_id=?', (source_id, task_id)).fetchone()
            if marker is None or marker[0] != expected_sequence:
                raise RepositoryError('source_marker_changed')
            connection.execute("DELETE FROM note_source_deletions WHERE source_id=? AND task_id=?", (source_id, task_id))
            sequence = self.repository.database.changed(connection)
            result = {**request, "marker_cleared": True, "notes_restored": 0, "sequence": sequence}
            self.repository.save_receipt(connection, operation_id, "source_marker_cleared", request, result)
            return result
