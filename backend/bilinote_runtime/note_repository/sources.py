"""学习只在既有资料边界冻结明确选择的权威修订，不信任浏览器正文副本。"""

import json

from .contracts import RepositoryError, digest, identity, revision_payload
from .provenance import Provenance


def freeze_notes(repository, selections):
    if not isinstance(selections, list) or not selections:
        raise RepositoryError("sources_empty", 422)
    seen, result = set(), []
    with repository.database.transaction() as connection:
        for selected in selections:
            if not isinstance(selected, dict) or set(selected) != {"task_id", "version"}:
                raise RepositoryError("source_fields_invalid", 422)
            note_id, revision_id = identity(selected["task_id"]), identity(selected["version"])
            if note_id in seen:
                raise RepositoryError("source_fields_invalid", 422)
            seen.add(note_id)
            note = repository._writable(connection, note_id)
            if note["head"] != revision_id:
                raise RepositoryError("source_revision_changed")
            revision = connection.execute("SELECT * FROM note_revisions WHERE note_id=? AND id=?", (note_id, revision_id)).fetchone()
            if revision is None:
                raise RepositoryError("source_unavailable")
            payload = revision_payload(json.loads(revision["payload"]))
            resources = sorted(row[0] for row in connection.execute(
                "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (revision_id,)))
            if digest({"payload": payload, "resources": resources}) != revision["digest"]:
                raise RepositoryError("revision_integrity")
            origin = Provenance(repository).view(connection, note_id)
            knowledge = payload['source'].get('knowledge') or {}
            title = payload["audio_meta"].get("title") or knowledge.get('structure', {}).get('title') or (origin or {}).get('payload', {}).get('title') or payload["form"].get("video_url") or note_id
            if not isinstance(title, str) or not payload["markdown"].strip():
                raise RepositoryError("source_unavailable")
            owner = "learning-source:" + digest([note_id, revision_id])
            repository.resources.reference(connection, "source", owner, resources, purpose="frozen-source")
            frozen = {"task_id": note_id, "title": title, "content": payload["markdown"], "version": revision_id}
            maps = Provenance.maps(connection, revision_id)
            if origin or maps or resources or knowledge:
                descriptors = []
                for resource_id in resources:
                    resource, unused = repository.resources.require(connection, resource_id)
                    descriptors.append({key: resource[key] for key in ('id', 'sha256', 'bytes')})
                frozen['note_metadata'] = {'version': revision_id, 'source': payload['source'],
                                           'resource_maps': maps, 'resources': descriptors}
            result.append(frozen)
    return result
