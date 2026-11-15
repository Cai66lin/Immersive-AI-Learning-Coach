"""共用运行预算与能力证据；未知上限不伪造成模型能力。"""

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import time
from urllib.parse import urlsplit

from .profile import ProfileError, checked_path


DEFAULT_RUNTIME = {'context_tokens': 65536, 'request_output_tokens': 8192,
                   'read_timeout_seconds': 300, 'thinking': None}
OVERRIDE_FIELDS = frozenset((*DEFAULT_RUNTIME, 'max_output_tokens'))
LIMIT_FIELDS = ('context_tokens', 'max_output_tokens', 'vision', 'tools', 'thinking')
CACHE_SECONDS = 24 * 60 * 60


class RuntimePolicyError(ValueError):
    def __init__(self, code='invalid_input'):
        self.code = code
        super().__init__(code)


def validate_values(values, *, defaults=False):
    fields = set(DEFAULT_RUNTIME) if defaults else OVERRIDE_FIELDS
    if not isinstance(values, dict) or set(values) - fields:
        raise RuntimePolicyError()
    for key, value in values.items():
        if key == 'thinking':
            if type(value) is not bool and not (defaults and value is None):
                raise RuntimePolicyError()
        elif type(value) is not int or not 0 < value <= 2147483647:
            raise RuntimePolicyError()
    return deepcopy(values)


def runtime_defaults(values=None):
    return {**DEFAULT_RUNTIME, **validate_values(values or {}, defaults=True)}


def metadata_target(provider_id, address, model):
    parsed = urlsplit(address)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise RuntimePolicyError('address_denied')
    if not isinstance(model, str) or not model.strip():
        raise RuntimePolicyError()
    return {'provider_id': str(provider_id), 'base_url': address.rstrip('/'), 'model': model}


def target_key(target):
    return hashlib.sha256(json.dumps(target, sort_keys=True, ensure_ascii=False,
                                    separators=(',', ':')).encode('utf-8')).hexdigest()


def cache_root(registry_root):
    root = Path(registry_root)
    # 正式项目的注册表位于settings/models；其他注入根的缓存不离开该临时根。
    if root.name == 'models' and root.parent.name == 'settings':
        return root.parent.parent / 'cache' / 'model-capabilities'
    return root / 'capability-cache'


def normalize_limits(value):
    if not isinstance(value, dict) or set(value) - set(LIMIT_FIELDS):
        raise RuntimePolicyError('metadata_invalid')
    result = {}
    for key, item in value.items():
        if item is None:
            continue
        if key in ('context_tokens', 'max_output_tokens'):
            if type(item) is not int or not 0 < item <= 2147483647:
                raise RuntimePolicyError('metadata_invalid')
        elif type(item) is not bool:
            raise RuntimePolicyError('metadata_invalid')
        result[key] = item
    return result


def load_metadata(root, target):
    try:
        path = checked_path(root, target_key(target) + '.json')
        if not path.exists():
            return None
        if not path.is_file() or not 0 < path.stat().st_size <= 16384:
            raise RuntimePolicyError('metadata_invalid')
        value = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(value, dict) or set(value) - {'version', 'target', 'limits', 'fetched_at',
                'attempted_at', 'error'} or value.get('version') != 1 or value.get('target') != target):
            raise RuntimePolicyError('metadata_invalid')
        value['limits'] = normalize_limits(value.get('limits', {}))
        for key in ('fetched_at', 'attempted_at'):
            if value.get(key) is not None and (type(value[key]) not in (int, float)
                    or not math.isfinite(value[key]) or value[key] < 0):
                raise RuntimePolicyError('metadata_invalid')
        if value.get('error') not in (None, 'metadata_unavailable', 'metadata_not_provided'):
            raise RuntimePolicyError('metadata_invalid')
        return value
    except (OSError, ValueError, TypeError, ProfileError):
        # 缓存可重建；损坏不能使模型选择、设置和退出失效。
        return {'version': 1, 'target': target, 'limits': {}, 'fetched_at': None,
                'attempted_at': None, 'error': 'metadata_unavailable'}


def metadata_status(value, *, now=None):
    now = time.time() if now is None else now
    if value is None:
        return {'state': 'unknown', 'stale': True, 'fetched_at': None, 'refresh_due': True}
    fetched = value.get('fetched_at')
    attempted = value.get('attempted_at') or fetched
    stale = fetched is None or now - fetched >= CACHE_SECONDS
    return {'state': 'error' if value.get('error') else ('stale' if stale else 'fresh') if value.get('limits') else 'not_provided',
            'stale': stale, 'fetched_at': fetched,
            'refresh_due': attempted is None or now - attempted >= CACHE_SECONDS,
            'reason': value.get('error')}


def builtin_limits(address, model):
    parsed = urlsplit(address)
    if (parsed.scheme == 'https' and parsed.hostname == 'api.deepseek.com'
            and parsed.port in (None, 443) and not parsed.username and not parsed.password
            and not parsed.query and not parsed.fragment and parsed.path.rstrip('/') in ('', '/v1', '/beta')
            and model in ('deepseek-flash', 'deepseek-v4-pro')):
        return {'context_tokens': 1048576, 'max_output_tokens': 393216}
    return {}


def resolve_runtime_profile(address, model, overrides=None, defaults=None, metadata=None, *, context_budget_only=False):
    overrides = validate_values(overrides or {})
    runtime = runtime_defaults(defaults)
    origins = {name: 'default' for name in runtime}
    for name in runtime:
        if name in overrides:
            runtime[name], origins[name] = overrides[name], 'override'
    limits = {name: None for name in LIMIT_FIELDS}
    limit_origins = {name: 'unknown' for name in limits}
    # 已有手工上限保留其声明身份；不能覆盖供应商资料或内置资料中的已知上限。
    for name in ('context_tokens', 'max_output_tokens'):
        if name in overrides and not (name == 'context_tokens' and context_budget_only):
            limits[name], limit_origins[name] = overrides[name], 'manual'
    for name, value in builtin_limits(address, model).items():
        limits[name], limit_origins[name] = value, 'builtin'
    if metadata:
        for name, value in normalize_limits(metadata.get('limits', {})).items():
            limits[name], limit_origins[name] = value, 'provider_api'
    return {'version': 1, 'runtime': runtime, 'limits': limits,
            'sources': {'runtime': origins, 'limits': limit_origins},
            'metadata': {'fetched_at': metadata.get('fetched_at') if metadata else None}}


def validate_profile(profile):
    if (not isinstance(profile, dict) or set(profile) != {'version', 'runtime', 'limits', 'sources', 'metadata'}
            or type(profile.get('version')) is not int or profile['version'] != 1
            or not isinstance(profile.get('runtime'), dict)
            or set(profile['runtime']) != set(DEFAULT_RUNTIME)):
        raise RuntimePolicyError('runtime_profile_invalid')
    validate_values(profile['runtime'], defaults=True)
    if not isinstance(profile.get('limits'), dict) or set(profile['limits']) != set(LIMIT_FIELDS):
        raise RuntimePolicyError('runtime_profile_invalid')
    normalize_limits(profile['limits'])
    sources = profile.get('sources')
    if not isinstance(sources, dict) or set(sources) != {'runtime', 'limits'}:
        raise RuntimePolicyError('runtime_profile_invalid')
    for group, fields in (('runtime', set(DEFAULT_RUNTIME)), ('limits', set(LIMIT_FIELDS))):
        if (not isinstance(sources[group], dict) or set(sources[group]) != fields
                or any(item not in ('default', 'override', 'manual', 'builtin', 'provider_api', 'unknown', 'legacy')
                       for item in sources[group].values())):
            raise RuntimePolicyError('runtime_profile_invalid')
    info = profile.get('metadata')
    if (not isinstance(info, dict) or set(info) != {'fetched_at'} or info['fetched_at'] is not None
            and (type(info['fetched_at']) not in (int, float) or not math.isfinite(info['fetched_at'])
                 or info['fetched_at'] < 0)):
        raise RuntimePolicyError('runtime_profile_invalid')
    return deepcopy(profile)


def legacy_runtime_profile(capabilities):
    """旧课只能使用自身的完整能力快照，不补入现在的默认或缓存。"""
    required = set(DEFAULT_RUNTIME)
    if not isinstance(capabilities, dict) or not required <= set(capabilities):
        raise RuntimePolicyError('capability_required')
    values = validate_values({key: capabilities[key] for key in OVERRIDE_FIELDS if key in capabilities})
    result = resolve_runtime_profile('', '', values)
    result['sources']['runtime'] = {key: 'legacy' for key in DEFAULT_RUNTIME}
    result['sources']['limits'] = {key: 'legacy' if result['limits'][key] is not None else 'unknown'
                                   for key in LIMIT_FIELDS}
    return result


def runtime_for(config):
    if config.get('mode') == 'mock' and not config.get('runtime_profile'):
        values = {key: value for key, value in config.get('capabilities', {}).items() if key in OVERRIDE_FIELDS}
        return resolve_runtime_profile('', '', values)
    return validate_profile(config['runtime_profile']) if config.get('runtime_profile') else legacy_runtime_profile(config['capabilities'])


class RequestBudgetError(ValueError):
    def __init__(self, field='context_tokens'):
        self.code = 'capacity_configuration_required'
        self.field = field
        super().__init__('请求预算与已知上限不一致，请调整运行参数：' + field)


def text_tokens(value):
    chinese = sum(1 for char in value if ord(char) > 127)
    return math.ceil(chinese * 2 + (len(value) - chinese) * .4)


def estimate_tokens(value):
    if isinstance(value, str):
        return text_tokens(value)
    if isinstance(value, dict):
        if value.get('type') == 'image_url' and 'image_url' in value:
            # 这是应用保守预留，不宣称是任一供应商或图片分辨率的精确计量。
            return 4096
        return 8 + sum(text_tokens(str(key)) + estimate_tokens(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return 4 + sum(estimate_tokens(item) for item in value)
    return 2


def has_images(value):
    if isinstance(value, dict):
        return (value.get('type') == 'image_url' and 'image_url' in value
                or any(has_images(item) for item in value.values()))
    return isinstance(value, (list, tuple)) and any(has_images(item) for item in value)


def ensure_request_budget(messages, profile, tools=None):
    profile = validate_profile(profile)
    runtime, limits = profile['runtime'], profile['limits']
    output = runtime['request_output_tokens']
    estimated = estimate_tokens(messages) + (estimate_tokens(tools) if tools else 0)
    if estimated + output > runtime['context_tokens']:
        raise RequestBudgetError()
    if limits['context_tokens'] is not None and estimated + output > limits['context_tokens']:
        raise RequestBudgetError('context_tokens')
    if limits['max_output_tokens'] is not None and output > limits['max_output_tokens']:
        raise RequestBudgetError('max_output_tokens')
    if tools and limits['tools'] is False:
        raise RequestBudgetError('tools')
    if has_images(messages) and limits['vision'] is False:
        raise RequestBudgetError('vision')
    if runtime['thinking'] is True and limits['thinking'] is False:
        raise RequestBudgetError('thinking')
    return {'estimated_input_tokens': estimated, 'requested_output_tokens': output,
            'estimated_window_tokens': runtime['context_tokens']}
