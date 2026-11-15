"""只保留固定调用失败类别，不读取异常文本、请求头或SDK响应体。"""

import json

LABELS = {
    'connection': '模型连接异常', 'timeout': '模型请求超时',
    'provider_rejected': '供应商拒绝请求', 'rate_limited': '供应商限流',
    'provider_error': '供应商服务异常', 'response_save': '模型响应保存未确认',
    'unknown': '模型调用异常',
}


def classify(error, *, saving=False):
    if saving:
        return {'category': 'response_save'}
    status = getattr(error, 'status_code', None)
    status = status if type(status) is int and 100 <= status <= 599 else None
    names = {item.__name__ for item in type(error).__mro__}
    if isinstance(error, TimeoutError) or 'APITimeoutError' in names:
        category = 'timeout'
    elif isinstance(error, ConnectionError) or names & {'APIConnectionError', 'ConnectError', 'ConnectTimeout'}:
        category = 'connection'
    elif status == 429:
        category = 'rate_limited'
    elif status is not None and status >= 500:
        category = 'provider_error'
    elif status in (400, 401, 403, 404, 422):
        category = 'provider_rejected'
    else:
        category = 'unknown'
    return {'category': category, **({'http_status': status} if status is not None else {})}


def latest(connection, run_id):
    row = connection.execute("SELECT usage FROM note_calls WHERE run_id=? AND state IN ('uncertain','rejected') ORDER BY updated DESC,id DESC LIMIT 1", (run_id,)).fetchone()
    if row is None:
        return None
    try:
        value = json.loads(row[0]).get('failure')
    except (TypeError, ValueError, AttributeError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get('category'), str) or value['category'] not in LABELS:
        return None
    result = {'category': value['category']}
    status = value.get('http_status')
    if type(status) is int and 100 <= status <= 599:
        result['http_status'] = status
    return result


def message(failure):
    prefix = LABELS.get((failure or {}).get('category'))
    return ((prefix + '；') if prefix else '') + '调用费用及结果不确定，未重新发送'
