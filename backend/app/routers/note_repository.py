"""稳定笔记／修订及直接附属记录接口；不接受客户端指定物理目录。"""

from fastapi import APIRouter, Request
from pydantic import StrictBool, StrictInt, StrictStr

from bilinote_runtime.note_repository.http import Contract, RepositoryRoute, PinnedFileResponse, runtime_for, writable_runtime


router = APIRouter(prefix="/note-repository", route_class=RepositoryRoute)


class CreateNote(Contract):
    note_id: StrictStr
    operation_id: StrictStr


class CacheCover(Contract):
    retry: StrictBool = False


class ReviseNote(Contract):
    operation_id: StrictStr
    expected_head: StrictStr | None
    markdown: StrictStr | None = None
    restore_revision: StrictStr | None = None
    related: list[dict] | None = None
    dependencies: dict[StrictStr, StrictStr] | None = None


class KnowledgeExport(Contract):
    allowed_notes: list[StrictStr]
    note_id: StrictStr | None = None
    revision_id: StrictStr | None = None


class KnowledgePreview(Contract):
    expected_head: StrictStr
    markdown: StrictStr


class Attachment(Contract):
    operation_id: StrictStr | None = None
    revision_id: StrictStr
    kind: StrictStr
    value: dict
    expected_version: StrictInt = 0


class Message(Contract):
    revision_id: StrictStr
    conversation_id: StrictStr
    message_id: StrictStr
    payload: dict


class Groups(Contract):
    operation_id: StrictStr | None = None
    groups: list[dict]
    memberships: list[dict]
    expected_sequence: StrictInt


class ArchiveNote(Contract):
    item_id: StrictStr
    expected_head: StrictStr | None
    expected_generation: StrictInt


class CapacityNote(Contract):
    permanent: StrictBool
    operation_id: StrictStr


class RestoreNote(Contract):
    target_group: StrictStr | None = None
    group_confirmed: StrictBool = False


class PurgeNote(Contract):
    operation_id: StrictStr
    confirmed: StrictBool


class ClearSourceMarker(PurgeNote):
    source_id: StrictStr
    task_id: StrictStr
    expected_sequence: StrictInt


class ClearChat(Contract):
    operation_id: StrictStr


class ResumeRun(Contract):
    run_id: StrictStr
    model_id: StrictInt | None = None
    model_revision: StrictStr | None = None
    operation_id: StrictStr
    confirmed: StrictBool


@router.get("/status")
def status(request: Request):
    runtime = getattr(request.app.state, "note_repository_runtime", None)
    if runtime is None:
        return {"enabled": False}
    return {"enabled": True, **runtime.repository.info(), **runtime.activity()}


@router.get("/notes")
def notes(request: Request, after: int = 0, limit: int = 100):
    runtime = runtime_for(request)
    value = runtime.repository.list(after=after, limit=limit)
    if runtime.queue_snapshots is not None:
        controls = runtime.queue_snapshots([note['id'] for note in value['notes']])
        for note in value['notes']:
            note['queue'] = controls.get(note['id'])
    return value


@router.post("/notes")
def create_note(body: CreateNote, request: Request):
    return writable_runtime(request).repository.create_note(note_id=body.note_id, operation_id=body.operation_id)


@router.delete("/uploads/{upload_id}")
def discard_upload(upload_id: str, request: Request):
    return writable_runtime(request).uploads.discard(upload_id)


@router.get("/uploads")
def uploads(request: Request):
    return runtime_for(request).uploads.list()


@router.get("/notes/{note_id}")
def note(note_id: str, request: Request):
    return runtime_for(request).repository.get(note_id)


@router.post('/notes/{note_id}/revisions')
def revise_note(note_id: str, body: ReviseNote, request: Request):
    repository = writable_runtime(request, saving=True).repository
    with repository.activities.operation(note_id):
        if body.related is not None or body.dependencies is not None:
            from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
            if body.restore_revision is not None or body.related is None or body.dependencies is None:
                from bilinote_runtime.note_repository.contracts import RepositoryError
                raise RepositoryError('invalid_revision', 422)
            return KnowledgeNotes(repository).revise_edit(note_id, body.markdown, expected_head=body.expected_head,
                operation_id=body.operation_id, related=body.related, dependencies=body.dependencies)
        return repository.revise(note_id, body.markdown, expected_head=body.expected_head,
            operation_id=body.operation_id, restore_revision=body.restore_revision)


@router.post('/notes/{note_id}/knowledge-preview')
def preview_knowledge(note_id: str, body: KnowledgePreview, request: Request):
    from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
    return KnowledgeNotes(runtime_for(request).repository).preview_edit(note_id, body.expected_head, body.markdown)


@router.get('/knowledge/courses/{course_id}')
def knowledge_notes(course_id: str, request: Request):
    from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
    return {'items': KnowledgeNotes(runtime_for(request).repository).listing(course_id)}


@router.post('/knowledge/courses/{course_id}/export')
def knowledge_export(course_id: str, body: KnowledgeExport, request: Request):
    from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
    return KnowledgeNotes(runtime_for(request).repository).export(course_id, allowed_notes=body.allowed_notes,
                                                                 note_id=body.note_id, revision_id=body.revision_id)


@router.get('/knowledge/courses/{course_id}/receipts/{operation_id}')
def knowledge_receipt(course_id: str, operation_id: str, request: Request):
    from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
    return {'receipt': KnowledgeNotes(runtime_for(request).repository).receipt(course_id, operation_id)}


@router.post("/notes/{note_id}/cover")
def cover(note_id: str, body: CacheCover, request: Request):
    runtime = writable_runtime(request)
    return runtime.repository.covers.cache(note_id, retry=body.retry, cancelled=lambda: not runtime.accepting)


@router.post('/notes/{note_id}/resume-plan')
def resume_plan(note_id: str, body: ResumeRun, request: Request):
    from bilinote_runtime.note_repository.resume import attach_run
    from bilinote_runtime.note_repository.contracts import RepositoryError
    runtime = writable_runtime(request)
    if body.confirmed is not True:
        raise RepositoryError('confirmation_required')
    if runtime.repository.run(body.run_id)['note_id'] != note_id:
        raise RepositoryError('run_identity_mismatch')
    from contextlib import closing
    from bilinote_runtime.note_repository.contracts import strict_json
    with closing(runtime.repository.database.connect()) as connection:
        receipt = connection.execute("SELECT result FROM note_receipts WHERE id=? AND kind='resume_mapping'", (body.operation_id,)).fetchone()
        if receipt:
            result = strict_json(receipt[0])
            expected = {'model_id': body.model_id, 'revision': body.model_revision} if body.model_id is not None else None
            if result.get('note_id') != note_id or result.get('run_id') != body.run_id or result.get('model_binding') != expected:
                raise RepositoryError('idempotency_conflict')
            return result
    target = None
    if body.model_id is not None:
        if runtime.model_resolver is None:
            raise RepositoryError('model_configuration_unavailable')
        target = runtime.model_resolver(body.model_id)
        if target['registry_binding']['revision'] != body.model_revision:
            raise RepositoryError('model_changed')
    return attach_run(runtime.repository, body.run_id, target=target, operation_id=body.operation_id, confirmed=body.confirmed)


@router.get("/notes/{note_id}/attachments")
def attachments(note_id: str, request: Request):
    return runtime_for(request).repository.attachments(note_id)


@router.put("/notes/{note_id}/attachments/{family}")
def attachment(note_id: str, family: str, body: Attachment, request: Request):
    return writable_runtime(request, saving=True).repository.put_attachment(family, note_id, body.revision_id, body.kind,
                                                               body.value, expected_version=body.expected_version,
                                                               operation_id=body.operation_id)


@router.post("/notes/{note_id}/messages")
def message(note_id: str, body: Message, request: Request):
    return writable_runtime(request, saving=True).repository.append_message(note_id, body.revision_id, body.conversation_id,
                                                               body.message_id, body.payload)


@router.put("/groups")
def groups(body: Groups, request: Request):
    return writable_runtime(request, saving=True).repository.save_groups(body.groups, body.memberships,
                                                           expected_sequence=body.expected_sequence, operation_id=body.operation_id)


@router.post("/notes/{note_id}/clear-chat")
def clear_chat(note_id: str, body: ClearChat, request: Request):
    return writable_runtime(request).repository.clear_chat(note_id, operation_id=body.operation_id)


@router.get("/resources/{resource_id}")
def resource(resource_id: str, request: Request):
    runtime = runtime_for(request)
    reader_id, record, path = runtime.repository.resources.pin_read(resource_id)
    # 图片等实体以稳定身份提供；二进制类型不以活动HTML内联执行。
    return PinnedFileResponse(path, media_type=record["mime"], release=lambda: runtime.repository.resources.release_read(reader_id), headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        "ETag": '"' + record["sha256"] + '"'})


@router.get("/trash")
def trash(request: Request):
    return runtime_for(request).trash.list()


@router.get("/source-deletions")
def source_deletions(request: Request):
    from bilinote_runtime.note_repository.provenance import Provenance
    return {"markers": Provenance(runtime_for(request).repository).markers()}


@router.post("/source-deletions/clear")
def clear_source_deletion(body: ClearSourceMarker, request: Request):
    from bilinote_runtime.note_repository.provenance import Provenance
    return Provenance(writable_runtime(request).repository).clear_marker(
        body.source_id, body.task_id, operation_id=body.operation_id, confirmed=body.confirmed, expected_sequence=body.expected_sequence)


@router.post("/notes/{note_id}/trash")
def recycle(note_id: str, body: ArchiveNote, request: Request):
    return writable_runtime(request).trash.archive(note_id, item_id=body.item_id,
        expected_head=body.expected_head, expected_generation=body.expected_generation, check_identity=True)


@router.post("/trash/maintain")
def maintain(request: Request):
    return writable_runtime(request).trash.maintain()


@router.post("/trash/{item_id}/capacity")
def capacity(item_id: str, body: CapacityNote, request: Request):
    return writable_runtime(request).trash.capacity(item_id, permanent=body.permanent, operation_id=body.operation_id)


@router.post("/trash/{item_id}/restore")
def restore(item_id: str, body: RestoreNote, request: Request):
    return writable_runtime(request).trash.restore(item_id, target_group=body.target_group,
                                                  group_confirmed=body.group_confirmed)


@router.post("/trash/{item_id}/purge")
def purge(item_id: str, body: PurgeNote, request: Request):
    return writable_runtime(request).trash.purge(item_id, operation_id=body.operation_id, confirmed=body.confirmed)
