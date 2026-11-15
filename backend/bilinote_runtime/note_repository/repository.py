"""笔记内容、运行、附属数据与发布收据的事务边界。"""

import json
import time
from contextlib import closing

from .contracts import FORMAT, RepositoryError, canonical, digest, identity, internal_identity, public_request, revision_payload, require_public_metadata
from .database import Database
from .resources import Resources


class NoteRepository:
    def __init__(self, root, *, clock=time.time, fault=None, free_bytes=None):
        self.database = Database(root)
        self.root = self.database.root
        self.clock = clock
        self.fault = fault or (lambda point: None)
        self.resources = Resources(self.database, lambda point: self.fault(point), free_bytes)
        from .covers import Covers
        self.covers = Covers(self)
        from .activities import NoteActivities
        self.activities = NoteActivities(self)
        self.scheduler = None
        self.index_cleanup = None

    def info(self):
        with closing(self.database.connect()) as connection:
            from .contracts import PACKAGE_FORMATS
            return {"format": FORMAT, "sequence": self.sequence(connection), "authority": "backend", "package_formats": list(PACKAGE_FORMATS)}

    @staticmethod
    def sequence(connection):
        return int(connection.execute("SELECT value FROM repository_meta WHERE key='sequence'").fetchone()[0])

    @staticmethod
    def _note(connection, note_id, *, include_trash=False):
        row = connection.execute("SELECT * FROM note_records WHERE id=?", (identity(note_id),)).fetchone()
        if row is None or (row["trashed"] is not None and not include_trash):
            raise RepositoryError("note_unavailable", 404)
        return row

    def _writable(self, connection, note_id):
        note = self._note(connection, note_id)
        if not self.activities.owns(note_id) and connection.execute("SELECT 1 FROM note_trash WHERE note_id=? AND state IN ('waiting','capacity')", (note_id,)).fetchone():
            raise RepositoryError("note_recycling")
        return note

    def receipt(self, connection, operation_id, kind, request):
        row = connection.execute("SELECT * FROM note_receipts WHERE id=?", (identity(operation_id),)).fetchone()
        if row is None:
            return None
        if row["kind"] != kind or row["request_digest"] != digest(request):
            raise RepositoryError("idempotency_conflict")
        return json.loads(row["result"])

    def save_receipt(self, connection, operation_id, kind, request, result):
        connection.execute("INSERT INTO note_receipts VALUES(?,?,?,?,?)",
                           (identity(operation_id), kind, digest(request), canonical(result), self.clock()))
        return result

    def create_note(self, *, note_id=None, operation_id=None, connection=None):
        note_id = identity(note_id)
        operation_id = identity(operation_id or internal_identity("create", note_id))
        request = {"note_id": note_id}
        with self.database.transaction(connection) as connection:
            saved = self.receipt(connection, operation_id, "create", request)
            if saved is not None:
                return saved
            if connection.execute("SELECT 1 FROM note_records WHERE id=?", (note_id,)).fetchone():
                raise RepositoryError("note_exists")
            if connection.execute("SELECT 1 FROM note_deletions WHERE note_id=?", (note_id,)).fetchone():
                raise RepositoryError("note_deleted")
            sequence = self.database.changed(connection)
            now = self.clock()
            connection.execute("INSERT INTO note_records VALUES(?,NULL,?,?,NULL,?)", (note_id, now, now, sequence))
            position = connection.execute("SELECT COALESCE(MAX(position),-1)+1 FROM note_memberships WHERE group_id IS NULL").fetchone()[0]
            connection.execute("INSERT INTO note_memberships(note_id,group_id,position) VALUES(?,NULL,?)", (note_id, position))
            return self.save_receipt(connection, operation_id, "create", request, {"note_id": note_id, "sequence": sequence})

    def start_run(self, note_id, request, *, run_id=None, operation_id=None, connection=None):
        run_id = identity(run_id)
        operation_id = identity(operation_id or internal_identity("run", run_id))
        request = public_request(request)
        intent = {"note_id": identity(note_id), "run_id": run_id, "request": request}
        with self.database.transaction(connection) as connection:
            saved = self.receipt(connection, operation_id, "start_run", intent)
            if saved is not None:
                return saved
            note = self._writable(connection, note_id)
            if connection.execute("SELECT 1 FROM note_runs WHERE note_id=? AND state IN ('running','pausing')",
                                  (note_id,)).fetchone():
                raise RepositoryError("activity_not_settled")
            generation = connection.execute("SELECT COALESCE(MAX(generation),0)+1 FROM note_runs WHERE note_id=?",
                                            (note_id,)).fetchone()[0]
            now = self.clock()
            connection.execute("INSERT INTO note_runs(id,note_id,generation,request,state,phase,uncertain,base_head,created,updated) "
                               "VALUES(?,?,?,?,'paused','created',0,?,?,?)",
                               (run_id, note_id, generation, canonical(request), note["head"], now, now))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET updated=?,sequence=? WHERE id=?", (now, sequence, note_id))
            return self.save_receipt(connection, operation_id, "start_run", intent,
                                     {"note_id": note_id, "run_id": run_id, "generation": generation, "state": "paused"})

    def run(self, run_id, connection=None):
        if connection is None:
            with closing(self.database.connect()) as current:
                return self.run(run_id, current)
        row = connection.execute("SELECT * FROM note_runs WHERE id=?", (identity(run_id),)).fetchone()
        if row is None:
            raise RepositoryError("run_unavailable", 404)
        value = dict(row)
        value["request"] = json.loads(value["request"])
        from .call_failures import latest
        value['failure'] = latest(connection, run_id)
        return value

    def set_run_state(self, run_id, state, *, phase=None, connection=None):
        if state not in ("paused", "queued", "running", "pausing", "interrupted", "failed", "cancelled", "succeeded"):
            raise RepositoryError("invalid_state", 422)
        with self.database.transaction(connection) as current:
            run = self.run(run_id, current)
            if run["state"] in ("cancelled", "succeeded") and state != run["state"]:
                raise RepositoryError("run_terminal")
            if state == "succeeded" and not run["revision_id"]:
                raise RepositoryError("publication_receipt_required")
            if state in ("queued", "running"):
                self._writable(current, run["note_id"])
            else:
                self._note(current, run["note_id"], include_trash=True)
            if run["uncertain"] and state in ("queued", "running"):
                raise RepositoryError("charge_uncertain")
            current.execute("UPDATE note_runs SET state=?,phase=?,updated=? WHERE id=?",
                            (state, phase or run["phase"], self.clock(), run_id))
            sequence = self.database.changed(current)
            current.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, run["note_id"]))

    def save_stage(self, run_id, stage, payload, *, resources=(), connection=None):
        require_public_metadata(payload)
        stage = identity(stage)
        with self.database.transaction(connection) as current:
            run = self.run(run_id, current)
            self._note(current, run["note_id"])
            previous = current.execute("SELECT digest FROM note_stages WHERE run_id=? AND stage=?", (run_id, stage)).fetchone()
            request_digest = digest(payload)
            if previous and previous[0] != request_digest:
                raise RepositoryError("stage_conflict")
            current.execute("INSERT OR IGNORE INTO note_stages VALUES(?,?,?,?,?)",
                            (run_id, stage, canonical(payload), request_digest, self.clock()))
            self._claim_resources(current, "run", run_id, resources)
            self.fault("stage_before_commit")
            self.database.changed(current)
        return {"run_id": run_id, "stage": stage, "digest": request_digest}

    def stages(self, run_id):
        with closing(self.database.connect()) as connection:
            self.run(run_id, connection)
            return [{**dict(row), "payload": json.loads(row["payload"])} for row in connection.execute(
                "SELECT * FROM note_stages WHERE run_id=? ORDER BY created,stage", (run_id,))]

    def _claim_resources(self, connection, kind, owner, resources):
        ids = [value if isinstance(value, str) else value["id"] for value in resources]
        self.resources.reference(connection, kind, owner, ids)
        for value in resources:
            if isinstance(value, dict) and value.get("preparation_id"):
                connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='prepared' AND owner_id=? AND resource_id=?",
                                   (identity(value["preparation_id"]), identity(value["id"])))
        return sorted(set(ids))

    def publish(self, run_id, payload, *, resources=(), revision_id=None, operation_id=None, connection=None):
        payload = revision_payload(payload)
        resource_ids = sorted({item if isinstance(item, str) else item["id"] for item in resources})
        content_digest = digest({"payload": payload, "resources": resource_ids})
        operation_id = identity(operation_id or internal_identity("publish", run_id))
        request = {"run_id": identity(run_id), "digest": content_digest}
        with self.database.transaction(connection) as current:
            saved = self.receipt(current, operation_id, "publish", request)
            if saved is not None:
                return saved
            run = self.run(run_id, current)
            note = self._note(current, run["note_id"])
            latest = current.execute("SELECT MAX(generation) FROM note_runs WHERE note_id=?", (run["note_id"],)).fetchone()[0]
            if run["generation"] != latest or run["state"] in ("cancelled", "succeeded"):
                raise RepositoryError("run_superseded")
            if run["uncertain"]:
                raise RepositoryError("charge_uncertain")
            if note["head"] != run["base_head"]:
                raise RepositoryError("revision_changed")
            revision_id = identity(revision_id)
            if current.execute("SELECT 1 FROM note_revisions WHERE id=?", (revision_id,)).fetchone():
                raise RepositoryError("revision_conflict")
            self._claim_resources(current, "revision", revision_id, resources)
            self.fault("publish_resources_verified")
            ordinal = current.execute("SELECT COALESCE(MAX(ordinal),0)+1 FROM note_revisions WHERE note_id=?",
                                      (run["note_id"],)).fetchone()[0]
            now = self.clock()
            current.execute("INSERT INTO note_revisions(id,note_id,parent,ordinal,payload,digest,run_id,created) VALUES(?,?,?,?,?,?,?,?)",
                            (revision_id, run["note_id"], note["head"], ordinal, canonical(payload), content_digest, run_id, now))
            sequence = self.database.changed(current)
            current.execute("UPDATE note_records SET head=?,updated=?,sequence=? WHERE id=?",
                            (revision_id, now, sequence, run["note_id"]))
            current.execute("UPDATE note_runs SET state='succeeded',phase='saved',revision_id=?,updated=? WHERE id=?",
                            (revision_id, now, run_id))
            # 结果修订接管配图；原媒体仅明确归档或仍为补图所需时继续持有。
            from .media import retain_media
            retain_media(self, current, run, payload.get("completion", {}))
            result = {"note_id": run["note_id"], "revision_id": revision_id, "run_id": run_id,
                      "digest": content_digest, "sequence": sequence, "saved": True}
            self.save_receipt(current, operation_id, "publish", request, result)
            self.fault("publish_before_commit")
        self.fault("publish_after_commit")
        return result

    def revise(self, note_id, markdown, *, expected_head, operation_id, revision_id=None,
               restore_revision=None, connection=None, knowledge=None, resources=None):
        """本人保存与课程发布共用修订，不伪造模型运行或覆盖历史。"""
        from copy import deepcopy
        from .knowledge_markdown import structure
        request = {'note_id': identity(note_id), 'markdown': markdown, 'expected_head': expected_head,
                   'restore_revision': restore_revision, 'knowledge': knowledge, 'resources': resources,
                   'revision_id': revision_id}
        operation_id = identity(operation_id)
        with self.database.transaction(connection) as current:
            saved = self.receipt(current, operation_id, 'revise', request)
            if saved is not None:
                return saved
            note = self._writable(current, note_id)
            if note['head'] != expected_head:
                raise RepositoryError('revision_changed')
            prior = restore_revision or expected_head
            original = current.execute('SELECT * FROM note_revisions WHERE id=? AND note_id=?',
                                       (prior, note_id)).fetchone() if prior else None
            if prior and original is None:
                raise RepositoryError('revision_unavailable')
            payload = deepcopy(json.loads(original['payload'])) if original else {'markdown': ''}
            inherited = sorted(row[0] for row in current.execute(
                "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=?", (prior,)))
            if original and digest({'payload': revision_payload(json.loads(original['payload'])),
                                    'resources': inherited}) != original['digest']:
                raise RepositoryError('revision_integrity')
            if restore_revision is None:
                if not isinstance(markdown, str):
                    raise RepositoryError('invalid_revision', 422)
                payload['markdown'] = markdown
            elif markdown is not None or knowledge is not None or resources is not None:
                raise RepositoryError('invalid_revision', 422)
            if knowledge is not None:
                payload.setdefault('source', {})['knowledge'] = deepcopy(knowledge)
            metadata = payload.get('source', {}).get('knowledge')
            if metadata is not None:
                metadata['structure'] = structure(payload['markdown'])
                metadata['confirmed'] = True
                if knowledge is None:
                    metadata['bindings'] = [binding for binding in metadata.get('bindings', [])
                                            if binding['anchor'] in metadata['structure']['anchors']]
                    metadata['references'] = []
                    for link in metadata['structure']['links']:
                        target = current.execute('SELECT head FROM note_records WHERE id=? AND trashed IS NULL',
                                                 (link['note_id'],)).fetchone()
                        metadata['references'].append({**link, 'revision_id':
                            (revision_id or internal_identity('revision', operation_id))
                            if link['note_id'] == note_id else (target['head'] if target else None)})
            payload = revision_payload(payload)
            resource_ids = self._claim_resources(current, 'revision', identity(revision_id or
                internal_identity('revision', operation_id)), inherited if resources is None else resources)
            if metadata is not None:
                from .knowledge_markdown import image_targets
                import re
                for _, target in image_targets(payload['markdown']):
                    image = re.fullmatch(r'/api/note-repository/resources/([a-f0-9]{64})', target)
                    if not image or image[1] not in resource_ids:
                        raise RepositoryError('knowledge_image_authorization_required', 403)
            revision_id = identity(revision_id or internal_identity('revision', operation_id))
            if current.execute('SELECT 1 FROM note_revisions WHERE id=?', (revision_id,)).fetchone():
                raise RepositoryError('revision_conflict')
            ordinal = current.execute('SELECT COALESCE(MAX(ordinal),0)+1 FROM note_revisions WHERE note_id=?',
                                      (note_id,)).fetchone()[0]
            content_digest = digest({'payload': payload, 'resources': resource_ids})
            now = self.clock()
            current.execute('INSERT INTO note_revisions(id,note_id,parent,ordinal,payload,digest,run_id,created) '
                            'VALUES(?,?,?,?,?,?,NULL,?)',
                            (revision_id, note_id, expected_head, ordinal, canonical(payload), content_digest, now))
            if original:
                current.execute('INSERT INTO note_resource_maps(revision_id,original,resource_id,state,evidence) '
                    'SELECT ?,original,resource_id,state,evidence FROM note_resource_maps '
                    'WHERE revision_id=? AND instr(?,original)>0', (revision_id, prior, payload['markdown']))
            sequence = self.database.changed(current)
            current.execute('UPDATE note_records SET head=?,updated=?,sequence=? WHERE id=?',
                            (revision_id, now, sequence, note_id))
            if connection is None:
                from .knowledge import KnowledgeNotes
                KnowledgeNotes(self).check_links(current)
            result = {'note_id': note_id, 'revision_id': revision_id, 'digest': content_digest,
                      'sequence': sequence, 'saved': True}
            self.save_receipt(current, operation_id, 'revise', request, result)
            self.fault('revise_before_commit')
        self.fault('revise_after_commit')
        return result

    def begin_call(self, run_id, call_key, request_digest):
        with self.database.transaction() as connection:
            run = self.run(run_id, connection)
            self._writable(connection, run["note_id"])
            row = connection.execute("SELECT * FROM note_calls WHERE run_id=? AND call_key=?",
                                     (run_id, identity(call_key))).fetchone()
            if row:
                if row["request_digest"] != request_digest:
                    raise RepositoryError("call_conflict")
                if row["state"] == "saved":
                    return {"id": row["id"], "state": "saved", "result": json.loads(row["result"])}
                if row["state"] == "rejected":
                    raise RepositoryError("call_rejected")
                connection.execute("UPDATE note_calls SET state='uncertain',updated=? WHERE id=?", (self.clock(), row["id"]))
                connection.execute("UPDATE note_runs SET uncertain=1,state='paused',phase='charge_uncertain' WHERE id=?", (run_id,))
                uncertain = True
            else:
                if run["uncertain"]:
                    raise RepositoryError("charge_uncertain")
                latest = connection.execute("SELECT MAX(generation) FROM note_runs WHERE note_id=?", (run["note_id"],)).fetchone()[0]
                if run["generation"] != latest or run["state"] in ("cancelled", "succeeded", "pausing"):
                    raise RepositoryError("run_superseded")
                call_id = identity()
                now = self.clock()
                from .resume import documents, latest_version
                stages = documents(self, run_id, connection)
                mapping = latest_version(stages, 'resume-map')
                binding = mapping['target'] if mapping is not None else stages.get('model_binding', {})
                connection.execute("INSERT INTO note_calls VALUES(?,?,?,?,? ,NULL,'{}',?,?,?)",
                                   (call_id, run_id, call_key, request_digest, "intent", now, now, canonical(binding)))
                uncertain = False
        if uncertain:
            raise RepositoryError("charge_uncertain")
        self.fault("call_intent_committed")
        return {"id": call_id, "state": "intent"}

    def publish_repair(self, run_id, base_revision, payload, *, resources, operation_id, connection=None):
        """补图发布新不可变修订，与原模型结果收据分离，不回写已有版本。"""
        payload = revision_payload(payload)
        content_digest = digest({"payload": payload, "resources": sorted(set(resources))})
        request = {"run_id": identity(run_id), "base_revision": identity(base_revision), "digest": content_digest}
        with self.database.transaction(connection) as current:
            saved = self.receipt(current, operation_id, "repair", request)
            if saved is not None:
                return saved
            run = self.run(run_id, current)
            note = self._writable(current, run["note_id"])
            if run["state"] != "succeeded" or run["revision_id"] != base_revision or note["head"] != base_revision:
                raise RepositoryError("revision_changed")
            latest = current.execute("SELECT MAX(generation) FROM note_runs WHERE note_id=?", (run["note_id"],)).fetchone()[0]
            if run["generation"] != latest:
                raise RepositoryError("run_superseded")
            revision_id = identity()
            self._claim_resources(current, "revision", revision_id, resources)
            ordinal = current.execute("SELECT MAX(ordinal)+1 FROM note_revisions WHERE note_id=?", (run["note_id"],)).fetchone()[0]
            now = self.clock()
            current.execute("INSERT INTO note_revisions(id,note_id,parent,ordinal,payload,digest,run_id,created) VALUES(?,?,?,?,?,?,?,?)",
                (revision_id, run["note_id"], base_revision, ordinal, canonical(payload), content_digest, run_id, now))
            sequence = self.database.changed(current)
            current.execute("UPDATE note_records SET head=?,updated=?,sequence=? WHERE id=?", (revision_id, now, sequence, run["note_id"]))
            current.execute("UPDATE note_runs SET revision_id=?,updated=? WHERE id=?", (revision_id, now, run_id))
            from .media import retain_media
            retain_media(self, current, run, payload["completion"])
            result = {"saved": True, "note_id": run["note_id"], "run_id": run_id, "revision_id": revision_id, "sequence": sequence}
            self.save_receipt(current, operation_id, "repair", request, result)
            self.fault("repair_before_commit")
            return result

    def finish_call(self, call_id, result=None, *, rejected=False, uncertain=False, usage=None):
        require_public_metadata(result)
        require_public_metadata(usage or {})
        with self.database.transaction() as connection:
            row = connection.execute("SELECT * FROM note_calls WHERE id=?", (identity(call_id),)).fetchone()
            if row is None:
                raise RepositoryError("call_unavailable")
            state = "uncertain" if uncertain else "rejected" if rejected else "saved"
            encoded = None if state != "saved" else canonical(result)
            if row["state"] == "saved":
                if state != "saved" or row["result"] != encoded:
                    raise RepositoryError("call_conflict")
                return
            connection.execute("UPDATE note_calls SET state=?,result=?,usage=?,updated=? WHERE id=?",
                               (state, encoded, canonical(usage or {}), self.clock(), call_id))
            if uncertain:
                connection.execute("UPDATE note_runs SET uncertain=1,state=CASE WHEN state IN ('cancelled','succeeded') THEN state ELSE 'paused' END,phase='charge_uncertain' WHERE id=?",
                                   (row["run_id"],))
            self.fault("call_result_before_commit")
        self.fault("call_result_after_commit")

    def get(self, note_id, *, include_trash=False):
        from .provenance import Provenance
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN")
            note = dict(self._note(connection, note_id, include_trash=include_trash))
            note["revisions"] = []
            for row in connection.execute("SELECT * FROM note_revisions WHERE note_id=? ORDER BY ordinal DESC", (note_id,)):
                revision = dict(row)
                try:
                    revision["payload"] = json.loads(row["payload"])
                except (TypeError, ValueError):
                    raise RepositoryError("revision_integrity") from None
                revision["resources"] = [item[0] for item in connection.execute(
                    "SELECT resource_id FROM note_resource_refs WHERE owner_kind='revision' AND owner_id=? ORDER BY resource_id",
                    (row["id"],))]
                if digest({"payload": revision_payload(revision["payload"]), "resources": revision["resources"]}) != row["digest"]:
                    raise RepositoryError("revision_integrity")
                revision["resource_maps"] = Provenance.maps(connection, row["id"])
                note["revisions"].append(revision)
            run = connection.execute("SELECT id FROM note_runs WHERE note_id=? ORDER BY generation DESC LIMIT 1", (note_id,)).fetchone()
            note["run"] = self.run(run[0], connection) if run else None
            membership = connection.execute("SELECT group_id,position FROM note_memberships WHERE note_id=?", (note_id,)).fetchone()
            note["membership"] = dict(membership) if membership else None
            note["sequence"] = self.sequence(connection)
            note["provenance"] = Provenance(self).view(connection, note_id, details=True)
            note["cover"] = self.covers.view(connection, note_id)
            return note

    def state(self, note_id):
        """轻量同步只读身份和运行状态，不载入正文或恢复请求。"""
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN")
            note = self._note(connection, note_id)
            row = connection.execute("SELECT id,generation,state,phase,uncertain FROM note_runs WHERE note_id=? ORDER BY generation DESC LIMIT 1",
                                     (note_id,)).fetchone()
            run = dict(row) if row else None
            if run is not None:
                from .call_failures import latest
                run['failure'] = latest(connection, run['id'])
            return {"note_id": note_id, "head": note["head"], "sequence": note["sequence"], "run": run}

    def list(self, *, after=0, limit=100, include_trash=False):
        from .provenance import Provenance
        if type(limit) is not int or not 1 <= limit <= 1000 or type(after) is not int or after < 0:
            raise RepositoryError("invalid_cursor", 422)
        with closing(self.database.connect()) as connection:
            connection.execute("BEGIN")
            changes = connection.execute("SELECT id,sequence,'note' AS kind FROM note_records WHERE sequence>? "
                                         "UNION ALL SELECT d.note_id,d.sequence,'deleted' AS kind FROM note_deletions d "
                                         "WHERE d.sequence>? AND NOT EXISTS(SELECT 1 FROM note_records n WHERE n.id=d.note_id AND n.sequence>d.sequence) "
                                         "ORDER BY sequence,id LIMIT ?", (after, after, limit)).fetchall()
            notes, removed = [], []
            for change in changes:
                if change["kind"] == "deleted":
                    removed.append({"id": change["id"], "sequence": change["sequence"], "state": "purged"})
                    continue
                row = connection.execute("SELECT * FROM note_records WHERE id=?", (change["id"],)).fetchone()
                if row["trashed"] is not None and not include_trash:
                    removed.append({"id": row["id"], "sequence": row["sequence"], "state": "trashed"})
                    continue
                value = dict(row)
                head = connection.execute("SELECT payload FROM note_revisions WHERE id=?", (row["head"],)).fetchone()
                payload = json.loads(head[0]) if head else {}
                value["metadata"] = {key: payload.get(key, {}) for key in ("audio_meta", "source", "completion", "model", "form")}
                if not value["metadata"]["form"].get("video_url"):
                    preview = Provenance(self).form_preview(connection, row["id"])
                    for key, item in preview.items():
                        if not value["metadata"]["form"].get(key):
                            value["metadata"]["form"][key] = item
                value["metadata"]["audio_meta"] = {**self.covers.source(connection, row["id"]), **value["metadata"]["audio_meta"]}
                value["cover"] = self.covers.view(connection, row["id"])
                run = connection.execute("SELECT id FROM note_runs WHERE note_id=? ORDER BY generation DESC LIMIT 1", (row["id"],)).fetchone()
                value["run"] = self.run(run[0], connection) if run else None
                value["provenance"] = Provenance(self).view(connection, row["id"])
                notes.append(value)
            return {"notes": notes, "removed": removed, "sequence": self.sequence(connection),
                    "cursor": changes[-1]["sequence"] if changes else after, "more": len(changes) == limit,
                    "groups": [{**dict(row), "metadata": json.loads(row["metadata"])} for row in connection.execute("SELECT * FROM note_groups ORDER BY created,id")],
                    "memberships": [dict(row) for row in connection.execute("SELECT * FROM note_memberships ORDER BY group_id,position")]}

    def put_attachment(self, family, note_id, revision_id, kind, value, *, expected_version=0, operation_id=None):
        if family not in ("reading", "drafts") or kind not in ("markdown", "transcript", "chat"):
            raise RepositoryError("invalid_attachment", 422)
        table = "note_" + family
        request = {"family": family, "note_id": note_id, "revision_id": revision_id, "kind": kind,
                   "value": value, "expected_version": expected_version}
        with self.database.transaction() as connection:
            if operation_id is not None:
                saved = self.receipt(connection, operation_id, "attachment", request)
                if saved is not None:
                    return saved
            self._writable(connection, note_id)
            if revision_id and not connection.execute("SELECT 1 FROM note_revisions WHERE id=? AND note_id=?",
                                                     (identity(revision_id), note_id)).fetchone():
                raise RepositoryError("revision_unavailable")
            row = connection.execute(f"SELECT version FROM {table} WHERE note_id=? AND revision_id=? AND kind=?",
                                     (note_id, revision_id, kind)).fetchone()
            version = row[0] if row else 0
            if version != expected_version:
                raise RepositoryError("attachment_changed")
            connection.execute(f"INSERT INTO {table} VALUES(?,?,?,?,?,?) ON CONFLICT(note_id,revision_id,kind) "
                               "DO UPDATE SET value=excluded.value,version=excluded.version,updated=excluded.updated",
                               (note_id, revision_id, kind, canonical(value), version + 1, self.clock()))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, note_id))
            result = {"version": version + 1, "saved": True, "sequence": sequence}
            return self.save_receipt(connection, operation_id, "attachment", request, result) if operation_id is not None else result

    def attachments(self, note_id):
        with closing(self.database.connect()) as connection:
            self._note(connection, note_id)
            result = {}
            for family in ("reading", "drafts"):
                result[family] = [{**dict(row), "value": json.loads(row["value"])} for row in connection.execute(
                    f"SELECT * FROM note_{family} WHERE note_id=?", (note_id,))]
            result["conversations"] = [dict(row) for row in connection.execute("SELECT * FROM note_conversations WHERE note_id=?", (note_id,))]
            result["messages"] = [{**dict(row), "payload": json.loads(row["payload"])} for row in connection.execute(
                "SELECT m.* FROM note_messages m JOIN note_conversations c ON m.conversation_id=c.id WHERE c.note_id=? ORDER BY m.created,m.id",
                (note_id,))]
            return result

    def append_message(self, note_id, revision_id, conversation_id, message_id, payload):
        require_public_metadata(payload)
        if not isinstance(payload, dict) or set(payload) - {"role", "content", "status", "sources", "request_id", "context_eligible", "knowledge_token"}:
            raise RepositoryError("invalid_message", 422)
        with self.database.transaction() as connection:
            self._writable(connection, note_id)
            if not connection.execute("SELECT 1 FROM note_revisions WHERE id=? AND note_id=?", (revision_id, note_id)).fetchone():
                raise RepositoryError("revision_unavailable")
            conversation_id, message_id = identity(conversation_id), identity(message_id)
            if connection.execute("SELECT 1 FROM note_receipts WHERE id=? AND kind='conversation_deleted'",
                                  (internal_identity("conversation-deleted", conversation_id),)).fetchone():
                raise RepositoryError("conversation_deleted")
            conversation = connection.execute("SELECT * FROM note_conversations WHERE id=?", (conversation_id,)).fetchone()
            if conversation and (conversation["note_id"] != note_id or conversation["revision_id"] != revision_id):
                raise RepositoryError("conversation_conflict")
            previous = connection.execute("SELECT * FROM note_messages WHERE id=?", (message_id,)).fetchone()
            encoded, content_digest = canonical(payload), digest(payload)
            if previous:
                if previous["conversation_id"] != conversation_id or previous["digest"] != content_digest:
                    raise RepositoryError("message_conflict")
                return {"id": message_id, "saved": True}
            if payload.get("role") not in ("user", "assistant") or not isinstance(payload.get("content"), str):
                raise RepositoryError("invalid_message", 422)
            connection.execute("INSERT OR IGNORE INTO note_conversations VALUES(?,?,?,?)",
                               (conversation_id, note_id, revision_id, self.clock()))
            connection.execute("INSERT INTO note_messages VALUES(?,?,?,?,?)",
                               (message_id, conversation_id, encoded, content_digest, self.clock()))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, note_id))
            return {"id": message_id, "saved": True}

    def clear_chat(self, note_id, *, operation_id):
        request = {"note_id": identity(note_id)}
        with self.database.transaction() as connection:
            saved = self.receipt(connection, operation_id, "clear_chat", request)
            if saved is not None:
                return saved
            self._writable(connection, note_id)
            conversations = connection.execute("SELECT id FROM note_conversations WHERE note_id=?", (note_id,)).fetchall()
            for row in conversations:
                deleted = {"conversation_id": row[0]}
                self.save_receipt(connection, internal_identity("conversation-deleted", row[0]), "conversation_deleted", deleted,
                                  {"note_id": note_id, **deleted, "deleted": True})
                connection.execute("DELETE FROM note_messages WHERE conversation_id=?", (row[0],))
            connection.execute("DELETE FROM note_conversations WHERE note_id=?", (note_id,))
            for draft in connection.execute("SELECT revision_id,value FROM note_drafts WHERE note_id=? AND kind='chat'", (note_id,)).fetchall():
                value = json.loads(draft["value"])
                if isinstance(value, dict) and value.get("excluded"):
                    value["excluded"] = []
                    connection.execute("UPDATE note_drafts SET value=?,version=version+1,updated=? WHERE note_id=? AND revision_id=? AND kind='chat'",
                                       (canonical(value), self.clock(), note_id, draft["revision_id"]))
            sequence = self.database.changed(connection)
            connection.execute("UPDATE note_records SET sequence=? WHERE id=?", (sequence, note_id))
            return self.save_receipt(connection, operation_id, "clear_chat", request, {"saved": True, "note_id": note_id, "sequence": sequence})

    def save_groups(self, groups, memberships, *, expected_sequence, operation_id=None):
        if not isinstance(groups, list) or not isinstance(memberships, list):
            raise RepositoryError("invalid_groups", 422)
        with self.database.transaction() as connection:
            request = {"groups": groups, "memberships": memberships, "expected_sequence": expected_sequence}
            if operation_id is not None:
                saved = self.receipt(connection, operation_id, "groups", request)
                if saved is not None:
                    return saved
            if self.sequence(connection) != expected_sequence:
                raise RepositoryError("groups_changed")
            if len({identity(row["id"]) for row in groups}) != len(groups):
                raise RepositoryError("invalid_groups", 422)
            for row in groups:
                if not isinstance(row.get("name"), str) or not row["name"].strip():
                    raise RepositoryError("invalid_groups", 422)
                metadata = row.get("metadata", {})
                if not isinstance(metadata, dict) or set(metadata) - {"kind", "name", "bv", "fallbackName"} or (
                        metadata.get("kind", "manual") not in ("manual", "auto")) or any(not isinstance(value, str) for value in metadata.values()):
                    raise RepositoryError("invalid_groups", 422)
                connection.execute("INSERT INTO note_groups VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name,metadata=excluded.metadata",
                                   (row["id"], row["name"], row.get("created", self.clock()), canonical(metadata)))
            active_notes = {row[0] for row in connection.execute("SELECT id FROM note_records WHERE trashed IS NULL")}
            if {row["note_id"] for row in memberships} != active_notes or len(memberships) != len(active_notes):
                raise RepositoryError("groups_incomplete")
            connection.execute("DELETE FROM note_memberships WHERE note_id IN (SELECT id FROM note_records WHERE trashed IS NULL)")
            for row in memberships:
                self._writable(connection, row["note_id"])
                if type(row.get("position")) is not int or row["position"] < 0 or type(row.get("automatic", 0)) is not int or row.get("automatic", 0) not in (0, 1):
                    raise RepositoryError("invalid_membership", 422)
                group_id = row.get("group_id")
                if group_id is not None and group_id not in {value["id"] for value in groups}:
                    raise RepositoryError("group_unavailable")
                connection.execute("INSERT INTO note_memberships VALUES(?,?,?,?)",
                                   (row["note_id"], group_id, row["position"], row.get("automatic", 0)))
            supplied = {row["id"] for row in groups}
            for row in connection.execute("SELECT id FROM note_groups").fetchall():
                if row["id"] not in supplied:
                    connection.execute("UPDATE note_memberships SET group_id=NULL WHERE group_id=?", (row["id"],))
                    connection.execute("DELETE FROM note_groups WHERE id=?", (row["id"],))
            result = {"saved": True, "sequence": self.database.changed(connection)}
            return self.save_receipt(connection, operation_id, "groups", request, result) if operation_id is not None else result
