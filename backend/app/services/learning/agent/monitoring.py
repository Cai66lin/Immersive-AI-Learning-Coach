"""同一课程共享的监测与发送门；片段仅保留脱敏副本。"""

import asyncio
from copy import deepcopy
import inspect
import json
from threading import RLock
from time import monotonic
import uuid

from .archive import utc
from .contracts import AgentError, canonical, identity
from .observation import redact
from .resource_budget import DEFAULT_RULES, validate_rules


def _message_value(result):
    value = deepcopy(result)
    if isinstance(value, dict):
        for key in ('receipt', 'attempt_id', 'usage', 'tool_call_id'):
            value.pop(key, None)
        if value.get('type') == 'function' and isinstance(value.get('function'), dict):
            value.pop('id', None)
    if isinstance(value, dict) and isinstance(value.get('tool_calls'), list):
        for call in value['tool_calls']:
            if not isinstance(call, dict):
                continue
            call.pop('id', None)
            function = call.get('function')
            if isinstance(function, dict) and isinstance(function.get('arguments'), str):
                try:
                    function['arguments'] = json.loads(function['arguments'])
                except ValueError:
                    pass
    return value


def _request_value(request):
    value = _message_value(request)
    if isinstance(value, dict) and isinstance(value.get('messages'), list):
        value['messages'] = [_message_value(message) for message in value['messages']]
        value.pop('fingerprint', None)
    return value


def normalize_result(result):
    """仅去调用信封和已登记evidence行的审计身份，业务来源身份保持。"""
    value = _message_value(result.get('message', result) if isinstance(result, dict) else result)
    def clean(row):
        if isinstance(row, list):
            return [clean(item) for item in row]
        if not isinstance(row, dict):
            return row
        audit = (row.get('kind') in ('web', 'transcript', 'memory')
                 and isinstance(row.get('id'), str) and row['id'].startswith('evidence-'))
        return {key: clean(item) for key, item in row.items()
                if not (audit and key in ('id', 'operation_id'))}
    return clean(value)


def _result_identity(result):
    return identity(normalize_result(result))


class Monitor:
    def __init__(self, archive, course, clock=monotonic, wall_clock=utc):
        self.archive, self.clock, self.wall_clock = archive, clock, wall_clock
        self.course_id = course['id']
        self.rules = validate_rules((course.get('learning_tools') or {}).get('monitoring'))
        self._lock = RLock()
        self._owner = self._io = self._execution_loop = self._cancel = None
        self._timer = None
        self._watching = self._flushing = self._loaded = self._closed = False
        self._changes, self._saved, self._last_flush = 0, 0, float('-inf')
        self._start = self._last = None
        self._correction_clock = None
        self._secrets, self._tails, self._request = (), {}, None
        self._state = {'version': 2, 'course_id': self.course_id, 'revision': 0,
            'run_id': None, 'attempt_id': None, 'operation': None, 'status': 'idle',
            'started_at': None, 'last_progress_at': None, 'elapsed_seconds': 0,
            'progress': dict.fromkeys(('content_chars', 'reasoning_chars', 'argument_chars'), 0),
            'counts': {'requests': 0, 'finished': 0, 'repeats': 0}, 'waiting': False,
            'interrupt_state': 'idle', 'stop_reason': None, 'event': None,
            'unsaved': False, 'save_error': None,
            'observe_until': None, 'observe_counts': {}, 'repeat_results': {}, 'request_hash': None,
            'request': '', 'partial': dict.fromkeys(('content', 'reasoning', 'arguments'), ''),
            'decisions': {}, 'attempts': [], 'long_output_noticed': False, 'correction': None}

    async def _route(self, function):
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._owner is None:
                self._owner, self._io = loop, asyncio.Lock()
            owner = self._owner
        async def run():
            async with self._io:
                if not self._loaded:
                    saved = await self.archive.get('monitoring', 'current')
                    with self._lock:
                        if saved is not None:
                            if saved.get('version') != 2 or saved.get('course_id') != self.course_id:
                                raise AgentError('monitoring_state_invalid')
                            canonical(saved)
                            self._state = deepcopy(saved)
                            self._state.setdefault('correction', None)
                            if self._state['correction']:
                                self._state['correction']['active'] = False
                        self._loaded = True
                        if self._state['status'] in ('prepared', 'running', 'finishing'):
                            self._state.update(status='incomplete', interrupt_state='unavailable')
                            self._alert('interrupted')
                return await function()
        if owner is loop:
            return await run()
        if owner.is_closed() or not owner.is_running():
            raise AgentError('monitoring_unavailable')
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(run(), owner))

    def _changed(self, semantic=True):
        self._changes += 1
        if semantic:
            self._state['revision'] += 1

    async def _persist(self):
        with self._lock:
            state, stamp = deepcopy(self._state), self._changes
            state.update(unsaved=False, save_error=None)
            if self._state['unsaved']:
                event = state['event']
                state['waiting'] = bool(state['stop_reason'] or event and event['state'] == 'open' and event['severity'] == 'warning')
        try:
            canonical(state)
            if state['attempt_id']:
                await self.archive.put('monitoring-snapshots', state['attempt_id'], {
                    'attempt_id': state['attempt_id'], 'request': state['request'],
                    'partial': state['partial'], 'progress': state['progress']})
            await self.archive.put('monitoring', 'current', state)
        except Exception:
            with self._lock:
                self._state.update(unsaved=True, waiting=True, save_error='monitoring_save_failed')
                if self._state['status'] not in ('running', 'finishing'):
                    self._pause_correction()
                self._changed()
            raise AgentError('monitoring_save_failed') from None
        with self._lock:
            self._saved, self._last_flush = stamp, self.clock()
            if self._changes == stamp:
                self._state.update(unsaved=False, save_error=None, waiting=state['waiting'])

    def _schedule(self, force=False):
        with self._lock:
            loop = self._owner
            if (loop is None or loop.is_closed() or self._flushing or self._closed
                    or self._changes == self._saved or not force and self.clock() - self._last_flush < 1):
                return
            self._flushing = True
        async def flush():
            try:
                await self._route(self._persist)
            except Exception:
                self._watch()
            finally:
                with self._lock:
                    self._flushing = False
        loop.call_soon_threadsafe(lambda: loop.create_task(flush()))

    def _watch(self):
        with self._lock:
            if self._watching or self._closed:
                return
            self._watching = True
        def tick():
            self.check()
            self._schedule()
            with self._lock:
                event = self._state['event']
                watching = not self._closed and (self._state['status'] == 'running' or self._state['unsaved']
                    or bool(self._state['correction'] and self._state['correction']['active'])
                    or event is not None and event['state'] == 'observing')
                self._watching = watching
                self._timer = self._owner.call_later(1, tick) if watching else None
        self._owner.call_soon_threadsafe(tick)

    async def load(self):
        async def loaded():
            return self.status()
        return await self._route(loaded)

    def _correction_tick(self):
        correction = self._state['correction']
        if correction and correction['active'] and self._correction_clock is not None:
            now = self.clock()
            elapsed = max(0, now - self._correction_clock)
            self._correction_clock = now
            if elapsed:
                correction['elapsed_seconds'] += elapsed
                if correction['observe_remaining'] is not None:
                    correction['observe_remaining'] = max(0, correction['observe_remaining'] - elapsed)
                self._changed(False)

    def _pause_correction(self):
        self._correction_tick()
        if self._state['correction'] and self._state['correction']['active']:
            self._state['correction']['active'] = False
            self._changed()
        self._correction_clock = None

    def _resume_correction(self):
        if self._state['correction'] and not self._state['correction']['active']:
            self._state['correction']['active'] = True
            self._correction_clock = self.clock()
            self._changed()

    async def correction_error(self, target, operation, source, detail):
        async def record():
            with self._lock:
                self._correction_tick()
                correction = self._state['correction']
                if correction is None or correction['target'] != target:
                    correction = {'target': target, 'operation': operation, 'active': False,
                        'elapsed_seconds': 0, 'error_count': 0, 'signature': None, 'sources': [],
                        'observed_signature': None, 'observed_count': 0, 'observe_remaining': None,
                        'long_noticed': False, 'last_error': ''}
                    self._state['correction'] = correction
                if source not in correction['sources']:
                    signature = identity(detail['signature'])
                    same_error = correction['signature'] == signature
                    correction['error_count'] = correction['error_count'] + 1 if same_error else 1
                    if not same_error:
                        correction.update(observed_signature=None, observed_count=0)
                    correction['signature'] = signature
                    correction['sources'].append(source)
                    preview = deepcopy(detail)
                    from .mcp_tools import FILE_TOOLS
                    if preview.get('failed_call', {}).get('name') in FILE_TOOLS:
                        preview.pop('tool_error', None)
                        preview['failed_call'] = {'name': preview['failed_call']['name']}
                    function = preview.get('failed_call', {})
                    if isinstance(function.get('arguments'), str):
                        try:
                            function['arguments'] = json.loads(function['arguments'])
                        except ValueError:
                            pass
                    correction['last_error'] = canonical(redact(preview, self._secrets))
                    baseline = correction['observed_count'] if correction['observed_signature'] == signature else 0
                    if correction['error_count'] - baseline >= self.rules['repeat_limit']:
                        self._alert('correction_repeated')
                    self._changed()
                if not self._state['waiting']:
                    self._resume_correction()
                self.check()
            await self._persist()
            self._watch()
            return self.status()
        return await self._route(record)

    async def pause_correction(self):
        async def pause():
            with self._lock:
                self._pause_correction()
            await self._persist()
        return await self._route(pause)

    async def complete_correction(self, target):
        async def complete():
            with self._lock:
                correction = self._state['correction']
                if correction and correction['target'] == target:
                    self._pause_correction()
                    self._state['correction'] = None
                    self._resolve('correction_repeated')
                    self._resolve('correction_long')
                    self._changed()
            await self._persist()
        return await self._route(complete)

    def update_rules(self, rules):
        """在安全停点应用已冻结规则，保留现有事件和证据身份。"""
        rules = validate_rules(rules)
        with self._lock:
            if self._closed:
                raise AgentError('monitoring_unavailable')
            if self._state['status'] in ('prepared', 'running', 'finishing'):
                raise AgentError('activity_running')
            self.rules = rules
            return deepcopy(rules)

    async def before_send(self, attempt_id, operation, request, run_id=None):
        request_hash = identity([operation, _request_value(request)])
        if not isinstance(attempt_id, str) or not attempt_id or not isinstance(operation, str) or not operation:
            raise AgentError('invalid_input')
        async def prepare():
            with self._lock:
                self.check()
                if self._closed or self._state['waiting'] or self._state['unsaved']:
                    raise AgentError('monitoring_waiting')
                if self._state['status'] in ('prepared', 'running', 'finishing'):
                    raise AgentError('activity_running')
                if attempt_id in self._state['attempts']:
                    raise AgentError('monitoring_attempt_reused')
                self._state['attempts'].append(attempt_id)
                self._state.update(attempt_id=attempt_id, run_id=run_id, operation=operation,
                    request_hash=request_hash, status='prepared', interrupt_state='idle',
                    started_at=None, last_progress_at=None, elapsed_seconds=0,
                    progress=dict.fromkeys(self._state['progress'], 0),
                    request='', partial=dict.fromkeys(self._state['partial'], ''), long_output_noticed=False)
                self._resume_correction()
                self._request = canonical(request)
                event = self._state['event']
                if event and event['state'] == 'observing':
                    event['evidence'].update(attempt_id=attempt_id, run_id=run_id, snapshot_ref=attempt_id)
                    event['revision'] += 1
                self._changed()
            try:
                await self._persist()
            except (Exception, asyncio.CancelledError):
                self.finish(attempt_id, failed=True)
                raise
            return True
        return await self._route(prepare)

    def begin(self, attempt_id, operation=None, request=None, run_id=None, cancel=None, secrets=(), loop=None):
        with self._lock:
            if self._closed or self._state['unsaved']:
                raise AgentError('monitoring_waiting')
            if (not self._loaded or self._state['attempt_id'] != attempt_id or self._state['status'] != 'prepared'
                    or run_id is not None and run_id != self._state['run_id']
                    or operation is not None and operation != self._state['operation']):
                raise AgentError('monitoring_attempt_mismatch')
            if request is not None and identity([self._state['operation'], _request_value(request)]) != self._state['request_hash']:
                raise AgentError('monitoring_attempt_mismatch')
            self._secrets = tuple(sorted({item for item in secrets if isinstance(item, str) and item}, key=len, reverse=True))
            self._tails = dict.fromkeys(self._state['partial'], '')
            self._cancel = cancel
            if loop is None:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = self._owner
            self._execution_loop = loop
            self._start = self._last = self.clock()
            self._state.update(status='running', started_at=self.wall_clock(), last_progress_at=self.wall_clock())
            text = self._request or ''
            for secret in self._secrets:
                text = text.replace(secret, '[已遮蔽]')
            self._state['request'] = text
            self._request = None
            self._state['counts']['requests'] += 1
            self._changed()
        self._watch()
        self._schedule(True)

    def _fragment_text(self, name, value, final=False):
        text, out, index = self._tails.get(name, '') + value, [], 0
        while index < len(text):
            if any(len(text) - index < len(secret) and secret.startswith(text[index:]) for secret in self._secrets):
                if final:
                    out.append('[已遮蔽]')
                    index = len(text)
                break
            secret = next((secret for secret in self._secrets if text.startswith(secret, index)), None)
            out.append('[已遮蔽]' if secret else text[index])
            index += len(secret) if secret else 1
        self._tails[name] = text[index:]
        self._state['partial'][name] += ''.join(out)

    def fragment(self, attempt_id, content='', reasoning='', arguments=''):
        values = {'content': content, 'reasoning': reasoning, 'arguments': arguments}
        if any(not isinstance(value, str) for value in values.values()):
            raise AgentError('invalid_input')
        with self._lock:
            if self._closed or attempt_id != self._state['attempt_id'] or self._state['status'] != 'running':
                return False
            meaningful = any(value.strip() for value in values.values())
            for name, value in values.items():
                self._fragment_text(name, value)
                field = 'argument_chars' if name == 'arguments' else name + '_chars'
                self._state['progress'][field] += len(value)
            if meaningful:
                self._last = self.clock()
                self._state['last_progress_at'] = self.wall_clock()
                self._resolve('no_output')
            self._changed(False)
            self.check()
        self._schedule()
        return meaningful

    def reading_complete(self, attempt_id):
        """SDK已完整返回；保存窗口只保留发送门，永不取消Graph保存。"""
        with self._lock:
            if attempt_id != self._state['attempt_id'] or self._state['status'] != 'running':
                return False
            self._cancel = self._execution_loop = None
            for name in self._state['partial']:
                self._fragment_text(name, '', final=True)
            self._state.update(status='finishing', interrupt_state='finishing',
                               elapsed_seconds=max(0, self.clock() - self._start))
            self._resolve('no_output')
            self._changed()
        self._schedule(True)
        return True

    def _alert(self, reason, severity='warning'):
        event = self._state['event']
        if event is None or event['state'] == 'resolved':
            event = {'id': str(uuid.uuid4()), 'revision': 0, 'kind': reason, 'severity': severity,
                'state': 'open', 'reason': reason, 'reasons': [], 'evidence': {}}
            self._state['event'] = event
        if reason in event['reasons'] and event['state'] == 'open':
            return
        if reason not in event['reasons']:
            event['reasons'].append(reason)
        event.update(state='open', kind=reason, reason=reason,
                     severity='warning' if severity == 'warning' or event['severity'] == 'warning' else 'info')
        event['revision'] += 1
        event['evidence'].update(attempt_id=self._state['attempt_id'], run_id=self._state['run_id'],
            repeat_count=self._state['counts']['repeats'], snapshot_ref=self._state['attempt_id'])
        correction = self._state['correction']
        if correction:
            event['evidence'].update(target=correction['target'], correction_errors=correction['error_count'],
                                     correction_seconds=correction['elapsed_seconds'])
        self._state['observe_until'] = None
        if severity == 'warning':
            self._state['waiting'] = True
            if self._state['status'] == 'running' and self._state['interrupt_state'] not in ('requested', 'dispatched', 'unavailable'):
                self._state['interrupt_state'] = 'finishing'
        self._changed()

    def _resolve(self, reason=None):
        event = self._state['event']
        if event is None or event['state'] == 'resolved' or reason is not None and reason not in event['reasons']:
            return
        event['reasons'] = ([value for value in event['reasons'] if value != reason] if reason else
                            [value for value in event['reasons'] if value.startswith('correction_') and self._state['correction']])
        event['revision'] += 1
        if not event['reasons'] and self._state['stop_reason']:
            event['reasons'] = [self._state['stop_reason']]
            event['state'] = 'open'
        if not event['reasons']:
            event['state'] = 'resolved'
            self._state.update(waiting=self._state['unsaved'], observe_until=None)
        else:
            event['kind'] = event['reason'] = event['reasons'][0]
        self._changed()

    def check(self):
        with self._lock:
            self._correction_tick()
            now, stamp = self.clock(), self._changes
            event = self._state['event']
            observing = event is not None and event['state'] == 'observing'
            correction = self._state['correction']
            correction_observing = bool(observing and correction and
                                        any(reason.startswith('correction_') for reason in event['reasons']))
            expired = (correction['observe_remaining'] is not None and correction['observe_remaining'] <= 0
                       if correction_observing else self._state['observe_until'] is not None and now >= self._state['observe_until'])
            if observing and expired:
                self._alert(event['reason'], event['severity'])
                observing = False
            if correction and correction['active'] and not observing and not correction['long_noticed']:
                if correction['elapsed_seconds'] >= self.rules['long_seconds']:
                    correction['long_noticed'] = True
                    self._alert('correction_long')
            if self._state['status'] == 'running':
                self._state['elapsed_seconds'] = max(0, now - self._start)
                if not observing and now - self._last >= self.rules['stall_seconds']:
                    self._alert('no_output')
                if (not self._state['long_output_noticed'] and now - self._start >= self.rules['long_seconds']
                        and any(self._state['progress'].values()) and now - self._last < self.rules['stall_seconds']):
                    self._state['long_output_noticed'] = True
                    self._alert('long_output', 'info')
            return self._changes != stamp

    def finish(self, attempt_id, result=None, progress=False, failed=False, incomplete=False):
        with self._lock:
            if attempt_id != self._state['attempt_id'] or self._state['status'] not in ('prepared', 'running', 'finishing'):
                return False
            if self._state['status'] == 'prepared':
                # begin之前尚未发送，不能把保存失败算作请求完成或收费不确定。
                self._request = self._cancel = self._execution_loop = None
                self._tails, self._secrets = {}, ()
                self._state.update(status='failed', interrupt_state='failed', elapsed_seconds=0)
                self._pause_correction()
                self._changed()
                self._schedule(True)
                return True
            for name in self._state['partial']:
                self._fragment_text(name, '', final=True)
            elapsed = self._state['elapsed_seconds'] if self._state['status'] == 'finishing' else max(0, self.clock() - self._start)
            self._state.update(status='incomplete' if incomplete else 'failed' if failed else 'finished',
                elapsed_seconds=elapsed,
                interrupt_state='incomplete' if incomplete else 'failed' if failed else 'finished')
            self._cancel = None
            self._state['counts']['finished'] += 1
            if progress:
                self._state['last_progress_at'] = self.wall_clock()
                self._state['counts']['repeats'] = 0
                self._state['repeat_results'] = {}
                self._resolve()
            elif result is not None:
                self._observe_result(self._state['operation'], self._state['request_hash'], result)
            self._resolve('long_output')
            if incomplete:
                self._alert('interrupted')
            if self._state['waiting']:
                self._pause_correction()
            self._changed()
            self.check()
        self._schedule(True)
        return True

    def _observe_result(self, operation, request_hash, result):
        result_hash = _result_identity(result)
        previous = self._state['repeat_results'].get(request_hash, {})
        count = previous.get('count', 0) + 1 if previous.get('result_hash') == result_hash else 1
        self._state['repeat_results'][request_hash] = {'result_hash': result_hash, 'count': count}
        self._state['counts']['repeats'] = count
        event = self._state['event']
        observing = event is not None and event['state'] == 'observing'
        baseline = self._state['observe_counts'].get(request_hash, {}) if observing else {}
        limit = baseline.get('count', 0) if baseline.get('result_hash') == result_hash else 0
        if count - limit >= self.rules['repeat_limit']:
            self._alert('repeated_result')
            self._state['event']['evidence'].update(operation=operation, request_hash=request_hash)
        self._changed()

    def observe_result(self, operation, request, result, progress=False):
        """报告一次逻辑结果，缓存命中也参与；网络收尾可单独finish(None)。"""
        with self._lock:
            if not self._loaded or self._closed:
                raise AgentError('monitoring_unavailable')
            if progress:
                self._state['repeat_results'] = {}
                self._state['counts']['repeats'] = 0
                self._state['last_progress_at'] = self.wall_clock()
                self._resolve()
                self._changed()
            elif result is not None:
                self._observe_result(operation, identity([operation, _request_value(request)]), result)
            self.check()
        self._schedule(True)
        return self.status()

    async def decision(self, event_id, expected_revision, action, request_id, run_id=None):
        if action not in ('continue_observe', 'interrupt_now', 'pause_after_save') or not isinstance(request_id, str) or not request_id:
            raise AgentError('invalid_input')
        signature = identity([event_id, expected_revision, action, run_id])
        async def decide():
            with self._lock:
                previous = self._state['decisions'].get(request_id)
                if previous is not None:
                    if previous != signature:
                        raise AgentError('operation_conflict')
                    return self.status()
                event = self._state['event']
                if (event is None or event['id'] != event_id or event['state'] == 'resolved'
                        or type(expected_revision) is not int or event['revision'] != expected_revision
                        or event['evidence']['attempt_id'] != self._state['attempt_id']
                        or run_id is not None and run_id != self._state['run_id']):
                    raise AgentError('monitoring_decision_stale')
                if action == 'continue_observe':
                    self._state['stop_reason'] = None
                    event['reasons'] = [reason for reason in event['reasons'] if reason not in ('pause_after_save', 'interrupt_now')]
                    self._state.update(waiting=self._state['unsaved'], observe_until=self.clock() + self.rules['recheck_seconds'],
                                       observe_counts=deepcopy(self._state['repeat_results']))
                    correction = self._state['correction']
                    if correction:
                        correction.update(observed_signature=correction['signature'], observed_count=correction['error_count'],
                                          observe_remaining=self.rules['recheck_seconds'])
                        if self._state['status'] == 'running':
                            self._resume_correction()
                    if event['reasons']:
                        event['state'] = 'observing'
                    else:
                        self._resolve()
                else:
                    self._state['waiting'] = True
                    self._state['stop_reason'] = action
                    self._state['interrupt_state'] = 'finishing' if self._state['status'] in ('running', 'finishing') else self._state['status']
                    self._pause_correction()
                event['revision'] += 1
                self._state['decisions'][request_id] = signature
                self._changed()
                if action == 'interrupt_now':
                    self._interrupt()
            await self._persist()
            self._watch()
            return self.status()
        return await self._route(decide)

    def _interrupt(self):
        callback, loop = self._cancel, self._execution_loop
        attempt, run = self._state['attempt_id'], self._state['run_id']
        if self._state['status'] != 'running' or callback is None or loop is None or loop.is_closed():
            self._state['interrupt_state'] = 'unavailable' if self._state['status'] == 'running' else self._state['interrupt_state']
            return
        self._state['interrupt_state'] = 'requested'
        def cancel_current():
            with self._lock:
                if (self._state['attempt_id'], self._state['run_id'], self._state['status']) != (attempt, run, 'running'):
                    return
                try:
                    result = callback()
                    if inspect.isawaitable(result):
                        loop.create_task(result)
                    if self._state['status'] == 'running':
                        self._state['interrupt_state'] = 'dispatched'
                except Exception:
                    self._state['interrupt_state'] = 'unavailable'
                self._changed()
            self._schedule(True)
        loop.call_soon_threadsafe(cancel_current)

    async def boundary(self):
        async def settle():
            with self._lock:
                self.check()
                if self._state['status'] == 'finished':
                    self._state['interrupt_state'] = 'saved'
                    self._changed()
            await self._persist()
            with self._lock:
                return not self._state['waiting'] and not self._state['unsaved'] and self._state['status'] not in ('running', 'finishing')
        return await self._route(settle)

    async def flush(self):
        """只补存内存中的监测证据，不触发模型或业务结果保存。"""
        async def save():
            await self._persist()
            return not self._state['unsaved']
        return await self._route(save)

    def status(self, include_details=False):
        with self._lock:
            self.check()
            keys = ('version', 'revision', 'run_id', 'attempt_id', 'operation', 'status', 'started_at',
                    'last_progress_at', 'elapsed_seconds', 'progress', 'counts', 'waiting', 'interrupt_state', 'unsaved', 'save_error', 'event')
            result = {key: deepcopy(self._state[key]) for key in keys}
            correction = self._state['correction']
            result['correction'] = ({key: deepcopy(correction[key]) for key in
                ('target', 'operation', 'active', 'elapsed_seconds', 'error_count')} if correction else None)
            if include_details:
                result.update(request=self._state['request'], partial=deepcopy(self._state['partial']))
                result['correction_error'] = correction['last_error'] if correction else None
            return result

    async def close(self):
        async def stop():
            with self._lock:
                if self._state['status'] not in ('running', 'finishing'):
                    self._pause_correction()
            await self._persist()
            with self._lock:
                if self._state['status'] in ('running', 'finishing') or self._state['unsaved'] or self._saved != self._changes:
                    raise AgentError('monitoring_waiting')
                self._closed = True
                if self._timer:
                    self._timer.cancel()
        return await self._route(stop)
