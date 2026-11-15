"""可选云追踪副本；异步、有界待发送，不改变教学请求或业务提交。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from queue import Queue, Empty, Full
import re
from threading import Event, Thread, RLock
import uuid

from .cost_evidence import usage as normalized_usage


def redact(value, secrets=()):
    if isinstance(value, dict):
        return {key: '[已遮蔽]' if re.search(r'api.?key|authorization|cookie|password|secret', key, re.I)
                else redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, '[已遮蔽]')
        value = re.sub(r'(?i)Bearer\s+[\w./+\-=]+', 'Bearer [已遮蔽]', value)
        return re.sub(r'(?i)((?:api[_-]?key|password|secret|token)\s*[:=]\s*)[^\s,;]+', r'\1[已遮蔽]', value)
    return value


def trace_failure(error, method):
    result = {'category': 'sdk_failure', 'stage': {'create_run': 'create', 'update_run': 'update'}.get(method, 'unknown'),
              'http_status': None}
    names, seen = set(), set()
    try:
        # SDK通常包装底层异常；有界查看类型与状态，绝不格式化异常。
        for _ in range(4):
            if error is None or id(error) in seen:
                break
            seen.add(id(error))
            names.update(cls.__name__ for cls in type(error).__mro__ if cls.__module__ in ('builtins', 'queue')
                         or cls.__module__.startswith(('requests.', 'httpx.', 'httpcore.', 'urllib3.', 'langsmith.')))
            code = getattr(getattr(error, 'response', None), 'status_code', None)
            if type(code) is int and 100 <= code <= 599 and result['http_status'] is None:
                result['http_status'] = code
            cause = error.__cause__
            error = cause if cause is not None else error.__context__
        code = result['http_status']
        if code in (401, 403, 429):
            result['category'] = {401: 'authentication', 403: 'permission', 429: 'rate_limit'}[code]
        elif code is not None and code >= 400:
            result['category'] = 'request_rejected'
        elif names & {'TimeoutError', 'Timeout', 'ReadTimeout', 'ConnectTimeout', 'WriteTimeout', 'PoolTimeout',
                      'ReadTimeoutError', 'ConnectTimeoutError', 'LangSmithRequestTimeout'}:
            result['category'] = 'timeout'
        elif 'LangSmithAuthError' in names:
            result['category'] = 'authentication'
        elif 'LangSmithRateLimitError' in names:
            result['category'] = 'rate_limit'
        elif names & {'ConnectionError', 'ConnectError', 'NetworkError', 'ProxyError', 'SSLError',
                      'NewConnectionError', 'NameResolutionError', 'ProtocolError', 'RemoteProtocolError',
                      'LangSmithConnectionError'}:
            result['category'] = 'connection'
        elif 'Full' in names:
            result['category'] = 'queue_full'
    except Exception:
        pass
    return result


class Observer:
    def __init__(self, settings, client_factory=None):
        self.settings, self.factory = settings, client_factory
        self.queue = Queue(maxsize=32)
        self.sessions = {}
        self.failed = False
        self.last_failure = None
        self.worker = None
        self.stopping = Event()
        self.lock = RLock()

    def _fail(self, error, method):
        self.last_failure = trace_failure(error, method)
        self.failed = True

    def begin(self, course=None) -> dict:
        status = self.settings.status()
        observation = {'enabled': bool(status['tracing_enabled']), 'project': status['trace_project'],
                       'root_id': str(uuid.uuid4())}
        if observation['enabled']:
            with self.lock:
                keys = (self.settings.model_keys(course) if getattr(self.settings, 'registry', None) is not None
                        else (self.settings.model_key(),) if self.settings.model_config()['mode'] == 'real' else ())
                # 凭据按本次已选端点取值，后续改设置不改变在途动作的目的地。
                trace_key = (self.settings.observation_key(status['trace_endpoint']) if 'trace_endpoint' in status
                             else self.settings.observation_key())
                session = {'key': trace_key, 'client': None, 'failed': False,
                           'endpoint': status.get('trace_endpoint', 'https://api.smith.langchain.com'),
                           'agent_id': status.get('trace_agent_id'),
                           'environment': status.get('trace_environment', 'local'),
                           'secrets': (*keys, trace_key)}
                self.sessions[observation['root_id']] = session
                self._submit(session, 'create_run', {'name': '学习Agent动作', 'id': uuid.UUID(observation['root_id']),
                    'run_type': 'chain', 'inputs': {}, 'project_name': observation['project'],
                    'start_time': datetime.now(timezone.utc)})
        return observation

    def _submit(self, session, method, payload):
        try:
            self.queue.put_nowait((session, method, redact(payload, session['secrets'])))
            if self.worker is None:
                self.worker = Thread(target=self._work, name='学习观测上传', daemon=True)
                self.worker.start()
        except Full as error:
            self._fail(error, method)

    def _work(self):
        while not self.stopping.is_set() or not self.queue.empty():
            try:
                session, method, payload = self.queue.get(timeout=.1)
            except Empty:
                continue
            try:
                if session['failed']:
                    continue
                if session['client'] is None:
                    if self.factory:
                        session['client'] = self.factory()
                    else:
                        from langsmith import Client
                        from urllib3.util import Retry
                        session['client'] = Client(api_key=session['key'],
                            api_url=session['endpoint'], auto_batch_tracing=False,
                            timeout_ms=10000, retry_config=Retry(total=0))
                if method == 'create_run' and session.get('agent_id'):
                    from langsmith import agent_address
                    # 新工作区直接按代理与环境投递，不再同时传旧项目名。
                    payload = {name: value for name, value in payload.items() if name != 'project_name'}
                    payload['address'] = agent_address(session['agent_id'], session['environment'])
                getattr(session['client'], method)(**payload)
            except Exception as error:
                session['failed'] = True
                self._fail(error, method)
            finally:
                self.queue.task_done()

    def span(self, observation, name, inputs, outputs, parent=None, run_type='chain', started=None):
        if not observation.get('enabled'):
            return
        try:
            session = self.sessions.get(observation['root_id'])
            if session is None:
                return
            payload = {'name': name, 'inputs': inputs, 'outputs': outputs,
                       'run_type': run_type, 'id': uuid.uuid4(),
                       'project_name': observation['project'],
                       'start_time': started or datetime.now(timezone.utc), 'end_time': datetime.now(timezone.utc),
                       'parent_run_id': uuid.UUID(parent or observation['root_id'])}
            if run_type == 'llm' and isinstance(outputs, dict):
                usage = outputs.get('usage') or {}
                measured = normalized_usage(usage)
                cached = measured['cache_read_tokens'] if measured['valid'] else None
                normalized = {name: usage[key] for name, key in (
                    ('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens'), ('total_tokens', 'total_tokens'))
                    if type(usage.get(key)) is int and usage[key] >= 0}
                if type(cached) is int and cached >= 0:
                    normalized['input_token_details'] = {'cache_read': cached}
                    if measured['cache_write_tokens'] is not None:
                        normalized['input_token_details']['cache_write'] = measured['cache_write_tokens']
                payload['outputs'] = {**outputs, 'usage_metadata': normalized}
                payload['extra'] = {'metadata': {'ls_model_name': outputs.get('model'),
                                                'usage_source': 'provider_reported'}}
            self._submit(session, 'create_run', payload)
        except Exception as error:
            self._fail(error, 'create_run')

    def finish(self, observation, outputs):
        if observation.get('enabled'):
            with self.lock:
                session = self.sessions.pop(observation['root_id'], None)
                if session is not None:
                    self._submit(session, 'update_run', {'run_id': uuid.UUID(observation['root_id']),
                        'outputs': outputs, 'end_time': datetime.now(timezone.utc)})

    async def close(self):
        self.stopping.set()
        if self.worker:
            await asyncio.to_thread(self.worker.join, 5)
            if self.worker.is_alive():
                self.failed = True
        self.sessions.clear()
