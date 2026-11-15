"""发送计量、执行不确定状态与可选金额预算分别保存。"""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
import math
import re

from .contracts import AgentError, identity
from .cost_evidence import estimate


RESOURCES = frozenset(('search_requests', 'fetch_requests', 'model_requests',
    'model_input_tokens', 'model_output_tokens', 'transcript_seconds', 'transcript_requests'))
DEFAULT_RULES = {'repeat_limit': 3, 'stall_seconds': 120, 'long_seconds': 600, 'recheck_seconds': 300}


def validate_rules(value=None):
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - set(DEFAULT_RULES):
        raise AgentError('monitoring_policy_invalid')
    result = {**DEFAULT_RULES, **value}
    if any(type(number) is not int or number <= 0 for number in result.values()):
        raise AgentError('monitoring_policy_invalid')
    return result


def decimal_value(value, *, positive=False):
    try:
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError()
        number = Decimal(str(value))
        if not number.is_finite() or number < 0 or positive and number <= 0:
            raise ValueError()
        return number
    except (ValueError, InvalidOperation):
        raise AgentError('money_policy_invalid') from None


def validate_money(value=None):
    value = {} if value is None else value
    if not isinstance(value, dict) or set(value) - {'enabled', 'amount', 'currency', 'warning_ratio'}:
        raise AgentError('money_policy_invalid')
    enabled, amount = value.get('enabled', False), value.get('amount')
    currency, ratio = value.get('currency', 'CNY'), value.get('warning_ratio', .8)
    if (type(enabled) is not bool or not isinstance(currency, str) or not re.fullmatch('[A-Z]{3}', currency)
            or type(ratio) not in (float, int) or not math.isfinite(ratio) or not 0 < ratio < 1):
        raise AgentError('money_policy_invalid')
    if amount is not None:
        amount = format(decimal_value(amount, positive=True), 'f')
    if enabled and amount is None:
        raise AgentError('money_policy_invalid')
    return {'enabled': enabled, 'amount': amount, 'currency': currency, 'warning_ratio': float(ratio)}


def validate_rates(rows=None):
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise AgentError('price_evidence_invalid')
    result = []
    fields = {'source', 'at', 'currency', 'endpoint', 'model', 'service', 'engine',
              'input', 'cache_read', 'cache_write', 'output', 'cache_write_applicable', 'per_request', 'per_second'}
    for row in rows:
        if (not isinstance(row, dict) or set(row) - fields or
                any(not isinstance(row.get(key), str) or not row[key].strip() for key in ('source', 'at', 'currency')) or
                not re.fullmatch('[A-Z]{3}', row['currency'])):
            raise AgentError('price_evidence_invalid')
        try:
            if datetime.fromisoformat(row['at'].replace('Z', '+00:00')).tzinfo is None:
                raise ValueError()
        except ValueError:
            raise AgentError('price_evidence_invalid') from None
        service = row.get('service', 'model')
        if service not in ('model', 'search', 'fetch', 'transcript'):
            raise AgentError('price_evidence_invalid')
        if any(key in row and (not isinstance(row[key], str) or not row[key]) for key in ('endpoint', 'model', 'engine')):
            raise AgentError('price_evidence_invalid')
        if service == 'model' and any(not isinstance(row.get(key), str) or not row[key] for key in ('endpoint', 'model')):
            raise AgentError('price_evidence_invalid')
        item = deepcopy(row)
        for key in ('input', 'cache_read', 'cache_write', 'output', 'per_request', 'per_second'):
            if key in row:
                item[key] = format(decimal_value(row[key]), 'f')
        if 'cache_write_applicable' in row and type(row['cache_write_applicable']) is not bool:
            raise AgentError('price_evidence_invalid')
        result.append(item)
    return result


def validate_counts(value, *, unknown=False):
    if (not isinstance(value, dict) or set(value) - RESOURCES or
            any(not (unknown and number is None) and (type(number) is not int or number < 0) for number in value.values())):
        raise AgentError('resource_receipt_invalid')
    return deepcopy(value)


def validate_policy(value):
    flags = ('enabled', 'web', 'transcript', 'memory', 'download', 'audio', 'images')
    allowed = {*flags, 'version', 'monitoring', 'money_budget', 'rates',
               'search_provider_id', 'search_provider_revision', 'transcriber'}
    if not isinstance(value, dict) or set(value) - allowed or value.get('version', 2) != 2:
        raise AgentError('resource_policy_invalid')
    result = {key: value.get(key, False) for key in flags}
    if any(type(flag) is not bool for flag in result.values()):
        raise AgentError('resource_policy_invalid')
    result.update(version=2, monitoring=validate_rules(value.get('monitoring')),
                  money_budget=validate_money(value.get('money_budget')), rates=validate_rates(value.get('rates')))
    for key in ('search_provider_id', 'search_provider_revision'):
        field = value.get(key)
        if field is not None and (not isinstance(field, str) or not field):
            raise AgentError('resource_policy_invalid')
        result[key] = field
    engine = value.get('transcriber')
    if engine is not None and (not isinstance(engine, dict) or set(engine) - {'transcriber_type', 'whisper_model_size'}
            or not isinstance(engine.get('transcriber_type'), str)):
        raise AgentError('resource_policy_invalid')
    result['transcriber'] = deepcopy(engine)
    return result


class ResourceBudget:
    def __init__(self, archive, course):
        self.archive, self.course = archive, course
        self.policy = validate_policy(course.get('learning_tools') or {})
        self.enabled = True

    async def _load(self):
        value = deepcopy(await self.archive.get('resource_budget', 'current', {
            'version': 2, 'revision': 0, 'used': {}, 'operations': {}, 'active_attempts': {}, 'confirmed_roots': {}}))
        if value.get('version') != 2 or 'carryover' in value or not isinstance(value.get('operations'), dict):
            raise AgentError('learning_state_invalid')
        if type(value.get('revision')) is not int or value['revision'] < 0:
            raise AgentError('resource_receipt_invalid')
        for row in value['operations'].values():
            if (not isinstance(row, dict) or not isinstance(row.get('request'), dict)
                    or row.get('fingerprint') != identity(row['request'])
                    or row.get('service') not in ('model', 'search', 'fetch', 'transcript')
                    or 'rate' not in row or type(row.get('sent')) is not bool
                    or row.get('status') not in ('started', 'uncertain', 'complete', 'failed', 'acknowledged_unknown')):
                raise AgentError('learning_state_invalid')
            validate_counts(row.get('reserved'))
            if row.get('actual') is not None:
                validate_counts(row['actual'], unknown=True)
        return value

    async def _save(self, ledger):
        ledger['revision'] = ledger.get('revision', 0) + 1
        used = {}
        for row in ledger['operations'].values():
            actual = row.get('actual')
            if isinstance(actual, dict):
                for key, number in actual.items():
                    if number is not None:
                        used[key] = used.get(key, 0) + number
            elif row.get('sent') and not row.get('not_sent'):
                for key, number in row['reserved'].items():
                    if key.endswith('_requests'):
                        used[key] = used.get(key, 0) + number
        ledger['used'] = used
        await self.archive.put('resource_budget', 'current', ledger)

    def _money(self, ledger):
        budget = self.policy['money_budget']
        amount, unknown, currencies = Decimal(0), 0, {}
        for row in ledger['operations'].values():
            if not row.get('sent') or row.get('not_sent') or row['status'] == 'started':
                continue
            cost = row.get('cost') or {}
            if cost.get('kind') in ('estimate', 'bill'):
                number = decimal_value(cost.get('amount'))
                currency = cost.get('currency')
                currencies[currency] = str(Decimal(currencies.get(currency, '0')) + number)
                if currency == budget['currency']:
                    amount += number
                else:
                    unknown += 1
            else:
                unknown += 1
        limit = Decimal(budget['amount']) if budget['amount'] is not None else None
        override = bool(ledger.get('money_override'))
        waiting = bool(budget['enabled'] and not override and (unknown or amount >= limit))
        return {'enabled': budget['enabled'], 'limit': budget['amount'], 'currency': budget['currency'],
            'warning_ratio': budget['warning_ratio'], 'known_amount': str(amount),
            'amount': str(amount) if not unknown else None, 'by_currency': currencies, 'unknown_count': unknown,
            'warning': bool(budget['enabled'] and amount >= limit * Decimal(str(budget['warning_ratio']))),
            'waiting': waiting, 'reason': 'cost_unknown' if unknown else 'budget_reached' if waiting else None,
            'continue_until_boundary': override,
            'event_id': identity([self.course.get('id'), ledger['revision'], budget, str(amount), unknown])}

    async def before_send(self, operation_id=None):
        if (await self.archive.get('control', 'pause', {})).get('requested'):
            raise AgentError('paused')
        monitor = await self.archive.get('monitoring', 'current', {})
        if monitor.get('waiting') or monitor.get('unsaved'):
            raise AgentError('monitoring_waiting')
        ledger = await self._load()
        if any(key != operation_id and row['status'] in ('started', 'uncertain') and not row.get('not_sent')
               for key, row in ledger['operations'].items()):
            raise AgentError('resource_request_uncertain')
        if self._money(ledger)['waiting']:
            raise AgentError('money_budget_waiting')

    async def reserve(self, operation_id, amounts, request, *, root_operation=None):
        validate_counts(amounts)
        if not isinstance(operation_id, str) or not operation_id:
            raise AgentError('invalid_input')
        ledger = await self._load()
        fingerprint = identity(request)
        previous = ledger['operations'].get(operation_id)
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            if previous['status'] != 'complete':
                raise AgentError('resource_request_uncertain')
            return previous
        await self.before_send()
        service = next((kind for kind in ('model', 'search', 'fetch', 'transcript') if kind + '_requests' in amounts), 'model')
        price_request = {**request}
        if service in ('search', 'fetch'):
            price_request['endpoint'] = 'https://api.deepseek.com/v1/tools/' + service
        if service == 'transcript':
            price_request['engine'] = (self.policy.get('transcriber') or {}).get('transcriber_type')
        rates = [row for row in self.policy['rates'] if row.get('service', 'model') == service and
                 all(row.get(key) == price_request.get(key) for key in ('endpoint', 'model', 'engine') if key in row)]
        ledger['operations'][operation_id] = {'fingerprint': fingerprint, 'request': deepcopy(request),
            'reserved': deepcopy(amounts), 'status': 'started', 'sent': False, 'root_operation': root_operation or operation_id,
            'service': service, 'rate': deepcopy(rates[0]) if len(rates) == 1 else None}
        await self._save(ledger)
        return deepcopy(ledger['operations'][operation_id])

    async def sent(self, operation_id):
        await self.before_send(operation_id)
        ledger = await self._load()
        row = ledger['operations'].get(operation_id)
        if row is None or row['status'] != 'started' or row.get('sent'):
            raise AgentError('resource_receipt_invalid')
        row['sent'] = True
        await self._save(ledger)

    async def settle(self, operation_id, actual=None, *, uncertain=False, failure=None, usage=None):
        ledger = await self._load()
        row = ledger['operations'].get(operation_id)
        if row is None:
            raise AgentError('resource_receipt_missing')
        if actual is not None:
            validate_counts(actual, unknown=True)
        if row['status'] == 'complete':
            if uncertain or row.get('actual') != actual:
                raise AgentError('operation_conflict')
            return
        row.update(status='uncertain' if uncertain else 'failed' if failure else 'complete', actual=deepcopy(actual))
        if failure:
            row['failure'] = failure
        if usage is not None:
            row['usage'] = deepcopy(usage)
        rate = row.get('rate')
        cost = {'kind': 'unknown', 'reason': 'price_or_usage_missing'}
        if row['service'] == 'model':
            cost = estimate(row.get('usage'), rate, row['request'])
        elif rate and actual is not None and not uncertain and not failure:
            quantity, price = actual.get(row['service'] + '_requests'), rate.get('per_request')
            if row['service'] == 'transcript':
                quantity, price = actual.get('transcript_seconds'), rate.get('per_second')
            if quantity is not None and price is not None:
                cost = {'kind': 'estimate', 'amount': str(decimal_value(price) * quantity),
                        **{key: rate[key] for key in ('currency', 'source', 'at')}}
        row['cost'] = cost
        await self._save(ledger)

    async def release_unsent(self):
        ledger = await self._load()
        changed = False
        for row in ledger['operations'].values():
            if row['status'] == 'started' and row.get('sent') is False:
                row.update(status='complete', actual={key: 0 for key in row['reserved']}, not_sent=True)
                changed = True
        if changed:
            await self._save(ledger)

    async def attempt_id(self, root_operation):
        ledger = await self._load()
        selected = ledger.get('active_attempts', {}).get(root_operation, root_operation)
        row = ledger['operations'].get(selected)
        if row and row.get('not_sent'):
            selected = identity([selected, 'not_sent_recovery'])
            ledger.setdefault('active_attempts', {})[root_operation] = selected
            await self._save(ledger)
        return selected

    async def retry(self, operation_id, expected_receipt, request_id, *, resume_confirmation=None):
        ledger = await self._load()
        row = ledger.get('operations', {}).get(operation_id)
        if not row or identity(row) != expected_receipt or not request_id:
            raise AgentError('stale_revision')
        root = row.get('root_operation', operation_id)
        if root in ledger.get('confirmed_roots', {}):
            active = ledger.get('active_attempts', {}).get(root)
            child = ledger['operations'].get(active)
            if (active and row.get('acknowledged') and resume_confirmation == ledger['confirmed_roots'][root]
                    and (child is None or child.get('not_sent'))):
                return
            raise AgentError('resource_retry_used')
        if row['status'] not in ('started', 'uncertain') and not row.get('failure'):
            raise AgentError('resource_receipt_invalid')
        if row['status'] in ('started', 'uncertain'):
            row['status'] = 'acknowledged_unknown'
        row['acknowledged'] = True
        ledger.setdefault('confirmed_roots', {})[root] = request_id
        if 'model_requests' not in row['reserved']:
            ledger.setdefault('active_attempts', {})[root] = identity([root, request_id, 'confirmed_retry'])
        await self._save(ledger)

    async def status(self):
        ledger = await self._load()
        pending = [{'id': key, 'receipt': identity(row), 'resources': list(row['reserved']),
                    'uncertain': row['status'] in ('started', 'uncertain'),
                    'retry_available': row.get('root_operation', key) not in ledger.get('confirmed_roots', {})}
                   for key, row in ledger['operations'].items() if not row.get('acknowledged') and not row.get('not_sent')
                   and row['status'] in ('started', 'uncertain', 'failed')]
        for root, confirmation in ledger.get('confirmed_roots', {}).items():
            active = ledger.get('active_attempts', {}).get(root)
            child = ledger['operations'].get(active)
            if active and (child is None or child.get('not_sent')):
                previous = next(((key, row) for key, row in ledger['operations'].items()
                    if row.get('acknowledged') and row.get('root_operation', key) == root), None)
                if previous:
                    key, row = previous
                    pending.append({'id': key, 'receipt': identity(row), 'resources': list(row['reserved']),
                        'uncertain': False, 'retry_available': False, 'confirmed': True, 'confirmation_id': confirmation})
        return {'version': 2, 'revision': ledger['revision'], 'used': deepcopy(ledger['used']), 'pending': pending,
                'uncertain': any(row['uncertain'] for row in pending),
                'unknown_usage': any(row.get('actual') is None or any(value is None for value in row.get('actual', {}).values())
                    for row in ledger['operations'].values() if row.get('sent')), 'money': self._money(ledger)}

    async def validate_update(self, policy):
        validate_policy(policy)
        if (await self.status())['pending']:
            raise AgentError('resource_request_uncertain')

    async def confirm(self, operation_id):
        ledger = await self._load()
        row = ledger['operations'].get(operation_id)
        if row and row['status'] in ('started', 'uncertain'):
            row.update(status='acknowledged_unknown', acknowledged=True)
            await self._save(ledger)
        elif row and row['status'] == 'failed' and not row.get('acknowledged'):
            row['acknowledged'] = True
            await self._save(ledger)

    async def allow_until_boundary(self, event_id, expected_revision, request_id):
        if type(expected_revision) is not int or not isinstance(request_id, str) or not request_id:
            raise AgentError('invalid_input')
        ledger = await self._load()
        signature = identity([event_id, expected_revision])
        previous = ledger.get('money_decisions', {}).get(request_id)
        if previous:
            if previous != signature:
                raise AgentError('operation_conflict')
            return await self.status()
        money = self._money(ledger)
        if any(row['status'] == 'started' for row in ledger['operations'].values()):
            raise AgentError('activity_running')
        if not request_id or ledger['revision'] != expected_revision or money['event_id'] != event_id or not money['waiting']:
            raise AgentError('stale_revision')
        ledger['money_override'] = {'request_id': request_id, 'until': 'natural_boundary'}
        ledger.setdefault('money_decisions', {})[request_id] = signature
        await self._save(ledger)
        return await self.status()

    async def boundary(self):
        ledger = await self._load()
        if ledger.get('money_override'):
            ledger.pop('money_override')
            await self._save(ledger)
