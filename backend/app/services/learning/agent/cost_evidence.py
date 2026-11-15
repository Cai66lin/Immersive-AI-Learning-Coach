"""保留供应商原始用量；显式价目形成估价，缺失与矛盾保持可见。"""

from copy import deepcopy
from decimal import Decimal, InvalidOperation

from .contracts import AgentError, identity


def _count(value):
    return value if type(value) is int and value >= 0 else None


def usage(raw):
    raw = raw if isinstance(raw, dict) else {}
    details = raw.get('prompt_tokens_details') or {}
    output_details = raw.get('completion_tokens_details') or {}
    if not isinstance(details, dict):
        details = {}
    if not isinstance(output_details, dict):
        output_details = {}
    result = {'raw': deepcopy(raw), 'input_tokens': _count(raw.get('prompt_tokens')),
              'output_tokens': _count(raw.get('completion_tokens')), 'total_tokens': _count(raw.get('total_tokens')),
              'cache_read_tokens': _count(raw.get('prompt_cache_hit_tokens', details.get('cached_tokens'))),
              'cache_write_tokens': _count(details.get('cache_creation_input_tokens')),
              'cache_miss_tokens': _count(raw.get('prompt_cache_miss_tokens')),
              'reasoning_tokens': _count(output_details.get('reasoning_tokens')), 'valid': True}
    for values, names in ((raw, ('prompt_tokens', 'completion_tokens', 'total_tokens', 'prompt_cache_hit_tokens', 'prompt_cache_miss_tokens')),
                          (details, ('cached_tokens', 'cache_creation_input_tokens')), (output_details, ('reasoning_tokens',))):
        if any(name in values and _count(values[name]) is None for name in names):
            result['valid'] = False
    if ('prompt_cache_hit_tokens' in raw and 'cached_tokens' in details
            and raw['prompt_cache_hit_tokens'] != details['cached_tokens']):
        result['valid'] = False
    total, read, write = (result[key] for key in ('input_tokens', 'cache_read_tokens', 'cache_write_tokens'))
    if total is not None and read is not None and write is not None and read + write > total:
        result['valid'] = False
    if total is not None and read is not None and read > total:
        result['valid'] = False
    miss = result['cache_miss_tokens']
    if total is not None and read is not None and miss is not None and total != read + miss:
        result['valid'] = False
    if result['reasoning_tokens'] is not None and result['output_tokens'] is not None and result['reasoning_tokens'] > result['output_tokens']:
        result['valid'] = False
    if all(result[key] is not None for key in ('input_tokens', 'output_tokens', 'total_tokens')):
        if result['input_tokens'] + result['output_tokens'] != result['total_tokens']:
            result['valid'] = False
    return result


def request_evidence(messages, tools, binding, parameters, endpoint=None, model=None):
    value = {'messages': deepcopy(messages), 'tools': deepcopy(tools), 'model_binding': deepcopy(binding),
             'parameters': deepcopy(parameters), 'endpoint': endpoint, 'model': model}
    value['fingerprint'] = identity(value)
    return value


def estimate(raw, rates, request=None):
    normalized = usage(raw)
    if not isinstance(rates, dict) or not all(rates.get(key) for key in ('source', 'at', 'currency', 'endpoint', 'model')):
        return {'kind': 'unknown', 'reason': 'price_evidence_missing', 'usage': normalized}
    if not request or any(request.get(key) != rates[key] for key in ('endpoint', 'model')):
        return {'kind': 'unknown', 'reason': 'price_binding_mismatch', 'usage': normalized}
    if not normalized['valid'] or normalized['input_tokens'] is None or normalized['output_tokens'] is None:
        return {'kind': 'unknown', 'reason': 'usage_missing_or_conflicting', 'usage': normalized}
    read = normalized['cache_read_tokens']
    write = normalized['cache_write_tokens']
    # 无缓存字段时不能把全部输入伪装为未命中；调用方须提供可核对的计费类别。
    if read is None:
        return {'kind': 'unknown', 'reason': 'cache_usage_missing', 'usage': normalized}
    if write is None:
        if rates.get('cache_write_applicable') is not False:
            return {'kind': 'unknown', 'reason': 'cache_write_usage_missing', 'usage': normalized}
        write = 0
    counts = {'input': normalized['input_tokens'] - read - write, 'cache_read': read,
              'cache_write': write, 'output': normalized['output_tokens']}
    try:
        amount = Decimal(0)
        for key, count in counts.items():
            if count < 0:
                raise ValueError()
            if count:
                price = Decimal(str(rates[key]))
                if not price.is_finite() or price < 0:
                    raise ValueError()
                amount += price * count / Decimal(1000000)
    except (KeyError, ValueError, InvalidOperation):
        return {'kind': 'unknown', 'reason': 'price_or_usage_invalid', 'usage': normalized}
    return {'kind': 'estimate', 'amount': str(amount), 'currency': rates['currency'],
            'source': rates['source'], 'at': rates['at'], 'endpoint': rates['endpoint'],
            'model': rates['model'], 'usage': normalized}


def attempts(rows, rates=None):
    seen, result = {}, []
    for row in rows:
        key = row.get('attempt_id')
        if not isinstance(key, str) or not key:
            raise AgentError('attempt_identity_missing')
        if key in seen:
            if seen[key] != row:
                raise AgentError('attempt_evidence_conflict')
            continue
        seen[key] = deepcopy(row)
        result.append({'attempt_id': key, 'receipt': row.get('receipt'), 'status': row.get('status'),
                       'cost': estimate(row.get('usage'), rates, row.get('request'))})
    return result
