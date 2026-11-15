"""DeepSeek原始搜索与抓取工具，成功产物先保存，受理未知不自动重发。"""

from copy import deepcopy
import asyncio
import ipaddress
import json
from urllib.parse import urldefrag, urlsplit

import httpx

from .contracts import AgentError, identity
from .resource_budget import ResourceBudget


def public_url(value):
    try:
        parsed = urlsplit(value)
        if (not isinstance(value, str) or len(value) > 8192 or parsed.scheme not in ('http', 'https')
                or not parsed.hostname or parsed.username or parsed.password
                or parsed.hostname.lower() in ('localhost', 'metadata.google.internal')
                or parsed.hostname.lower().endswith(('.localhost', '.local'))):
            raise ValueError()
        try:
            address = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError()
        return value
    except (ValueError, TypeError, AttributeError):
        raise AgentError('source_address_denied') from None


class ExternalTools:
    def __init__(self, settings, client_factory=None, monitor_factory=None):
        self.settings = settings
        self.client_factory = client_factory or httpx.AsyncClient
        self.monitor_factory, self.pending = monitor_factory, {}

    async def execute(self, archive, course, name, arguments, operation_id):
        policy = course.get('learning_tools') or {}
        if policy.get('enabled') is not True or policy.get('web') is not True:
            raise AgentError('web_authorization_required')
        if name == 'search_web':
            if (set(arguments) - {'query', 'count'} or not isinstance(arguments.get('query'), str)
                    or not 1 <= len(arguments['query'].strip()) <= 128
                    or type(arguments.get('count', 5)) is not int or not 1 <= arguments.get('count', 5) <= 50):
                raise AgentError('invalid_input')
            body = {'query': arguments['query'], 'count': arguments.get('count', 5), 'need_content': True}
            endpoint, amount = 'search', {'search_requests': 1}
        elif name == 'fetch_web' and set(arguments) == {'url'}:
            source_url = public_url(arguments['url'])
            body = {'url': urldefrag(source_url).url if urlsplit(source_url).fragment else source_url}
            endpoint, amount = 'fetch', {'fetch_requests': 1}
        else:
            raise AgentError('invalid_input')
        request = {'tool': name, 'body': body, 'provider': policy.get('search_provider_id')}
        # 仅新接纳的非空锚点增加引用身份，保持旧请求收据可恢复。
        if name == 'fetch_web' and source_url != body['url']:
            request['source_url'] = source_url
        fingerprint = identity(request)
        budget = ResourceBudget(archive, course)
        await budget.release_unsent()
        root_operation = operation_id
        operation_id = await budget.attempt_id(root_operation)
        monitor = await self.monitor_factory(archive, course) if self.monitor_factory else None
        pending_key = (archive.course_id, operation_id)
        previous = await archive.get('external_calls', operation_id)
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            saved = await archive.get('external_results', operation_id) or self.pending.get(pending_key)
            if saved is not None:
                await archive.put('external_results', operation_id, saved)
                await archive.put('external_calls', operation_id,
                    {**previous, 'status': 'complete', 'result': operation_id})
                await ResourceBudget(archive, course).settle(operation_id, amount)
                if monitor:
                    monitor.finish(operation_id)
                    await monitor.flush()
                self.pending.pop(pending_key, None)
                return saved
            raise AgentError(previous.get('error', 'resource_request_uncertain'))
        if course.get('resource_recover_only'):
            raise AgentError('paused')
        key = self.settings.search_key(course)
        await budget.reserve(operation_id, amount, request, root_operation=root_operation)
        intent = {'fingerprint': fingerprint, 'status': 'started', 'tool': name, 'sent': False}
        await archive.put('external_calls', operation_id, intent)
        try:
            if monitor:
                await monitor.before_send(operation_id, endpoint, request, run_id=course.get('run_id'))
                monitor.begin(operation_id, cancel=asyncio.current_task().cancel, secrets=(key,))
            async with self.client_factory(base_url='https://api.deepseek.com', timeout=30,
                                          follow_redirects=False) as client:
                await budget.sent(operation_id)
                intent['sent'] = True
                response = await client.post('/v1/tools/' + endpoint, json=body,
                                             headers={'Authorization': 'Bearer ' + key})
                status = response.status_code
                if status != 200:
                    raise AgentError('web_request_rejected')
                raw = response.json()
                raw = json.loads(json.dumps(raw, ensure_ascii=False).replace(key, '[应用密钥已遮蔽]'))
                if monitor:
                    monitor.fragment(operation_id, content=json.dumps(raw, ensure_ascii=False))
                    monitor.reading_complete(operation_id)
                if endpoint == 'search':
                    if not isinstance(raw, dict) or not isinstance(raw.get('results'), list):
                        raise AgentError('web_response_invalid')
                    items = []
                    for item in raw['results']:
                        if (not isinstance(item, dict) or not isinstance(item.get('title'), str)
                                or not isinstance(item.get('summary'), str)
                                or not isinstance(item.get('content'), str)):
                            raise AgentError('web_response_invalid')
                        items.append({'kind': 'web', 'url': public_url(item.get('url')),
                                      'title': item['title'], 'summary': item['summary'],
                                      'content': item['content'], 'published_at': item.get('date'), 'version': None})
                else:
                    if (not isinstance(raw, dict) or not isinstance(raw.get('content'), str)
                            or not raw['content'].strip() or not isinstance(raw.get('title'), str)):
                        raise AgentError('web_response_invalid')
                    items = [{'kind': 'web', 'url': source_url, 'title': raw['title'],
                              'content': raw['content'], 'summary': '', 'version': None}]
                result = {'items': items, 'raw': raw, 'tool': name, 'http_status': status}
        except (Exception, asyncio.CancelledError) as error:
            known = isinstance(error, AgentError) or not intent['sent']
            category = error.category if isinstance(error, AgentError) else (
                'resource_request_uncertain' if intent['sent'] else 'web_request_failed')
            await archive.put('external_calls', operation_id,
                              {**intent, 'status': 'failed' if known else 'uncertain', 'error': category,
                               **({'http_status': status} if 'status' in locals() else {})})
            if intent['sent']:
                await budget.settle(operation_id, amount if known else None, uncertain=not known, failure=category)
            else:
                await budget.release_unsent()
            if monitor:
                monitor.finish(operation_id, failed=known, incomplete=not known)
                await monitor.flush()
            raise AgentError(category) from None
        self.pending[pending_key] = deepcopy(result)
        await archive.put('external_results', operation_id, result)
        await archive.put('external_calls', operation_id,
                          {**intent, 'status': 'complete', 'result': operation_id, 'http_status': status})
        await budget.settle(operation_id, amount)
        if monitor:
            monitor.finish(operation_id)
            await monitor.flush()
        self.pending.pop(pending_key, None)
        return deepcopy(result)
