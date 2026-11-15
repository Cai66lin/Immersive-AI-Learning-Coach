"""模型能力配置；官方预设是有日期的依据，不推断第三方代理能力。"""

from urllib.parse import urlsplit

from .contracts import LearningError

FIELDS = ('context_tokens', 'max_output_tokens', 'request_output_tokens', 'read_timeout_seconds', 'thinking')
MOCK_CAPABILITIES = {'context_tokens': 262144, 'max_output_tokens': 32768, 'request_output_tokens': 8192,
                     'read_timeout_seconds': 300, 'thinking': False, 'origin': 'mock', 'source': ''}


def resolve_capabilities(address, model, overrides=None):
    parsed = urlsplit(address)
    official = (parsed.scheme == 'https' and parsed.hostname == 'api.deepseek.com' and
                parsed.port in (None, 443) and not parsed.username and not parsed.password and
                not parsed.query and not parsed.fragment and parsed.path.rstrip('/') in ('', '/v1', '/beta') and
                model in ('deepseek-flash', 'deepseek-v4-pro'))
    value = {'context_tokens': 1048576, 'max_output_tokens': 393216, 'request_output_tokens': 65536,
             'read_timeout_seconds': 300, 'thinking': True} if official else {}
    if overrides is not None:
        if not isinstance(overrides, dict) or any(name not in FIELDS for name in overrides):
            raise LearningError('invalid_input')
        value.update(overrides)
        if official and 'thinking' in overrides and 'request_output_tokens' not in overrides:
            value['request_output_tokens'] = 65536 if value['thinking'] else 8192
    if not value:
        raise LearningError('capability_required')
    for name in FIELDS[:-1]:
        if type(value.get(name)) is not int or value[name] <= 0:
            raise LearningError('capability_required')
    if type(value.get('thinking')) is not bool or not (
            value['request_output_tokens'] <= value['max_output_tokens'] < value['context_tokens']):
        raise LearningError('invalid_input')
    return {**value, 'origin': 'manual' if overrides else 'official',
            'source': 'https://api-docs.deepseek.com/api/create-chat-completion/' if official else '',
            'verified_on': '2026-10-21' if official else '', 'target': address.rstrip('/') + '|' + model}


def capability_overrides(value):
    """仅保存非敏感能力字段，不能夹带其他配置或密钥。"""
    return {name: value[name] for name in FIELDS if name in value} if isinstance(value, dict) else None
