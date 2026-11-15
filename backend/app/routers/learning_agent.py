"""新学习页的薄HTTP适配；只代理独立Agent Server，不推进业务状态机。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
import uuid
from functools import lru_cache
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import httpx
from fastapi import APIRouter, Body, Request
from fastapi.responses import JSONResponse, StreamingResponse
from bilinote_runtime.learning_model_plan import operation_for
from bilinote_runtime.profile import agent_url
from app.services.learning.agent.contracts import COMMANDS


router = APIRouter(prefix='/api/learning-agent')
PUBLIC_FIELDS = {'id', 'protocol', 'name', 'created_at', 'updated_at', 'phase', 'status', 'revision',
    'goal', 'unit_index', 'failure', 'preparation', 'model_mode', 'usage', 'activity', 'units', 'events',
    'source_count', 'readonly', 'guide_history', 'observability_missing', 'review_count',
    'model_plan', 'model_plan_pending', 'model_switch_available', 'framework',
    'learning_tools', 'evidence', 'source_tasks', 'resource_budget', 'resource_uncertain', 'review_round',
    'review_stage', 'knowledge_environment', 'knowledge_summary', 'review_suggestions', 'related_memories',
    'unit_completed', 'next_unit_title', 'unit_boundary', 'tools_revision', 'monitoring'}
ACTIVITY_FIELDS = {'kind', 'title', 'body', 'options', 'hint', 'references', 'answer_prompt',
                   'status', 'feedback', 'review_available', 'selection_feedback',
                   'next_unit_title', 'summary_confirmed'}


@lru_cache(maxsize=1)
def framework_projector():
    """薄适配器加载固定的纯展示模块，不经app包初始化下载器或转录器。"""
    path = Path(__file__).resolve().parents[1] / 'services/learning/agent/course_framework.py'
    spec = spec_from_file_location('_bilinote_framework_projection', path)
    if spec is None or spec.loader is None:
        raise ValueError('projection_unavailable')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.framework_projection


class AgentRest:
    """只实现现有薄网关使用的REST，不给主环境安装另一套SDK或编排器。"""

    def __init__(self, http):
        self.http = http
        self.threads = SimpleNamespace(get=self.thread, get_state=self.state,
                                       search=self.search, create=self.create_thread)
        self.runs = SimpleNamespace(list=self.runs_list, create=self.create_run, join_stream=self.stream)
        self.store = SimpleNamespace(get_item=self.get_item, put_item=self.put_item)

    async def request(self, method, path, **kwargs):
        response = await self.http.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json() if response.content else None

    async def thread(self, identifier):
        return await self.request('GET', f'/threads/{Bridge.identifier(identifier)}')

    async def state(self, identifier):
        return await self.request('GET', f'/threads/{Bridge.identifier(identifier)}/state')

    async def search(self, **kwargs):
        return await self.request('POST', '/threads/search', json=kwargs)

    async def create_thread(self, **kwargs):
        return await self.request('POST', '/threads', json=kwargs)

    async def runs_list(self, identifier, **kwargs):
        return await self.request('GET', f'/threads/{Bridge.identifier(identifier)}/runs', params=kwargs)

    async def create_run(self, identifier, assistant_id, **kwargs):
        return await self.request('POST', f'/threads/{Bridge.identifier(identifier)}/runs',
            json={'assistant_id': assistant_id, **{key: value for key, value in kwargs.items() if value is not None}})

    @staticmethod
    def namespace(namespace):
        if any(not isinstance(label, str) or not label or '.' in label for label in namespace):
            raise ValueError()
        return '.'.join(namespace)

    async def get_item(self, namespace, key):
        return await self.request('GET', '/store/items', params={'namespace': self.namespace(namespace), 'key': key})

    async def put_item(self, namespace, key, value):
        self.namespace(namespace)
        return await self.request('PUT', '/store/items', json={'namespace': list(namespace), 'key': key, 'value': value})

    async def stream(self, identifier, run_id, stream_mode, last_event_id=None):
        headers = {'Last-Event-ID': last_event_id} if last_event_id else {}
        params = {'stream_mode': stream_mode, 'cancel_on_disconnect': False}
        path = f'/threads/{Bridge.identifier(identifier)}/runs/{Bridge.identifier(run_id)}/stream'
        async with self.http.stream('GET', path, params=params, headers=headers) as response:
            response.raise_for_status()
            event, data = 'message', []
            async for line in response.aiter_lines():
                if not line:
                    if data:
                        yield SimpleNamespace(event=event, data=json.loads('\n'.join(data)))
                    event, data = 'message', []
                elif line.startswith('event:'):
                    event = line[6:].lstrip(' ')
                elif line.startswith('data:'):
                    data.append(line[5:].lstrip(' '))
            if data:
                yield SimpleNamespace(event=event, data=json.loads('\n'.join(data)))


class Bridge:
    def __init__(self, instance='live', transport=None):
        self.instance = instance
        self.closing = False
        self.exit_attempt = None
        self.pending_starts = 0
        self.transcript_service = None
        self.http = httpx.AsyncClient(base_url=agent_url(), trust_env=False,
            transport=transport or httpx.AsyncHTTPTransport(retries=0), timeout=httpx.Timeout(15, read=None))
        self.client = AgentRest(self.http)

    async def close(self):
        await self.http.aclose()


    async def identity(self):
        response = await self.http.get('/learning/health')
        response.raise_for_status()
        value = response.json()
        if value.get('service') != 'bilinote-learning-agent' or value.get('protocol') != 4 or value.get('instance') != self.instance:
            raise ValueError('service_identity_mismatch')
        return value

    @staticmethod
    def identifier(value):
        return str(uuid.UUID(value))

    async def snapshot(self, identifier):
        identifier = self.identifier(identifier)
        thread = await self.client.threads.get(identifier)
        if thread.get('metadata', {}).get('learning_protocol') != 4:
            raise ValueError('readonly_course')
        state = await self.client.threads.get_state(identifier)
        values = state.get('values') or {}
        view = {key: deepcopy(value) for key, value in (values.get('public') or {}).items() if key in PUBLIC_FIELDS}
        course = await self.item(identifier, 'course', 'current')
        if course and course['revision'] != view.get('revision'):
            # Store提交成功但执行检查点尚未更新时，只重建展示投影，不在适配层推进业务。
            view = {key: deepcopy(value) for key, value in course.items() if key in PUBLIC_FIELDS}
            view['activity'] = await self.activity(identifier, course.get('activity_ref'))
            view['units'] = [await self.item(identifier, 'units', key) for key in course.get('unit_refs', [])]
            view['events'] = [await self.item(identifier, 'events', key) for key in course.get('event_refs', [])[-30:]]
            view['source_count'] = len(course.get('sources', []))
            view['framework'] = framework_projector()(course, view['units'])
        view['sources'] = [{key: item[key] for key in ('id', 'title', 'revision')} for item in (course or {}).get('sources', [])]
        if (course or {}).get('learning_tools') is not None or (course or {}).get('knowledge_environment') is not None:
            resources = await self.http.get('/learning/courses/' + identifier + '/resources')
            resources.raise_for_status()
            view.update({key: value for key, value in resources.json().items()
                         if key in ('evidence', 'source_tasks', 'resource_budget', 'related_memories',
                                     'knowledge_summary', 'review_suggestions', 'unit_completed', 'next_unit_title',
                                     'saved_result_available')})
        if course:
            if course.get('state_version') != 1:
                view.update(readonly=True, readonly_reason='learning_state_invalid')
            view['knowledge_environment'] = deepcopy(course.get('knowledge_environment', {}))
            if course.get('learning_tools') is not None:
                view['learning_tools'] = deepcopy(course['learning_tools'])
            for key in ('unit_boundary', 'tools_revision'):
                if key in course:
                    view[key] = deepcopy(course[key])
        view['id'] = identifier
        view['transport_status'] = thread['status']
        if thread['status'] == 'busy':
            view['status'] = 'running'
            running = await self.client.runs.list(identifier, status='running', limit=1)
            if not running:
                running = await self.client.runs.list(identifier, status='pending', limit=1)
            if running:
                view['active_run_id'] = running[0]['run_id']
        elif thread['status'] == 'error':
            view.update(status='failed', failure='execution_failed')
        status = (await self.http.get('/learning/settings')).json()
        model_revision = (course or values.get('course') or {}).get('model_revision')
        if model_revision:
            if status.get('model_managed'):
                result = await self.http.post('/learning/binding', json={
                    'model_revision': model_revision,
                    'model_plan': (course or {}).get('model_plan')})
                result.raise_for_status()
                valid = result.json().get('valid') is True
                if valid and result.json().get('model_plan'):
                    view['model_plan'] = result.json()['model_plan']
                view['model_plan_pending'] = bool((course or {}).get('pending_model_plan'))
                view['model_switch_available'] = ((course or {}).get('status') in ('waiting', 'paused')
                    and not (course or {}).get('pending_result_ref') and (course or {}).get('failure') in (None, 'provider_rejected'))
                if (course or {}).get('failure') == 'provider_rejected':
                    latest = next((row.get('receipt') for row in reversed(course.get('usage', [])) if row.get('receipt')), None)
                    key = course.get('uncertain_call') or latest
                    rejected = await self.item(identifier, 'calls', key) if key else None
                    if course.get('uncertain_call') and rejected and rejected.get('status') == 'complete':
                        rejected = await self.item(identifier, 'calls', latest) if latest else None
                    operation = operation_for(course['phase'])
                    expected_binding = (course.get('model_plan') or {}).get('roles', {}).get(operation, {}).get('binding')
                    if (not rejected or rejected.get('status') != 'failed'
                            or rejected.get('category') != 'provider_rejected' or rejected.get('operation') != operation
                            or rejected.get('model_binding') != expected_binding or not isinstance(rejected.get('input'), list)
                            or (rejected.get('resume_context') and rejected['resume_context'].get('model_revision') != model_revision)):
                        view['model_switch_available'] = False
                if (course or {}).get('uncertain_call'):
                    receipt = await self.item(identifier, 'calls', course['uncertain_call'])
                    if not receipt or receipt.get('status') not in ('complete', 'failed'):
                        view['model_switch_available'] = False
            else:
                valid = status.get('configuration_revision') == model_revision
            if not valid:
                view.update(readonly=True, readonly_reason='model_changed')
                if (course or {}).get('activity_ref'):
                    view['model_switch_available'] = False
        return view

    async def item(self, identifier, kind, key):
        try:
            item = await self.client.store.get_item(('bilinote-learning-v4', identifier, kind), key=key)
            return item['value'] if item else None
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return None
            raise

    async def activity(self, identifier, key):
        value = await self.item(identifier, 'activities', key) if key else None
        if not value:
            return None
        result = {'id': key, **{name: item for name, item in value.items() if name in ACTIVITY_FIELDS}}
        if value.get('display_options'):
            result['options'] = deepcopy(value['display_options'])
        return result

    async def start(self, identifier, command=None, resume=None):
        if self.closing:
            raise ValueError('desktop_closing')
        self.pending_starts += 1
        try:
            return await self.client.runs.create(identifier, 'learning', input={'command': command} if command else None,
                command={'resume': resume} if resume else None, config={'recursion_limit': 2147483647},
                multitask_strategy='reject', stream_mode=['updates', 'custom'], stream_subgraphs=True,
                stream_resumable=True, durability='sync')
        finally:
            self.pending_starts -= 1

    async def pause_busy(self, attempt):
        await self.identity()
        while self.pending_starts:
            await asyncio.sleep(.02)
        offset = 0
        while self.closing and self.exit_attempt == attempt:
            rows = await self.client.threads.search(metadata={'learning_protocol': 4}, status='busy', offset=offset, limit=100)
            for thread in rows:
                if not self.closing or self.exit_attempt != attempt:
                    return
                await self.client.store.put_item(('bilinote-learning-v4', self.identifier(thread['thread_id']), 'control'),
                                                 'pause', {'requested': True})
            if len(rows) < 100:
                return
            offset += len(rows)

    async def idle(self):
        status = await self.identity()
        if status.get('pending_saves'):
            return False
        rows = await self.client.threads.search(metadata={'learning_protocol': 4}, status='busy', limit=1)
        if rows or self.pending_starts:
            return False
        if self.transcript_service:
            try:
                return await asyncio.to_thread(self.transcript_service.flush)
            except Exception:
                return False
        return True


def bridge(request: Request) -> Bridge:
    return request.app.state.bridge


@router.get('/memories')
@router.post('/memories')
async def project_memories(request: Request):
    remote, writing = None, False
    try:
        remote = bridge(request)
        await remote.identity()
        if request.method == 'POST' and remote.closing:
            raise ValueError('desktop_closing')
        writing = request.method == 'POST'
        if writing:
            remote.pending_starts += 1
        response = await remote.http.request(request.method, '/learning/memories',
            params=dict(request.query_params) if request.method == 'GET' else None,
            json=await request.json() if request.method == 'POST' else None)
        return JSONResponse(response.json(), status_code=response.status_code)
    except Exception as error:
        return await failed(error)
    finally:
        if writing and remote is not None:
            remote.pending_starts -= 1


@router.get('/courses/{identifier}/knowledge-notes')
@router.put('/courses/{identifier}/knowledge-notes')
@router.get('/courses/{identifier}/knowledge-notes/{module_id}')
@router.put('/courses/{identifier}/knowledge-notes/{module_id}')
async def read_knowledge_notes(identifier: str, request: Request, module_id: str | None = None):
    remote, writing = None, request.method == 'PUT'
    started = False
    try:
        remote = bridge(request)
        identifier = remote.identifier(identifier)
        await remote.identity()
        path = '/learning/courses/' + identifier + '/knowledge-notes'
        if module_id is not None:
            if len(module_id) != 64 or any(char not in '0123456789abcdef' for char in module_id):
                raise ValueError('invalid_input')
            path += '/' + module_id
        if writing:
            if remote.closing:
                raise ValueError('desktop_closing')
            remote.pending_starts += 1
            started = True
        response = await remote.http.request(request.method, path,
            json=await request.json() if writing else None)
        return JSONResponse(response.json(), status_code=response.status_code)
    except Exception as error:
        return await failed(error)
    finally:
        if started:
            remote.pending_starts -= 1


@router.get('/courses/{identifier}/knowledge-notes/operations/{operation_id}')
async def knowledge_notes_operation(identifier: str, operation_id: str, request: Request):
    try:
        from bilinote_runtime.note_repository.contracts import identity
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        intent = await remote.item(identifier, 'knowledge-review-intents', identity(operation_id))
        if intent is None:
            return {'status': 'not_found'}
        course = await remote.item(identifier, 'course', 'current')
        if intent['status'] == 'rejected':
            return {'status': 'rejected', 'reason': intent.get('reason')}
        decision = await remote.item(identifier, 'note-task-decisions', operation_id)
        committed = course.get('last_commit') == operation_id or decision and decision['status'] == 'complete'
        if intent['status'] != 'complete' and (committed or decision and decision['status'] == 'prepared'):
            return {'status': 'pending', 'reason': 'summary_save_pending', 'dispatched': False}
        return {'status': 'complete' if intent['status'] == 'complete' else 'pending',
                'run_id': intent.get('run_id'), 'dispatched': intent.get('dispatched', False)}
    except Exception as error:
        return await failed(error)


async def publish_knowledge_notes(remote, identifier, request, value):
    from bilinote_runtime.note_repository.http import writable_runtime
    from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
    from bilinote_runtime.note_repository.contracts import RepositoryError, digest
    proposal = value if value['kind'] == 'review_notes' else value['answer']
    notes = None
    remote.pending_starts += 1
    try:
        repository = writable_runtime(request, saving=True).repository
        notes = KnowledgeNotes(repository)
        receipt = notes.receipt(identifier, value['request_id'])
        if receipt is not None:
            if ((receipt.get('context') or {}).get('proposal_revision') != proposal.get('proposal_revision')
                    or (receipt.get('context') or {}).get('submission_digest') != digest(proposal.get('documents'))):
                raise ValueError('stale_summary')
        else:
            response = await remote.http.get('/learning/courses/' + identifier + '/knowledge-notes')
            response.raise_for_status()
            state = response.json()
            if state['revision'] != proposal.get('proposal_revision'):
                raise ValueError('stale_summary')
            edits = proposal.get('documents')
            if not isinstance(edits, list) or not edits:
                raise ValueError('invalid_input')
            available = {row['module_id']: row for row in state['documents']}
            course = await remote.item(identifier, 'course', 'current')
            evidence_by_id = {row['id']: row for row in state.get('evidence', [])}
            chosen, seen = [], set()
            for edit in edits:
                if (not isinstance(edit, dict) or set(edit) != {'module_id', 'markdown'}
                        or not isinstance(edit['markdown'], str) or edit['module_id'] in seen):
                    raise ValueError('invalid_input')
                row = available.get(edit['module_id'])
                if row is None:
                    raise ValueError('stale_summary')
                if row['module_id'] in state.get('blocked_modules', []):
                    raise RepositoryError('knowledge_structure_invalid', details=[{
                        'path': ['documents', row['module_id']], 'type': 'knowledge_dispute_pending',
                        'expected': '先在待决定的疑点中选择处理方式，核对后再确认相关正文。'}])
                seen.add(edit['module_id'])
                for key in row['source_refs']:
                    if key in state['source_bindings']:
                        continue
                    evidence = evidence_by_id.get(key)
                    if not evidence or key not in course.get('evidence_refs', []):
                        raise ValueError('source_denied')
                    capability = 'web' if evidence['kind'] == 'web' else evidence['kind']
                    if (course.get('learning_tools', {}).get('enabled') is not True
                            or course['learning_tools'].get(capability) is not True):
                        raise ValueError('source_denied')
                    if evidence['kind'] == 'memory':
                        memory = await remote.client.store.get_item(('bilinote-learning-v4', 'project-memory', 'records'), key=evidence['memory_id'])
                        record = memory.get('value') if memory else None
                        from app.services.learning.agent.memory import applicable
                        if (not record or record.get('status') != 'ready' or record['revision'] != evidence['memory_revision']
                                or not applicable(record, course.get('knowledge_environment', {}))):
                            raise ValueError('source_denied')
                        reference = record.get('summary_ref')
                        if reference and await asyncio.to_thread(lambda: repository.get(reference['note_id'])['head']) != reference['revision']:
                            raise ValueError('knowledge_reference_changed')
                sources = [state['source_bindings'][key] for key in row['source_refs'] if key in state['source_bindings']]
                if not sources and not any(evidence_by_id.get(key, {}).get('representation') == 'body' for key in row['source_refs']):
                    raise ValueError('source_denied')
                chosen.append({'module_id': row['module_id'], 'note_id': row['note_id'],
                    'markdown': edit['markdown'], 'expected_head': row['expected_head'],
                    'sources': sources, 'bindings': row['bindings'],
                    'evidence': [next((evidence for evidence in state.get('evidence', []) if evidence['id'] == key), {'id': key})
                                 for key in row['source_refs']]})
            allowed_sources = {row['note_id']: row['revision_id'] for row in state['source_bindings'].values()}
            if course.get('learning_tools', {}).get('memory'):
                for evidence_id in course.get('active_memory_refs', []):
                    evidence = await remote.item(identifier, 'evidence', evidence_id)
                    if not evidence or evidence.get('kind') != 'memory':
                        continue
                    memory = await remote.client.store.get_item(('bilinote-learning-v4', 'project-memory', 'records'), key=evidence['memory_id'])
                    record = memory.get('value') if memory else None
                    reference = record.get('summary_ref') if record and record.get('status') == 'ready' else None
                    if reference and record['revision'] == evidence['memory_revision']:
                        allowed_sources[reference['note_id']] = reference['revision']
            context = {'proposal_revision': state['revision'], 'submission_digest': digest(proposal['documents']),
                       'proposals': {key: available[key]['revision'] for key in seen}}
            chosen = await asyncio.to_thread(notes.localize_images, chosen, operation_id=value['request_id'],
                authorized=course.get('learning_tools', {}).get('images') is True, evidence=state.get('evidence', []))
            receipt = await asyncio.to_thread(notes.publish, identifier, chosen,
                operation_id=value['request_id'], allowed_sources=allowed_sources, context=context)
        command = {key: deepcopy(item) for key, item in proposal.items() if key != 'documents'}
        command.update(receipt_id=value['request_id'])
        if value['kind'] == 'review_notes':
            return {**value, **command}
        return {**value, 'answer': command}
    except (RepositoryError, ValueError) as error:
        reason = error.code if isinstance(error, RepositoryError) else str(error)
        if reason not in ('stale_summary', 'invalid_input', 'source_denied', 'revision_changed',
                          'knowledge_reference_changed', 'knowledge_structure_invalid', 'operation_conflict',
                          'knowledge_image_authorization_required', 'knowledge_image_save_pending'):
            reason = 'knowledge_publish_failed'
        if notes is not None and reason != 'knowledge_image_save_pending' and notes.receipt(identifier, value['request_id']) is None:
            intent = await remote.item(identifier, 'knowledge-review-intents', value['request_id'])
            if intent:
                await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'knowledge-review-intents'),
                    value['request_id'], {**intent, 'status': 'rejected', 'reason': reason})
        failure = ValueError(reason)
        failure.details = error.details if isinstance(error, RepositoryError) else []
        raise failure from None
    finally:
        remote.pending_starts -= 1



@router.get('/transcriber')
async def transcriber_settings(request: Request):
    try:
        await bridge(request).identity()
        from app.services.transcriber_config_manager import TranscriberConfigManager
        value = await asyncio.to_thread(lambda: TranscriberConfigManager().get_config())
        return {key: value[key] for key in ('transcriber_type', 'whisper_model_size')}
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/monitoring')
@router.get('/courses/{identifier}/monitoring/details')
@router.post('/courses/{identifier}/monitoring/decision')
async def course_monitoring(identifier: str, request: Request):
    try:
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        if request.method == 'POST' and remote.closing:
            raise ValueError('desktop_closing')
        suffix = request.url.path.split('/monitoring', 1)[1]
        response = await remote.http.request(request.method,
            '/learning/courses/' + identifier + '/monitoring' + suffix,
            json=await request.json() if request.method == 'POST' else None)
        if response.status_code != 200:
            return JSONResponse(response.json(), status_code=response.status_code)
        result = response.json()
        course = await remote.snapshot(identifier)
        if isinstance(result.get('monitoring'), dict):
            result['monitoring']['active_run_id'] = course.get('active_run_id')
        result.update(course=course, course_revision=course['revision'])
        return JSONResponse(result)
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/evidence/{evidence_id}')
async def course_evidence(identifier: str, evidence_id: str, request: Request):
    try:
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        if not evidence_id.startswith('evidence-') or len(evidence_id) != 73:
            raise ValueError('source_denied')
        response = await remote.http.get('/learning/courses/' + identifier + '/evidence/' + evidence_id,
                                         params={'offset': request.query_params.get('offset', 0)})
        return JSONResponse(response.json(), status_code=response.status_code)
    except Exception as error:
        return await failed(error)


@router.post('/courses/{identifier}/transcript')
async def course_transcript(identifier: str, request: Request, value: dict = Body(...)):
    from app.services.learning.transcript_completion import TranscriptCompletion, TranscriptFailure
    try:
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        course = await remote.item(identifier, 'course', 'current')
        policy = (course or {}).get('learning_tools') or {}
        if (not course or not course.get('body_authorized') or policy.get('enabled') is not True
                or policy.get('transcript') is not True or set(value) -
                    {'source_id', 'source_revision', 'operation_id', 'existing_only'}):
            raise ValueError('source_denied')
        source = next((row for row in course['sources'] if row['id'] == value.get('source_id')
                       and row['revision'] == value.get('source_revision')), None)
        if source is None:
            raise ValueError('source_denied')
        response = await remote.http.post('/learning/media-source', json={'source': source})
        if response.status_code != 200:
            return JSONResponse({'error': 'source_media_missing'}, status_code=422)
        media = response.json()
        if media.get('id') != source['id'] or media.get('revision') != source['revision']:
            raise ValueError('source_denied')
        if remote.transcript_service is None:
            from bilinote_runtime.profile import runtime_paths
            remote.transcript_service = TranscriptCompletion.configured(
                runtime_paths().path('learning-agent', 'transcripts'))
            remote.transcript_service.closing = remote.closing
        operation_id = value.get('operation_id')
        if not isinstance(operation_id, str) or not operation_id:
            raise ValueError('source_denied')
        intent = await remote.item(identifier, 'transcript_calls', operation_id)
        ledger = await remote.item(identifier, 'resource_budget', 'current')
        reserved = (ledger or {}).get('operations', {}).get(operation_id)
        if value.get('existing_only') is True:
            if reserved and intent:
                saved = await asyncio.to_thread(remote.transcript_service.saved, media, policy, operation_id)
                if saved is not None:
                    return {'cached': saved, 'same_operation': True}
            return {'cached': await asyncio.to_thread(remote.transcript_service.cached, media, policy)}
        if remote.closing:
            raise ValueError('desktop_closing')
        if not intent or not reserved or reserved['status'] not in ('started', 'complete'):
            raise ValueError('source_denied')
        import hashlib
        fingerprint = hashlib.sha256(json.dumps({'source': source, 'policy': policy}, ensure_ascii=False,
            sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
        if intent.get('fingerprint') != fingerprint:
            raise ValueError('source_denied')
        if reserved.get('sent') is not True:
            raise ValueError('source_denied')
        gate = await remote.http.get('/learning/courses/' + identifier + '/monitoring')
        gate.raise_for_status()
        if gate.json().get('monitoring', {}).get('waiting'):
            raise ValueError('activity_running')
        async def before_cloud():
            if remote.closing or (await remote.item(identifier, 'control', 'pause') or {}).get('requested'):
                raise TranscriptFailure('paused')
            state = await remote.http.get('/learning/courses/' + identifier + '/monitoring')
            state.raise_for_status()
            if state.json().get('monitoring', {}).get('waiting') or state.json().get('budget', {}).get('money', {}).get('waiting'):
                raise TranscriptFailure('monitoring_waiting')
        loop = asyncio.get_running_loop()
        def check_cloud():
            try:
                asyncio.run_coroutine_threadsafe(before_cloud(), loop).result(timeout=15)
            except TranscriptFailure:
                raise
            except Exception:
                raise TranscriptFailure('monitoring_unavailable') from None
        result = await asyncio.to_thread(remote.transcript_service.run, media, policy, operation_id, before_send=check_cloud)
        return result
    except Exception as error:
        if isinstance(error, TranscriptFailure):
            return JSONResponse({'error': error.category}, status_code=422)
        return await failed(error)


async def failed(error):
    # 供应商、HTTP原错误及请求体均不回显。
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 409:
        return JSONResponse({'error': 'activity_running'}, status_code=409)
    category = str(error) if isinstance(error, ValueError) and str(error) in (
        'readonly_course', 'service_identity_mismatch', 'stale_revision', 'stale_activity', 'desktop_closing',
        'command_conflict', 'stale_summary', 'source_denied', 'invalid_input', 'revision_changed',
        'knowledge_reference_changed', 'knowledge_structure_invalid', 'knowledge_publish_failed',
        'knowledge_image_authorization_required', 'knowledge_image_save_pending',
        'summary_save_pending') else 'agent_request_failed'
    from bilinote_runtime.note_repository.contracts import diagnostic_details
    details = diagnostic_details(getattr(error, 'details', []))
    return JSONResponse({'error': category, **({'details': details} if details else {})},
                        status_code=409 if category == 'command_conflict' else 502)


@router.get('/health')
async def health(request: Request):
    try:
        return await bridge(request).identity()
    except Exception as error:
        return await failed(error)


@router.get('/catalogue')
@router.get('/settings')
async def read_settings(request: Request):
    try:
        remote = bridge(request)
        await remote.identity()
        path = '/learning/catalogue' if request.url.path.endswith('/catalogue') else '/learning/settings'
        response = await remote.http.get(path)
        response.raise_for_status()
        return response.json()
    except Exception as error:
        return await failed(error)


@router.post('/settings/{kind}')
async def save_settings(kind: str, request: Request, value: dict = Body(...)):
    try:
        if kind not in ('model', 'observation', 'tools'):
            raise ValueError()
        remote = bridge(request)
        await remote.identity()
        response = await remote.http.post('/learning/settings/' + kind, json=value)
        return JSONResponse(response.json(), status_code=response.status_code)
    except Exception as error:
        return await failed(error)


@router.get('/courses')
async def courses(request: Request, offset: int = 0, limit: int = 30):
    try:
        remote = bridge(request)
        await remote.identity()
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError()
        threads = await remote.client.threads.search(metadata={'learning_protocol': 4}, offset=offset, limit=limit)
        items = []
        for thread in threads:
            state = await remote.client.threads.get_state(thread['thread_id'])
            view = (state.get('values') or {}).get('public') or {}
            items.append({key: view.get(key) for key in ('id', 'name', 'status', 'phase', 'created_at', 'updated_at')}
                         | {'id': thread['thread_id'], 'transport_status': thread['status']})
        return {'items': items, 'next_offset': offset + len(items) if len(items) == limit else None}
    except Exception as error:
        return await failed(error)


@router.post('/courses')
async def create_course(request: Request, value: dict = Body(...)):
    try:
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(value['course_id'])
        if remote.closing:
            raise ValueError('desktop_closing')
        await remote.client.threads.create(thread_id=identifier, if_exists='do_nothing',
                                           metadata={'learning_protocol': 4, 'instance': remote.instance})
        run = await remote.start(identifier, command={**value, 'kind': 'create'})
        return {'course_id': identifier, 'run_id': run['run_id']}
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}')
async def get_course(identifier: str, request: Request):
    try:
        remote = bridge(request)
        await remote.identity()
        return await remote.snapshot(identifier)
    except Exception as error:
        return await failed(error)


@router.post('/courses/{identifier}/actions')
async def course_action(identifier: str, request: Request, value: dict = Body(...)):
    try:
        if not isinstance(value.get('kind'), str) or value['kind'] not in COMMANDS - {'create'}:
            return JSONResponse({'error': 'invalid_input'}, status_code=422)
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        current = await remote.snapshot(identifier)
        switching = (value.get('kind') == 'apply_model_plan' and current.get('model_switch_available')
            and current.get('readonly_reason') == 'model_changed' and value.get('confirm_model_plan') is True
            and isinstance(value.get('expected_plan_revision'), str) and bool(value['expected_plan_revision']))
        recovering = (current.get('saved_result_available') is True and value.get('kind') == 'continue'
                      and current.get('readonly_reason') == 'model_changed')
        if current.get('readonly') and value.get('kind') != 'pause' and not switching and not recovering:
            raise ValueError('readonly_course')
        if current.get('transport_status') == 'busy':
            if value.get('kind') != 'pause':
                return JSONResponse({'error': 'activity_running'}, status_code=409)
            await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'control'),
                                               'pause', {'requested': True})
            return {'course_id': identifier, 'status': 'pausing'}
        publishing_notes = value.get('kind') == 'review_notes' or (
            value.get('kind') == 'answer' and isinstance(value.get('answer'), dict)
            and value['answer'].get('action') == 'confirm_notes')
        notes_action = publishing_notes or value.get('kind') in ('decide_note_dispute', 'organize_notes', 'defer_note_task') or (
            value.get('kind') == 'answer' and isinstance(value.get('answer'), dict)
            and value['answer'].get('action') in ('defer_notes', 'decide_dispute'))
        recovery = await remote.item(identifier, 'knowledge-review-intents', value.get('request_id')) if notes_action else None
        if recovery and recovery['command'] != value:
            raise ValueError('operation_conflict')
        if notes_action:
            saved_course = await remote.item(identifier, 'course', 'current')
            decision = await remote.item(identifier, 'note-task-decisions', value['request_id'])
            if (saved_course and saved_course.get('last_commit') == value.get('request_id')
                    or decision and decision['status'] == 'complete' and decision['command'] == value):
                intent = await remote.item(identifier, 'knowledge-review-intents', value['request_id'])
                if intent:
                    await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'knowledge-review-intents'),
                        value['request_id'], {**intent, 'status': 'complete'})
                return {'course_id': identifier, 'saved': True, 'revision': saved_course['revision']}
        if recovery and recovery.get('dispatched'):
            retry_prepared = (decision and decision['status'] == 'prepared' and decision['command'] == value
                              and current.get('transport_status') == 'error')
            if retry_prepared:
                if not recovery.get('run_id'):
                    raise ValueError('summary_save_pending')
                run_id = str(uuid.UUID(recovery['run_id']))
                failed_run = await remote.client.request('GET', f'/threads/{identifier}/runs/{run_id}')
                retry_prepared = failed_run.get('status') in ('error', 'timeout')
            if recovery.get('run_id') and not retry_prepared:
                return {'course_id': identifier, 'run_id': recovery['run_id']}
            if not retry_prepared:
                raise ValueError('summary_save_pending')
        if value.get('expected_revision') != current.get('revision') and recovery is None:
            raise ValueError('stale_revision')
        if notes_action:
            if recovery is None:
                await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'knowledge-review-intents'),
                    value['request_id'], {'command': deepcopy(value), 'status': 'pending'})
            if publishing_notes:
                value = await publish_knowledge_notes(remote, identifier, request, value)
            if recovery:
                value['expected_revision'] = current['revision']
        if (current.get('transport_status') == 'error'
                and value.get('kind') not in ('continue', 'confirm_retry', 'pause', 'recover_resource', 'confirm_resource',
                                             'apply_learning_tools', 'start_review', 'review_notes', 'decide_note_dispute', 'organize_notes', 'defer_note_task')
                and not (value.get('kind') == 'prepare' and current.get('phase') == 'await_prepare')):
            raise ValueError('stale_activity')
        if notes_action:
            intent = await remote.item(identifier, 'knowledge-review-intents', value['request_id'])
            await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'knowledge-review-intents'),
                value['request_id'], {**intent, 'dispatched': True})
        if current.get('status') == 'complete':
            if value.get('kind') not in ('start_review', 'apply_learning_tools', 'review_notes', 'decide_note_dispute', 'organize_notes'):
                raise ValueError('stale_activity')
            run = await remote.start(identifier, command=value)
        else:
            resume = None if current.get('transport_status') == 'error' else value
            run = await remote.start(identifier, command=value if current.get('transport_status') == 'error' else None,
                                     resume=resume)
        if notes_action:
            intent = await remote.item(identifier, 'knowledge-review-intents', value['request_id'])
            await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'knowledge-review-intents'),
                value['request_id'], {**intent, 'run_id': run['run_id']})
        return {'course_id': identifier, 'run_id': run['run_id']}
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/history')
async def history(identifier: str, request: Request, kind: str = 'events', offset: int = 0, limit: int = 30):
    try:
        remote = bridge(request)
        identifier = remote.identifier(identifier)
        await remote.identity()
        if kind not in ('events', 'activities', 'attempts', 'reviews') or offset < 0 or not 1 <= limit <= 100:
            raise ValueError()
        course = await remote.item(identifier, 'course', 'current')
        field = {'events': 'event_refs', 'activities': 'activity_refs', 'attempts': 'attempt_refs', 'reviews': 'review_refs'}[kind]
        references = list(reversed(course.get(field, [])))
        page = references[offset:offset + limit]
        if kind == 'activities':
            rows = [await remote.activity(identifier, key) for key in page]
        elif kind == 'reviews':
            rows = []
            for key in page:
                review = await remote.item(identifier, 'reviews', key)
                rows.append({'id': key, **{name: value for name, value in review.items() if name != 'paused_round'},
                             'resume_available': bool(review.get('paused_round'))})
        else:
            rows = [await remote.item(identifier, kind, key) for key in page]
        return {'items': rows, 'next_offset': offset + limit if offset + limit < len(references) else None}
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/source')
async def source(identifier: str, source_id: str, request: Request, offset: int = 0, length: int = 12000):
    try:
        remote = bridge(request)
        await remote.identity()
        identifier = remote.identifier(identifier)
        course = await remote.item(identifier, 'course', 'current')
        item = next((item for item in (course or {}).get('sources', []) if item['id'] == source_id), None)
        if item is None or offset < 0 or length < 1:
            raise ValueError()
        response = await remote.http.post('/learning/source', json={'source': item, 'offset': offset, 'length': length})
        response.raise_for_status()
        return response.json()
    except Exception as error:
        return await failed(error)


@router.put('/courses/{identifier}/draft')
async def save_draft(identifier: str, request: Request, value: dict = Body(...)):
    try:
        remote = bridge(request)
        identifier = remote.identifier(identifier)
        await remote.identity()
        snapshot = await remote.snapshot(identifier)
        if snapshot.get('readonly') and snapshot.get('readonly_reason') != 'model_changed':
            raise ValueError('readonly_course')
        item = await remote.client.store.get_item(('bilinote-learning-v4', identifier, 'course'), key='current')
        course = item['value']
        if value.get('expected_revision') != course['revision'] or value.get('activity_id') != course['activity_ref']:
            raise ValueError('stale_activity')
        await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'drafts'),
            course['activity_ref'], {'answer': value.get('answer') or {}, 'revision': course['revision']})
        return {'saved': True}
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/draft')
async def read_draft(identifier: str, activity_id: str, request: Request):
    try:
        remote = bridge(request)
        identifier = remote.identifier(identifier)
        await remote.identity()
        item = await remote.client.store.get_item(('bilinote-learning-v4', identifier, 'drafts'), key=activity_id)
        return {'answer': item['value']['answer'] if item else {}}
    except httpx.HTTPStatusError as error:
        if error.response.status_code == 404:
            return {'answer': {}}
        return await failed(error)
    except Exception as error:
        return await failed(error)


@router.get('/courses/{identifier}/events')
async def events(identifier: str, run_id: str, request: Request):
    remote = bridge(request)
    try:
        await remote.identity()
        identifier, run_id = remote.identifier(identifier), remote.identifier(run_id)
    except Exception as error:
        return await failed(error)

    async def stream():
        complete = False
        try:
            async for part in remote.client.runs.join_stream(identifier, run_id,
                    stream_mode=['updates', 'custom'], last_event_id=request.headers.get('Last-Event-ID')):
                data = part.data
                if part.event.startswith('updates') and isinstance(data, dict):
                    for update in data.values():
                        if isinstance(update, dict) and isinstance(update.get('public'), dict):
                            public = {key: value for key, value in update['public'].items() if key in PUBLIC_FIELDS}
                            yield 'event: view\ndata: ' + json.dumps(public, ensure_ascii=False) + '\n\n'
                elif part.event.startswith('custom') and isinstance(data, dict):
                    safe = {key: value for key, value in data.items() if key in ('kind', 'completed', 'total', 'phase')}
                    yield 'event: progress\ndata: ' + json.dumps(safe, ensure_ascii=False) + '\n\n'
            complete = True
            yield 'event: view\ndata: ' + json.dumps(await remote.snapshot(identifier), ensure_ascii=False) + '\n\n'
        except asyncio.CancelledError:
            raise
        except Exception:
            yield 'event: error\ndata: {"error":"event_stream_failed"}\n\n'
        finally:
            if not complete:
                # 离开即请求暂停，当前模型收尾保存；不取消或重放收费调用。
                try:
                    thread = await remote.client.threads.get(identifier)
                    if thread['status'] == 'busy':
                        await remote.client.store.put_item(('bilinote-learning-v4', identifier, 'control'),
                                                           'pause', {'requested': True})
                except Exception:
                    pass
    return StreamingResponse(stream(), media_type='text/event-stream', headers={'Cache-Control': 'no-store'})
