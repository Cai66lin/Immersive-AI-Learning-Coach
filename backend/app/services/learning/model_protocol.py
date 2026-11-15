"""已核对供应商的请求差异，不按模型名称猜测第三方接口能力。"""

import re
from urllib.parse import urlsplit


def _provider_profile(config):
    try:
        address = urlsplit(config['base_url'])
        if (address.scheme != 'https' or address.hostname != 'api.deepseek.com' or
                address.port not in (None, 443) or address.username or address.password or
                address.query or address.fragment or address.path.rstrip('/') not in ('', '/v1', '/beta') or
                config['model'] not in ('deepseek-flash', 'deepseek-v4-pro')):
            return None
        return {'protocol': 'deepseek-thinking-v1',
                'base_url': 'https://api.deepseek.com' + address.path.rstrip('/'), 'model': config['model']}
    except (KeyError, TypeError, ValueError):
        return None


def protocol_profile(config):
    if (config.get('capabilities') or {}).get('thinking') is False:
        return None
    profile = _provider_profile(config)
    if profile and config.get('capabilities'):
        from .model_capabilities import capability_overrides
        profile = {**profile, 'capabilities': capability_overrides(config['capabilities'])}
    return profile


def _qwen_official(config, strict_model=True):
    """只适配已核对的百炼官方域名、路径与精确模型，不按展示名称推断。"""
    try:
        address = urlsplit(config['base_url'])
        host = address.hostname or ''
        official = host in ('dashscope.aliyuncs.com', 'dashscope-intl.aliyuncs.com') or re.fullmatch(
            r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.'
            r'(?:cn-beijing|ap-southeast-1|us-east-1|eu-central-1|ap-northeast-1|cn-hongkong)'
            r'\.maas\.aliyuncs\.com', host)
        return bool(official and address.scheme == 'https' and address.port in (None, 443) and
                    address.username is None and address.password is None and not address.query and not address.fragment and
                    address.path.rstrip('/') == '/compatible-mode/v1' and
                    (not strict_model or config['model'] == 'qwen3.8-27b'))
    except (KeyError, TypeError, ValueError):
        return False


def request_streaming(config, purpose):
    """仅正式学习的已核对Qwen协议使用流式，固定探针保持原请求。"""
    return purpose == 'teaching' and _qwen_official(config)


def request_options(config, purpose):
    if _qwen_official(config):
        if purpose == 'probe':
            # 固定单工具测试不消耗思考预算；返回内容仍由原工具契约严格校验。
            return {'tool_choice': {'type': 'function', 'function': {'name': 'learning_connection_probe'}},
                    'extra_body': {'enable_thinking': False}}
        options = {'tool_choice': 'auto'}
        thinking = (config.get('capabilities') or {}).get('thinking')
        if type(thinking) is bool:
            options['extra_body'] = {'enable_thinking': thinking}
        return options
    if purpose != 'probe' and _qwen_official(config, strict_model=False):
        # 未核对的新型号仍可按标准auto工具协议使用，不猜测其思考扩展能力。
        options = {'tool_choice': 'auto'}
        thinking = (config.get('capabilities') or {}).get('thinking')
        if (config.get('runtime_profile', {}).get('limits', {}).get('thinking') is True
                and type(thinking) is bool):
            options['extra_body'] = {'enable_thinking': thinking}
        return options
    if _provider_profile(config):
        probe = purpose == 'probe'
        if not probe and config.get('runtime_profile') and (config.get('capabilities') or {}).get('thinking') is None:
            return {'tool_choice': 'auto'}
        thinking = bool((config.get('capabilities') or {}).get('thinking', True))
        return {'tool_choice': 'required' if probe else 'auto',
                'extra_body': {'thinking': {'type': 'enabled' if not probe and thinking else 'disabled'}}}
    return {'tool_choice': 'required'}
