"""表单快照的单请求综合探针；无课程材料、无配置写入、无隐式重试。"""

from copy import deepcopy
import threading
import time

from bilinote_runtime.model_registry import RegistryError
from .learning.model_diagnostics import classify
from .learning.model_probe import MESSAGES, TOOLS, validate_probe
from .learning.model_protocol import request_options
from urllib.parse import urlsplit
from .learning.contracts import LearningError
from .runtime_activity import activity_guard

def model_address(value):
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 1000 or value != value.strip():
            raise ValueError()
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.hostname:
            raise ValueError()
        local = parsed.hostname in ('127.0.0.1', 'localhost', '::1')
        if parsed.scheme != 'https' and not (parsed.scheme == 'http' and local):
            raise ValueError()
        if local and parsed.port in (8483, 8491, 3018):
            raise LearningError('scope_denied')
        return value.rstrip('/')
    except LearningError:
        raise
    except Exception:
        raise LearningError() from None


_probe_lock = threading.Lock()


def form_config(value, provider_loader):
    model = value.get('model')
    if not isinstance(model, str) or not model.strip():
        raise RegistryError('model_required')
    saved = provider_loader(value['id']) if value.get('id') else None
    address = model_address(value.get('base_url') if value.get('base_url') is not None
                                    else (saved or {}).get('base_url', ''))
    key = value.get('api_key') or ''
    if not isinstance(key, str) or '*' in key or '•' in key:
        raise RegistryError('credential_invalid')
    if not key:
        if not saved or not saved.get('api_key'):
            raise RegistryError('credential_required')
        if address != model_address(saved['base_url']) and value.get('confirm_address_reuse') is not True:
            raise RegistryError('address_reuse_confirmation_required')
        key = saved['api_key']
    return {'base_url': address, 'model': model.strip(), 'api_key': key}


@activity_guard('model_test')
def probe(value, provider_loader, factory=None):
    if value.get('acknowledged') is not True:
        raise RegistryError('consent_required')
    config = form_config(value, provider_loader)
    if not _probe_lock.acquire(blocking=False):
        raise RegistryError('activity_running')
    started = time.monotonic()
    result = {'passed': False, 'response': 'unverified', 'tools': 'unverified',
              'reason': '', 'http_status': None, 'requests': 0}
    try:
        import httpx
        from openai import OpenAI
        with httpx.Client(trust_env=False, follow_redirects=False) as transport:
            with (factory or OpenAI)(api_key=config['api_key'], base_url=config['base_url'],
                    organization='', project='', max_retries=0,
                    timeout=httpx.Timeout(30), http_client=transport) as client:
                result['requests'] = 1
                response = client.chat.completions.create(model=config['model'],
                    messages=deepcopy(MESSAGES), tools=deepcopy(TOOLS), max_tokens=256,
                    **request_options(config, 'probe'))
        if not response.choices:
            result['reason'] = 'no_choices'
        else:
            choice = response.choices[0]
            message = choice.message
            if getattr(message, 'role', 'assistant') != 'assistant':
                result['reason'] = 'model_response'
            else:
                result['response'] = 'passed'
                result['tools'] = 'failed'
                if choice.finish_reason == 'length':
                    result['reason'] = 'output_truncated'
                else:
                    calls = [{'name': call.function.name, 'arguments': call.function.arguments}
                             for call in (message.tool_calls or [])]
                    try:
                        validate_probe({'tool_calls': calls})
                        result.update(passed=True, tools='passed')
                    except Exception:
                        result['reason'] = 'tool_contract_failed' if calls else 'tool_required'
    except Exception as error:
        failure = classify(error)
        result.update(reason=failure.reason, http_status=getattr(failure, 'http_status', None))
    finally:
        _probe_lock.release()
    result['elapsed_ms'] = round((time.monotonic() - started) * 1000)
    return result
