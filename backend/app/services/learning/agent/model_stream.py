"""有效流片段供本机监测；完整响应沿模型契约单独交付。"""


class StreamIncomplete(Exception):
    """仅标记可能已计费的未完整响应，不携带供应商原文。"""


def _record(value):
    if isinstance(value, dict):
        return value
    return value.model_dump(exclude_none=True)


def _append(target, value):
    if value is None:
        return
    if not isinstance(value, str):
        raise StreamIncomplete()
    target.append(value)


async def read_completion_stream(stream, on_fragment=None):
    """按工具索引拼接碎片；结束标记和流正常收尾缺一不可。"""
    content, reasoning, tools = [], [], {}
    finish, model, usage = None, None, {}
    try:
        async for item in stream:
            chunk = _record(item)
            if chunk.get('error') is not None:
                raise StreamIncomplete()
            reported = chunk.get('model')
            if reported is not None:
                if not isinstance(reported, str) or not reported or model not in (None, reported):
                    raise StreamIncomplete()
                model = reported
            if chunk.get('usage') is not None:
                usage = dict(_record(chunk['usage']))
            for value in chunk.get('choices') or []:
                choice = _record(value)
                if choice.get('index') != 0:
                    raise StreamIncomplete()
                delta = _record(choice.get('delta') or {})
                reason = choice.get('finish_reason')
                if finish is not None and (delta or reason is not None):
                    raise StreamIncomplete()
                if delta.get('role') not in (None, 'assistant'):
                    raise StreamIncomplete()
                _append(content, delta.get('content'))
                _append(reasoning, delta.get('reasoning_content'))
                arguments = []
                for fragment in delta.get('tool_calls') or []:
                    fragment = _record(fragment)
                    index = fragment.get('index')
                    if type(index) is not int or index < 0 or fragment.get('type') not in (None, 'function'):
                        raise StreamIncomplete()
                    target = tools.setdefault(index, {'id': [], 'name': [], 'arguments': []})
                    function = _record(fragment.get('function') or {})
                    _append(target['id'], fragment.get('id'))
                    _append(target['name'], function.get('name'))
                    _append(target['arguments'], function.get('arguments'))
                    _append(arguments, function.get('arguments'))
                if on_fragment is not None and any((delta.get('content'), delta.get('reasoning_content'), ''.join(arguments))):
                    await on_fragment(content=delta.get('content') or '', reasoning=delta.get('reasoning_content') or '',
                                      arguments=''.join(arguments))
                if reason is not None:
                    if not isinstance(reason, str) or not reason:
                        raise StreamIncomplete()
                    finish = reason
        if finish is None or model is None:
            raise StreamIncomplete()
        message = {'role': 'assistant'}
        if content:
            message['content'] = ''.join(content)
        if reasoning:
            message['reasoning_content'] = ''.join(reasoning)
        if tools:
            message['tool_calls'] = []
            for _, value in sorted(tools.items()):
                identifier, name = ''.join(value['id']), ''.join(value['name'])
                if finish != 'length' and (not identifier or not name):
                    raise StreamIncomplete()
                message['tool_calls'].append({'id': identifier, 'type': 'function',
                    'function': {'name': name, 'arguments': ''.join(value['arguments'])}})
        return {'message': message, 'finish_reason': finish, 'usage': usage, 'model': model}
    except StreamIncomplete:
        raise
    except Exception:
        raise StreamIncomplete() from None
