"""区分结果资源、续作必需媒体和用户自选长期归档，不把未归档叫损坏。"""

import json

from .contracts import RepositoryError


def media_inventory(connection, run_id, request, completion):
    ids = set()
    for row in connection.execute("SELECT payload FROM note_stages WHERE run_id=? AND stage IN ('media','source_upload')", (run_id,)):
        payload = json.loads(row[0])
        ids.update(item["resource_id"] for item in payload.get("artifacts", []))
    archive = request.get("archive_media") is True
    required = completion.get("status") == "partial"
    return {"archive_requested": archive, "archived": sorted(ids) if archive else [],
            "required_for_repair": sorted(ids) if required else [],
            "not_archived": sorted(ids) if not archive and not required else []}


def retain_media(repository, connection, run, completion):
    inventory = media_inventory(connection, run["id"], run["request"], completion)
    if inventory["required_for_repair"] or completion.get('status') == 'partial':
        from .resume import repair_budget, documents, latest_version
        if latest_version(documents(repository, run['id'], connection), 'repair-budget') is None:
            repair_budget(repository, connection, run['id'], automatic_attempts=0, manual=False, state='queued')
    if inventory["archived"]:
        repository.resources.reference(connection, "note", run["note_id"], inventory["archived"], purpose="original-media:" + run["id"])
    if not inventory["required_for_repair"]:
        connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='run' AND owner_id=?", (run["id"],))
        connection.execute("INSERT OR REPLACE INTO note_workspace_cleanup VALUES(?,?,'ready')", (run['id'], run['note_id']))
    return inventory


def verify_stage_closure(rows, by_id):
    """只有已结束且明确未归档的历史媒体可以不带字节；活断点缺实体必须停止。"""
    resources = set(by_id["resources"])
    for row in rows["stages"]:
        run = by_id["runs"][row["run_id"]]
        payload = json.loads(row["payload"])
        artifacts = payload.get("artifacts", []) if isinstance(payload, dict) else []
        if not isinstance(artifacts, list) or any(not isinstance(item, dict) or not isinstance(item.get("resource_id"), str) for item in artifacts):
            raise RepositoryError("invalid_stage_artifact", 422)
        if run["state"] != "succeeded" and any(item["resource_id"] not in resources for item in artifacts):
            raise RepositoryError("stage_resource_missing", 422)
    for row in rows["revisions"]:
        media = json.loads(row["payload"]).get("source", {}).get("media", {})
        if not media:
            continue
        if not isinstance(media, dict) or set(media) != {"archive_requested", "archived", "required_for_repair", "not_archived"} or type(media["archive_requested"]) is not bool:
            raise RepositoryError("invalid_media_inventory", 422)
        for key in ("archived", "required_for_repair", "not_archived"):
            if not isinstance(media[key], list) or any(not isinstance(value, str) for value in media[key]):
                raise RepositoryError("invalid_media_inventory", 422)
        # 精简成果不携原媒体和续作断点，但保留来源说明；完整档须携带声明归档／必需实体。
        run = by_id["runs"].get(row.get("run_id"))
        keys = ("archived", "required_for_repair") if run and run["revision_id"] == row["id"] else ("archived",)
        if rows["runs"] and any(value not in resources for key in keys for value in media[key]):
            raise RepositoryError("media_resource_missing", 422)
