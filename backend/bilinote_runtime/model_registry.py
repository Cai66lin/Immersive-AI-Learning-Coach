"""项目模型的单一配置源：主后端单写、各业务只读，共用DPAPI原子快照。"""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from urllib.parse import urlsplit
import uuid

from .dpapi import WindowsProtector
from .profile import checked_path, runtime_paths
from .model_runtime_policy import (cache_root, load_metadata, metadata_target, resolve_runtime_profile,
                                   runtime_defaults, validate_values)


class RegistryError(RuntimeError):
    def __init__(self, code='model_configuration_invalid'):
        self.code = code
        super().__init__(code)


_locks = {}
_guard = threading.Lock()


def _lock_for(path):
    with _guard:
        return _locks.setdefault(str(path.absolute()), threading.RLock())


def _text(value, *, empty=False):
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise RegistryError()
    return value.strip()


def _address(value):
    value = _text(value)
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError()
        if parsed.query or parsed.fragment:
            raise ValueError()
        parsed.port
        return value.rstrip('/')
    except ValueError:
        raise RegistryError('address_denied') from None


def _now():
    return datetime.now(timezone.utc).isoformat()


class ModelRegistry:
    """不存密钥摘要；连接或能力变更用随机修订号，切换默认不改旧修订。"""

    def __init__(self, root=None, *, protector=None, readonly=False):
        self.root = Path(root) if root is not None else runtime_paths().registry
        self.path = self.root / 'registry.dpapi'
        self.protector = protector or WindowsProtector()
        self.readonly = readonly
        self.lock = _lock_for(self.path)

    @staticmethod
    def _empty():
        return {'version': 1, 'providers': {}, 'models': {}, 'defaults': {},
                'next_model_id': 1, 'learning_routes': {},
                'runtime_defaults': runtime_defaults()}

    def _load(self):
        try:
            checked_path(self.root, self.path.name)
            if not self.path.exists():
                return self._empty()
            if not self.path.is_file() or not 0 < self.path.stat().st_size <= 1048576:
                raise ValueError()
            value = json.loads(self.protector.unprotect(self.path.read_bytes()).decode('utf-8'))
            if isinstance(value, dict):
                value.setdefault('learning_routes', {})
                value.setdefault('runtime_defaults', runtime_defaults())
            if (not isinstance(value, dict) or set(value) != set(self._empty()) or value['version'] != 1
                    or any(not isinstance(value[key], dict) for key in
                           ('providers', 'models', 'defaults', 'learning_routes', 'runtime_defaults'))
                    or type(value['next_model_id']) is not int):
                raise ValueError()
            value['runtime_defaults'] = runtime_defaults(value['runtime_defaults'])
            return value
        except Exception:
            raise RegistryError('credential_unreadable') from None

    def _save(self, value):
        if self.readonly:
            raise RegistryError('configuration_readonly')
        temporary = None
        try:
            checked_path(self.root, self.path.name)
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
            if len(encoded) > 524288:
                raise ValueError()
            sealed = self.protector.protect(encoded)
            self.root.mkdir(parents=True, exist_ok=True)
            temporary = checked_path(self.root, 'registry-' + uuid.uuid4().hex + '.tmp')
            with temporary.open('xb') as stream:
                stream.write(sealed)
                stream.flush()
                os.fsync(stream.fileno())
            checked_path(self.root, self.path.name)
            os.replace(temporary, self.path)
        except RegistryError:
            raise
        except Exception:
            raise RegistryError('credential_save_failed') from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _mutate(self, function):
        with self.lock:
            value = self._load()
            result = function(value)
            self._save(value)
            return deepcopy(result)

    @staticmethod
    def _provider(value, secret=False):
        row = deepcopy(value)
        key = row.pop('api_key')
        row['api_key'] = key if secret else ('••••••••••••' if key else '')
        row['key_configured'] = bool(key)
        return row

    def providers(self, *, secret=False):
        with self.lock:
            from .provider_catalogue import catalogue
            return [self._provider(row, secret) for row in catalogue(self._load()['providers'].values())]

    def provider(self, provider_id, *, secret=False):
        return next((row for row in self.providers(secret=secret) if row['id'] == str(provider_id)), None)

    def save_provider(self, provider_id, **fields):
        provider_id = str(provider_id or uuid.uuid4().hex)

        def change(data):
            previous = data['providers'].get(provider_id)
            if previous is None:
                from .provider_catalogue import templates
                previous_template = next((row for row in templates() if row['id'] == provider_id), {})
            else:
                previous_template = {}
            row = deepcopy(previous) if previous else dict(id=provider_id, name='', logo='custom', type='custom',
                api_key='', base_url='', enabled=1, created_at=_now(), connection_revision=uuid.uuid4().hex)
            if previous_template:
                row.update({key: previous_template[key] for key in ('name', 'logo', 'type', 'base_url')})
            for key in ('name', 'logo', 'type'):
                if fields.get(key) is not None:
                    row[key] = _text(fields[key])
            if fields.get('base_url') is not None:
                row['base_url'] = _address(fields['base_url'])
            if fields.get('enabled') is not None:
                if fields['enabled'] not in (0, 1):
                    raise RegistryError()
                row['enabled'] = int(fields['enabled'])
            key = fields.get('api_key')
            # 空输入保留；展示掩码绝不能作为新密钥落库。
            if key:
                if not isinstance(key, str) or '*' in key or '•' in key:
                    raise RegistryError('credential_invalid')
                row['api_key'] = key
            _text(row['name'])
            _address(row['base_url'])
            if previous and previous['base_url'] != row['base_url'] and not key and row['api_key']:
                if not fields.get('confirm_address_reuse'):
                    raise RegistryError('address_reuse_confirmation_required')
            if previous and any(previous[item] != row[item] for item in ('base_url', 'api_key', 'enabled')):
                row['connection_revision'] = uuid.uuid4().hex
                for model in data['models'].values():
                    if model['provider_id'] == provider_id:
                        model['revision'] = uuid.uuid4().hex
            if any(other['name'] == row['name'] and other['id'] != provider_id for other in data['providers'].values()):
                raise RegistryError('provider_name_exists')
            data['providers'][provider_id] = row
            return self._provider(row)

        return self._mutate(change)

    def delete_provider(self, provider_id):
        provider_id = str(provider_id)

        def change(data):
            data['providers'].pop(provider_id, None)
            data['models'] = {key: row for key, row in data['models'].items() if row['provider_id'] != provider_id}
            data['defaults'] = {key: mid for key, mid in data['defaults'].items() if str(mid) in data['models']}
        self._mutate(change)

    def models(self, provider_id=None, *, enabled_only=True):
        with self.lock:
            data = self._load()
            return [deepcopy(row) for row in data['models'].values()
                    if (provider_id is None or row['provider_id'] == str(provider_id))
                    and (not enabled_only or data['providers'][row['provider_id']]['enabled'])]

    def save_model(self, provider_id, model_name, *, model_id=None, capabilities=None):
        provider_id, model_name = str(provider_id), _text(model_name)

        def change(data):
            if provider_id not in data['providers']:
                raise RegistryError('provider_not_found')
            previous = data['models'].get(str(model_id)) if model_id is not None else next((row for row in
                data['models'].values() if row['provider_id'] == provider_id and row['model_name'] == model_name), None)
            if model_id is not None and previous is None:
                raise RegistryError('model_not_found')
            if previous and previous['provider_id'] != provider_id:
                raise RegistryError('model_identity_changed')
            row = deepcopy(previous) if previous else dict(id=data['next_model_id'], provider_id=provider_id,
                model_name=model_name, capabilities={}, revision=uuid.uuid4().hex, created_at=_now())
            if not previous:
                data['next_model_id'] += 1
            new_caps = deepcopy(row['capabilities'] if capabilities is None else capabilities)
            if not isinstance(new_caps, dict):
                raise RegistryError()
            if row['model_name'] != model_name or row['capabilities'] != new_caps:
                row['revision'] = uuid.uuid4().hex
            row.update(model_name=model_name, capabilities=new_caps)
            data['models'][str(row['id'])] = row
            return row
        return self._mutate(change)

    def delete_model(self, model_id):
        def change(data):
            data['models'].pop(str(model_id), None)
            data['defaults'] = {key: mid for key, mid in data['defaults'].items() if str(mid) != str(model_id)}
        self._mutate(change)

    def select(self, business, model_id):
        if business not in ('generation', 'chat', 'learning'):
            raise RegistryError()

        def change(data):
            model = data['models'].get(str(model_id))
            if not model or not data['providers'][model['provider_id']]['enabled']:
                raise RegistryError('model_not_found')
            data['defaults'][business] = model['id']
        self._mutate(change)

    def resolve(self, business='learning', *, binding=None, secret=False):
        with self.lock:
            data = self._load()
            return self._with_runtime(self._resolve(data, business, binding, secret), data)

    def _with_runtime(self, value, data):
        target = metadata_target(value['provider_id'], value['base_url'], value['model'])
        metadata = load_metadata(cache_root(self.root), target)
        value['runtime_profile'] = resolve_runtime_profile(value['base_url'], value['model'],
            value['capabilities'], data['runtime_defaults'], metadata,
            context_budget_only=data['models'][str(value['binding']['model_id'])].get('context_budget_only') is True)
        return value

    def set_runtime_defaults(self, values):
        validate_values(values, defaults=True)
        def change(data):
            data['runtime_defaults'] = runtime_defaults({**data['runtime_defaults'], **values})
            return data['runtime_defaults']
        return self._mutate(change)

    def update_capabilities(self, model_id, values, *, reset_fields=(), reset_all=False):
        validate_values(values)
        if (not isinstance(reset_fields, (list, tuple)) or any(key not in
                ('context_tokens', 'max_output_tokens', 'request_output_tokens', 'read_timeout_seconds', 'thinking')
                for key in reset_fields) or type(reset_all) is not bool):
            raise RegistryError()
        def change(data):
            row = data['models'].get(str(model_id))
            if row is None:
                raise RegistryError('model_not_found')
            caps = {} if reset_all else deepcopy(row['capabilities'])
            for key in reset_fields:
                caps.pop(key, None)
            caps.update(values)
            validate_values(caps)
            # 新界面调整的是应用窗口预算；旧手工能力声明保留原身份，不能把新预算伪装成实测上限。
            budget_only = True if 'context_tokens' in values else row.get('context_budget_only', False)
            if reset_all or 'context_tokens' in reset_fields:
                budget_only = 'context_tokens' in values
            if caps != row['capabilities'] or budget_only != row.get('context_budget_only', False):
                row['capabilities'] = caps
                row['context_budget_only'] = budget_only
                row['revision'] = uuid.uuid4().hex
            return row
        return self._mutate(change)

    @staticmethod
    def _resolve(data, business='learning', binding=None, secret=False):
        bound = binding
        model_id = bound.get('model_id') if isinstance(bound, dict) else data['defaults'].get(business)
        model = data['models'].get(str(model_id))
        if not model:
            raise RegistryError('model_not_configured')
        provider = data['providers'].get(model['provider_id'])
        if not provider or not provider['enabled']:
            raise RegistryError('model_changed')
        if bound is not None and (not isinstance(bound, dict) or bound.get('revision') != model['revision']):
            raise RegistryError('model_changed')
        from .provider_catalogue import catalogue
        display = next(row for row in catalogue(data['providers'].values()) if row['id'] == provider['id'])
        result = dict(mode='real', model=model['model_name'], base_url=provider['base_url'],
                      capabilities=deepcopy(model['capabilities']),
                      binding={'model_id': model['id'], 'revision': model['revision']},
                      provider_id=provider['id'], provider_name=display['name'], key_configured=bool(provider['api_key']))
        if secret:
            result['api_key'] = provider['api_key']
        return result

    def set_learning_routes(self, routes):
        from .learning_model_plan import ROLES
        if not isinstance(routes, dict) or routes.keys() - set(ROLES):
            raise RegistryError()

        def change(data):
            for role, model_id in routes.items():
                if model_id is None:
                    data['learning_routes'].pop(role, None)
                    continue
                if type(model_id) is not int:
                    raise RegistryError('model_not_found')
                model = data['models'].get(str(model_id))
                if not model or not data['providers'][model['provider_id']]['enabled']:
                    raise RegistryError('model_not_found')
                data['learning_routes'][role] = model_id
        self._mutate(change)

    def learning_plan(self):
        from .learning_model_plan import ROLES
        with self.lock:
            data = self._load()
            roles = {}
            for role in ROLES:
                model_id = data['learning_routes'].get(role, data['defaults'].get('learning'))
                model = data['models'].get(str(model_id))
                if model is None:
                    raise RegistryError('model_not_configured')
                binding = {'model_id': model['id'], 'revision': model['revision']}
                roles[role] = {**self._with_runtime(self._resolve(data, binding=binding), data),
                               'inherited': role not in data['learning_routes']}
            return {'version': 1, 'roles': roles}


    def public(self):
        with self.lock:
            data = self._load()
            return {'providers': self.providers(),
                    'models': deepcopy(list(data['models'].values())), 'defaults': deepcopy(data['defaults']),
                    'learning_routes': deepcopy(data['learning_routes']),
                    'runtime_defaults': deepcopy(data['runtime_defaults']),
                    'storage_available': self.protector.available}
