"""Agent Server附加的本机配置／目录接口，不在HTTP层编排课程。"""

from contextlib import asynccontextmanager
from asyncio import Lock, to_thread
from contextlib import asynccontextmanager as store_context
import uuid

import httpx

from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .contracts import AgentError, PROTOCOL, STATE_VERSION
from bilinote_runtime.desktop_diagnostics import emit, failure
from bilinote_runtime.profile import agent_url
from .memory import RemoteStore
from .archive import Archive
from .evidence import Evidence
from .resource_budget import ResourceBudget
from .knowledge_summary import KnowledgeSummary


def create_app(services, instance):
    feedback_locks = {}
    monitor_http = httpx.AsyncClient(base_url=agent_url(), trust_env=False,
                                    timeout=15, follow_redirects=False)
    async def health(request: Request):
        # 活性不依赖模型能力、凭据解密或远端元数据；真实保存仍由原生命周期核对。
        mode = 'real' if getattr(services.settings, 'registry', None) is not None else 'mock'
        return JSONResponse({'service': 'bilinote-learning-agent', 'protocol': PROTOCOL,
                             'instance': instance, 'active_courses': len(services.busy_courses),
                             'pending_saves': getattr(services, 'pending_saves', lambda: 0)(),
                             'mode': mode,
                             'observability_missing': services.observer.failed,
                             'trace_failure': getattr(services.observer, 'last_failure', None)})

    async def catalogue(request: Request):
        return JSONResponse({'items': await to_thread(services.catalogue.catalogue)})

    async def settings(request: Request):
        value = await to_thread(services.settings.status)
        mcp = getattr(services, 'mcp', None)
        value['note_tools'] = await to_thread(mcp.status) if mcp else {'ready': False, 'error': 'mcp_not_ready'}
        return JSONResponse(value)

    async def configure(request: Request):
        if services.busy_courses or getattr(services, 'pending_saves', lambda: 0)():
            return JSONResponse({'error': 'activity_running'}, status_code=409)
        try:
            value = await request.json()
            if request.path_params['kind'] == 'observation':
                if value.get('enabled') and value.get('confirm_cloud_context') is not True:
                    raise AgentError('cloud_confirmation_required')
                await to_thread(services.settings.configure_observation, value)
            elif request.path_params['kind'] == 'tools':
                await to_thread(services.settings.configure_tools, value)
            else:
                raise AgentError()
            return JSONResponse(await to_thread(services.settings.status))
        except Exception as error:
            category = error.category if isinstance(error, AgentError) else 'configuration_failed'
            return JSONResponse({'error': category}, status_code=422)

    async def source(request: Request):
        try:
            value = await request.json()
            offset, length = value.get('offset', 0), value.get('length', 12000)
            if type(offset) is not int or type(length) is not int or offset < 0 or length < 1:
                raise AgentError()
            body = await to_thread(services.catalogue.read, value['source'])
            if offset > len(body):
                raise AgentError()
            end = min(len(body), offset + length)
            return JSONResponse({'text': body[offset:end], 'start': offset, 'end': end,
                                 'next_offset': end if end < len(body) else None})
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'source_denied'}, status_code=422)

    async def binding(request: Request):
        try:
            value = await request.json()
            course = {'model_revision': value['model_revision']}
            if value.get('model_plan'):
                course['model_plan'] = value['model_plan']
            revision = await to_thread(services.settings.fingerprint, course)
            result = {'valid': revision == course['model_revision']}
            if services.settings.registry is not None:
                from bilinote_runtime.learning_model_plan import public_plan
                result['model_plan'] = public_plan(await to_thread(services.settings.effective_plan, course))
            return JSONResponse(result)
        except Exception:
            return JSONResponse({'valid': False})

    @store_context
    async def local_store(prefix=None):
        injected = getattr(services, 'store', None)
        if injected is not None:
            yield injected
        else:
            async with httpx.AsyncClient(base_url=agent_url(), trust_env=False,
                                         timeout=15, follow_redirects=False) as client:
                yield RemoteStore(client, prefix) if prefix else RemoteStore(client)

    async def memories(request: Request):
        try:
            async with local_store() as store:
                if request.method == 'GET':
                    result = await services.memory.list(store, int(request.query_params.get('offset', 0)))
                else:
                    value = await request.json()
                    if value.get('resume') is True and set(value) == {'operation_id', 'resume'}:
                        return JSONResponse(await services.memory.resume(store, value['operation_id']))
                    if set(value) - {'operation_id', 'memory_id', 'expected_revision', 'body', 'delete', 'scope'}:
                        raise AgentError('invalid_input')
                    if value.get('memory_id') and not value.get('delete'):
                        record = await services.memory.get(store, value['memory_id'])
                        if record and record.get('summary_ref') and value.get('body', record['body']) != record['body']:
                            raise AgentError('summary_editor_required')
                    result = await services.memory.change(store, **value)
            return JSONResponse(result)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'memory_operation_failed'}, status_code=422)

    async def media_source(request: Request):
        try:
            value = await request.json()
            source = await to_thread(services.catalogue.media_source, value['source'])
            return JSONResponse(source)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'source_media_missing'}, status_code=422)

    async def evidence(request: Request):
        try:
            identifier = str(uuid.UUID(request.path_params['identifier']))
            async with local_store(('bilinote-learning-v4', identifier)) as store:
                archive = Archive(store, identifier)
                course = await archive.course()
                if course is None:
                    raise AgentError('source_denied')
                result = await Evidence(archive, services).read(course, request.path_params['evidence_id'],
                    int(request.query_params.get('offset', 0)))
            return JSONResponse(result)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'source_denied'}, status_code=422)

    async def resources(request: Request):
        try:
            identifier = str(uuid.UUID(request.path_params['identifier']))
            async with local_store(('bilinote-learning-v4', identifier)) as store:
                archive = Archive(store, identifier)
                course = await archive.course()
                if not course:
                    raise AgentError('source_denied')
                from .analysis_requests import saved_result
                result = await Evidence(archive, services).projection(course)
                result['saved_result_available'] = await saved_result(archive, course, getattr(services, 'model', None)) is not None
                return JSONResponse(result)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'source_denied'}, status_code=422)

    async def knowledge_notes(request: Request):
        try:
            identifier = str(uuid.UUID(request.path_params['identifier']))
            async with local_store(('bilinote-learning-v4', identifier)) as store:
                archive = Archive(store, identifier)
                course = await archive.course()
                if not course or course.get('state_version') != STATE_VERSION:
                    raise AgentError('source_denied')
                summary = KnowledgeSummary(archive, services.memory)
                module_id = request.path_params.get('module_id')
                if request.method == 'PUT':
                    value = await request.json()
                    if module_id is None:
                        async with feedback_locks.setdefault(identifier, Lock()):
                            course = await archive.course()
                            if not course or course.get('state_version') != STATE_VERSION:
                                raise AgentError('source_denied')
                            return JSONResponse(await summary.save_feedback(course, value))
                    if (not {'operation_id', 'expected_revision', 'markdown'} <= set(value)
                            or set(value) - {'operation_id', 'expected_revision', 'markdown', 'note_head'} or module_id is None):
                        raise AgentError('invalid_input')
                    return JSONResponse(await summary.save_reading_draft(course, module_id, value))
                result = await summary.preview(course)
                result['source_bindings'] = await to_thread(services.catalogue.repository_sources, course['sources'])
                result['evidence'] = []
                for key in course.get('evidence_refs', []):
                    row = await archive.get('evidence', key)
                    if row:
                        result['evidence'].append({'id': key, **{field: row[field] for field in
                            ('kind', 'title', 'url', 'version', 'representation', 'content', 'memory_id', 'memory_revision') if field in row}})
                if module_id is not None:
                    result['document'] = await summary.reading(course, module_id)
                return JSONResponse(result)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'knowledge_notes_unavailable'}, status_code=409)

    async def monitoring(request: Request):
        try:
            identifier = str(uuid.UUID(request.path_params['identifier']))
            store = getattr(services, 'store', None) or RemoteStore(monitor_http, ('bilinote-learning-v4', identifier))
            archive = Archive(store, identifier)
            course = await archive.course()
            if not course:
                raise AgentError('source_denied')
            if course.get('state_version') != STATE_VERSION:
                raise AgentError('learning_state_invalid')
            monitor = await services.monitor(archive, course)
            budget = ResourceBudget(archive, course)
            if request.method == 'POST':
                value = await request.json()
                if (set(value) - {'event_id', 'expected_revision', 'action', 'request_id', 'run_id'}
                        or not {'event_id', 'expected_revision', 'action', 'request_id'} <= value.keys()):
                    raise AgentError('invalid_input')
                if value['action'] == 'continue_budget':
                    await budget.allow_until_boundary(value['event_id'], value['expected_revision'], value['request_id'])
                else:
                    await monitor.decision(value['event_id'], value['expected_revision'],
                        'pause_after_save' if value['action'] == 'pause_after_current' else value['action'],
                        value['request_id'], value.get('run_id'))
            details = request.url.path.endswith('/details')
            state = monitor.status(include_details=details)
            result = {'course_id': identifier, 'course_revision': course['revision'],
                      'monitoring': {key: item for key, item in state.items() if key not in ('request', 'partial', 'correction_error')},
                      'budget': await budget.status()}
            if details:
                result['details'] = {key: state.get(key) for key in ('request', 'partial', 'correction_error')}
            return JSONResponse(result)
        except Exception as error:
            return JSONResponse({'error': error.category if isinstance(error, AgentError) else 'monitoring_unavailable'}, status_code=409)

    @asynccontextmanager
    async def lifespan(app):
        emit('starting')
        emit('ready')
        try:
            yield
        finally:
            emit('stopping')
            await services.close()
            await monitor_http.aclose()

    application = Starlette(routes=[Route('/learning/health', health), Route('/learning/catalogue', catalogue),
        Route('/learning/settings', settings),
        Route('/learning/settings/{kind}', configure, methods=['POST']),
        Route('/learning/source', source, methods=['POST']),
        Route('/learning/media-source', media_source, methods=['POST']),
        Route('/learning/memories', memories, methods=['GET', 'POST']),
        Route('/learning/courses/{identifier}/evidence/{evidence_id}', evidence),
        Route('/learning/courses/{identifier}/resources', resources),
        Route('/learning/courses/{identifier}/knowledge-notes', knowledge_notes, methods=['GET', 'PUT']),
        Route('/learning/courses/{identifier}/knowledge-notes/{module_id}', knowledge_notes, methods=['GET', 'PUT']),
        Route('/learning/courses/{identifier}/monitoring', monitoring),
        Route('/learning/courses/{identifier}/monitoring/details', monitoring),
        Route('/learning/courses/{identifier}/monitoring/decision', monitoring, methods=['POST']),
        Route('/learning/binding', binding, methods=['POST'])], lifespan=lifespan)
    async def diagnostics(request, call_next):
        try:
            response = await call_next(request)
        except Exception as error:
            emit('request_failed', failure(error))
            raise
        if response.status_code >= 400:
            emit('request_failed', 'request_rejected')
        return response
    application.add_middleware(BaseHTTPMiddleware, dispatch=diagnostics)
    return application
