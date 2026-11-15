"""固定工具测试，无课程内容，不执行返回工具的外部动作。"""

import json
from .contracts import LearningError

MESSAGES = [{'role': 'user', 'content': '这是接口测试。只调用learning_connection_probe，参数ok必须为true，不输出其他内容。'}]
TOOLS = [{'type': 'function', 'function': {'name': 'learning_connection_probe', 'description': '仅回报固定接口测试，无外部操作',
    'parameters': {'type': 'object', 'properties': {'ok': {'type': 'boolean', 'enum': [True]}},
                   'required': ['ok'], 'additionalProperties': False}}}]


def validate_probe(response):
    calls = response.get('tool_calls') if isinstance(response, dict) else None
    if not isinstance(calls, list) or len(calls) != 1 or calls[0].get('name') != 'learning_connection_probe':
        raise LearningError('model_response')
    try:
        arguments = calls[0].get('arguments')
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict) or set(arguments) != {'ok'} or arguments['ok'] is not True:
            raise ValueError()
    except (ValueError, TypeError):
        raise LearningError('model_response') from None
