"""只查询已登记模型的目录元数据，不发送推理、正文或追踪事件。"""

import json
import os
import threading
import time
import uuid

from bilinote_runtime.model_registry import RegistryError
from bilinote_runtime.model_runtime_policy import (CACHE_SECONDS, cache_root, load_metadata,
    metadata_status, metadata_target, normalize_limits, target_key)
from bilinote_runtime.profile import checked_path


_guard = threading.Lock()
_locks = {}
_attempts = {}


def extract_limits(row):
    """只接受明确命名的能力字段；模型名和权限列表不是能力证据。"""
    if hasattr(row, 'model_dump'):
        row = row.model_dump()
    if not isinstance(row, dict):
        return {}
    fields = {**row, **(row.get('capabilities') if isinstance(row.get('capabilities'), dict) else {})}
    aliases = {'context_tokens': ('context_tokens', 'context_window', 'context_length'),
               'max_output_tokens': ('max_output_tokens', 'max_completion_tokens'),
               'vision': ('supports_vision',), 'tools': ('supports_tools',), 'thinking': ('supports_thinking',)}
    result = {}
    for name, keys in aliases.items():
        for key in keys:
            value = fields.get(key)
            if name in ('vision', 'tools', 'thinking'):
                valid = type(value) is bool
            else:
                valid = type(value) is int and 0 < value <= 2147483647
            if valid:
                result[name] = value
                break
    return normalize_limits(result)


def fetch_models(provider):
    # 代理继续读取应用自己的既有配置，不把代理值、认证或SDK异常写入诊断。
    import httpx
    from openai import OpenAI
    from app.services.proxy_config_manager import ProxyConfigManager
    proxy = ProxyConfigManager().get_proxy_url()
    with httpx.Client(proxy=proxy or None, timeout=5.0, follow_redirects=False, trust_env=False) as transport:
        with OpenAI(api_key=provider['api_key'], base_url=provider['base_url'], http_client=transport,
                    timeout=5.0, max_retries=0) as client:
            page = client.models.list()
            return page.data


def model_row(registry, model_id):
    row = next((item for item in registry.models(enabled_only=False) if item['id'] == model_id), None)
    if row is None:
        raise RegistryError('model_not_found')
    return row


def runtime_view(registry, model_id, *, now=None, include_inflight=True):
    row = model_row(registry, model_id)
    value = registry.resolve('generation', binding={'model_id': row['id'], 'revision': row['revision']})
    target = metadata_target(row['provider_id'], value['base_url'], row['model_name'])
    metadata = load_metadata(cache_root(registry.root), target)
    status = metadata_status(metadata, now=now)
    key = (str(cache_root(registry.root).absolute()), target_key(target))
    with _guard:
        lock, recent = _locks.get(key), _attempts.get(key)
        if include_inflight and lock and lock.locked():
            status.update(state='loading', refresh_due=False)
        elif recent is not None and (time.time() if now is None else now) - recent < CACHE_SECONDS:
            status['refresh_due'] = False
    return {'model_id': model_id, 'runtime_profile': value['runtime_profile'], 'metadata': status}


def refresh_metadata(registry, model_id, *, force=False, fetcher=None, clock=time.time):
    if type(force) is not bool:
        raise RegistryError()
    row = model_row(registry, model_id)
    provider = registry.provider(row['provider_id'], secret=True)
    if not provider or not provider['enabled']:
        raise RegistryError('model_changed')
    target = metadata_target(row['provider_id'], provider['base_url'], row['model_name'])
    root = cache_root(registry.root)
    checked_path(root, target_key(target) + '.json')
    key = (str(root.absolute()), target_key(target))
    now = clock()
    old = load_metadata(root, target)
    with _guard:
        lock = _locks.setdefault(key, threading.Lock())
        recent = _attempts.get(key)
    if not force and (not metadata_status(old, now=now)['refresh_due']
                      or recent is not None and now - recent < CACHE_SECONDS):
        return runtime_view(registry, model_id, now=now)
    if not lock.acquire(blocking=False):
        result = runtime_view(registry, model_id, now=now)
        result['metadata']['state'] = 'loading'
        return result
    try:
        with _guard:
            _attempts[key] = now
        try:
            rows = (fetcher or fetch_models)(provider)
            if not isinstance(rows, list) or len(rows) > 5000:
                raise ValueError()
            limits = {}
            for item in rows:
                plain = item.model_dump() if hasattr(item, 'model_dump') else item
                if isinstance(plain, dict) and plain.get('id') == row['model_name']:
                    limits = extract_limits(plain)
                    break
            value = {'version': 1, 'target': target, 'limits': limits, 'fetched_at': now,
                     'attempted_at': now, 'error': None}
        except Exception:
            value = {**(old or {'version': 1, 'target': target, 'limits': {}, 'fetched_at': None}),
                     'attempted_at': now, 'error': 'metadata_unavailable'}
        # 删除或改目标后，迟到响应不能发布到新目标的缓存。
        current = model_row(registry, model_id)
        current_provider = registry.provider(current['provider_id'])
        if (current['revision'] != row['revision'] or not current_provider
                or metadata_target(current['provider_id'], current_provider['base_url'], current['model_name']) != target):
            raise RegistryError('model_changed')
        temporary = None
        try:
            checked_path(root, target_key(target) + '.json')
            root.mkdir(parents=True, exist_ok=True)
            destination = checked_path(root, target_key(target) + '.json')
            temporary = checked_path(root, uuid.uuid4().hex + '.tmp')
            data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')
            if len(data) > 16384:
                raise ValueError()
            with temporary.open('xb') as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            checked_path(root, destination.name)
            os.replace(temporary, destination)
        except Exception:
            result = runtime_view(registry, model_id, now=now, include_inflight=False)
            result['metadata'].update(state='error', reason='metadata_unavailable', refresh_due=False)
            return result
        finally:
            if temporary is not None:
                try:
                    checked_path(root, temporary.name).unlink(missing_ok=True)
                except (OSError, ValueError):
                    pass
        return runtime_view(registry, model_id, now=now, include_inflight=False)
    finally:
        lock.release()
