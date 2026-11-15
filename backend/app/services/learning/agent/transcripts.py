"""Agent仅以课程来源身份请求主后端补取，已存结果直接复用。"""

import math
import asyncio

import httpx

from .contracts import AgentError, identity
from .resource_budget import ResourceBudget


class Transcripts:
    def __init__(self, client_factory=None, monitor_factory=None):
        self.client_factory = client_factory or httpx.AsyncClient
        self.monitor_factory = monitor_factory

    async def read(self, archive, course, source_id, operation_id):
        policy = course.get('learning_tools') or {}
        if policy.get('enabled') is not True or policy.get('transcript') is not True:
            raise AgentError('transcript_authorization_required')
        source = next((row for row in course['sources'] if row['id'] == source_id), None)
        if source is None:
            raise AgentError('source_denied')
        fingerprint = identity({'source': source, 'policy': policy})
        budget = ResourceBudget(archive, course)
        await budget.release_unsent()
        root_operation = operation_id
        operation_id = await budget.attempt_id(root_operation)
        monitor = await self.monitor_factory(archive, course) if self.monitor_factory else None
        existing = await archive.get('transcript_calls', operation_id)
        if existing:
            if existing['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            result = await archive.get('transcript_results', operation_id)
            if result is not None:
                await archive.put('transcript_calls', operation_id, {**existing, 'status': 'complete'})
                await self.settle(archive, course, operation_id, result)
                if monitor:
                    monitor.finish(operation_id)
                    await monitor.flush()
                return result
        intent = dict(existing) if existing else {'fingerprint': fingerprint, 'status': 'started', 'sent': False}
        if existing is None:
            await archive.put('transcript_calls', operation_id, intent)
        reserved, sending = False, False
        try:
            async with self.client_factory(base_url='http://127.0.0.1:8484', timeout=None,
                                          follow_redirects=False, trust_env=False) as client:
                path = '/api/learning-agent/courses/' + course['id'] + '/transcript'
                body = {'source_id': source_id, 'source_revision': source['revision'], 'operation_id': operation_id}
                peek = await client.post(path, json={**body, 'existing_only': True})
                if peek.status_code != 200:
                    self.rejection(peek)
                peeked = peek.json()
                result = peeked.get('cached')
                if result is not None:
                    if not peeked.get('same_operation'):
                        ledger = await archive.get('resource_budget', 'current', {})
                        prior = ledger.get('operations', {}).get(operation_id)
                        if prior and prior.get('sent') is not False:
                            raise AgentError('transcript_request_uncertain')
                        result = {**result, 'reused': True, 'charged_seconds': 0, 'transcription_requests': 0}
                elif existing and existing.get('sent') is not False:
                    raise AgentError(existing.get('error', 'transcript_request_uncertain'))
                else:
                    if course.get('resource_recover_only'):
                        raise AgentError('paused')
                    amount = {'transcript_requests': 1}
                    request = {'source': source, 'engine': policy.get('transcriber')}
                    await budget.reserve(operation_id, amount, request, root_operation=root_operation)
                    reserved = True
                    if monitor:
                        await monitor.before_send(operation_id, 'transcript', request, run_id=course.get('run_id'))
                        # 转录引擎在主后端同步执行，保留真实收尾状态直到结果保存。
                        monitor.begin(operation_id)
                    intent['sent'] = True
                    await archive.put('transcript_calls', operation_id, intent)
                    await budget.sent(operation_id)
                    sending = True
                    response = await client.post(path, json=body)
                    if response.status_code != 200:
                        self.rejection(response)
                    result = response.json()
            if monitor:
                monitor.reading_complete(operation_id)
            if (result.get('source_id') != source_id or result.get('revision') != source['revision']
                    or not isinstance(result.get('transcript', {}).get('text'), str)):
                raise AgentError('transcript_request_uncertain')
        except (Exception, asyncio.CancelledError) as error:
            category = error.category if isinstance(error, AgentError) else (
                'transcript_request_uncertain' if sending else 'transcript_fetch_failed')
            uncertain = category in ('transcript_request_uncertain', 'resource_confirmation_required')
            await archive.put('transcript_calls', operation_id,
                              {**intent, 'sent': sending, 'status': 'uncertain' if uncertain else 'failed', 'error': category})
            if sending:
                await budget.settle(operation_id, {'transcript_requests': 1, 'transcript_seconds': None},
                                    uncertain=uncertain, failure=category)
            elif reserved:
                await budget.release_unsent()
            if monitor:
                monitor.finish(operation_id, failed=not uncertain, incomplete=uncertain)
                await monitor.flush()
            raise AgentError(category) from None
        await archive.put('transcript_results', operation_id, result)
        await archive.put('transcript_calls', operation_id, {**intent, 'status': 'complete'})
        await self.settle(archive, course, operation_id, result)
        if monitor:
            monitor.finish(operation_id)
            await monitor.flush()
        return result

    @staticmethod
    async def settle(archive, course, operation_id, result):
        ledger = await archive.get('resource_budget', 'current', {})
        if operation_id in ledger.get('operations', {}):
            await ResourceBudget(archive, course).settle(operation_id,
                {'transcript_requests': 0 if result.get('reused') else 1,
                 'transcript_seconds': math.ceil(result['charged_seconds']) if result.get('charged_seconds') is not None else None})

    @staticmethod
    def rejection(response):
        raw = response.json()
        allowed = {'transcript_fetch_failed', 'transcriber_not_ready', 'audio_authorization_required',
            'paused', 'monitoring_waiting', 'money_budget_waiting', 'monitoring_unavailable',
            'source_denied', 'exit_in_progress', 'transcript_duration_unknown',
            'source_media_missing', 'transcript_authorization_required', 'source_changed'}
        raise AgentError(raw.get('error') if raw.get('error') in allowed else 'transcript_request_uncertain')
