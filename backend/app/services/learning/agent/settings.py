"""新实例的独立DPAPI配置；凭据从不进入图状态、公开返回或追踪。"""

from __future__ import annotations

from copy import deepcopy
import ipaddress
import json
from pathlib import Path
import re
from threading import RLock
from urllib.parse import urlsplit

from .contracts import AgentError, identity
from .shared import shared_module
from bilinote_runtime.model_runtime_policy import RuntimePolicyError, validate_profile


TRACE_ENDPOINTS = frozenset(('https://api.smith.langchain.com',
                             'https://apac.api.smith.langchain.com'))
TRACE_ENVIRONMENTS = frozenset(('local', 'development', 'staging', 'production'))


def _validate_observation_target(endpoint, agent_id, environment):
    if not isinstance(endpoint, str) or endpoint not in TRACE_ENDPOINTS:
        raise AgentError('observation_address_denied')
    if agent_id is not None and (not isinstance(agent_id, str)
            or re.fullmatch(r'[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?', agent_id) is None):
        raise AgentError('observation_agent_invalid')
    if not isinstance(environment, str) or environment not in TRACE_ENVIRONMENTS:
        raise AgentError('observation_environment_invalid')


def _observation_store(base_store):
    """只扩展观测容器；其余字段仍交原凭据容器严格校验。"""
    class ObservationCredentialStore(base_store):
        @staticmethod
        def validate(value):
            legacy = deepcopy(value)
            target = {}
            if isinstance(legacy, dict) and isinstance(legacy.get('last'), dict):
                target = {name: legacy['last'].pop(name) for name in
                          ('endpoint', 'agent_id', 'environment') if name in legacy['last']}
            checked = base_store.validate(legacy)
            if target:
                last = checked['last']
                endpoint = target.get('endpoint', last['base_url'] or 'https://api.smith.langchain.com')
                _validate_observation_target(endpoint, target.get('agent_id'), target.get('environment', 'local'))
                if last['mode'] == 'real' and last['base_url'] != endpoint:
                    raise AgentError('observation_address_denied')
                last.update(target)
            return checked

    return ObservationCredentialStore


class Settings:
    def __init__(self, root: Path, allowed_root: Path, protector=None, registry=None):
        store = shared_module('credential_store').CredentialStore
        if registry is None:
            raise AgentError('configuration_managed')
        self.observation = _observation_store(store)(root / 'observation', allowed_root, protector)
        self.lock = RLock()
        self.registry = registry
        self._observation = self.observation.load()
        self.tools_path = root / 'learning-tools.json'
        self.mcp_path = root / 'mcp-runtime.json'

    def mcp_config(self):
        from bilinote_runtime.profile import is_desktop, is_project, runtime_component, runtime_manifest
        if is_desktop() and not is_project():
            root, manifest = runtime_manifest()
            node, server = runtime_component('node'), runtime_component('filesystem')
            return {'node': str(node), 'server': str(server),
                    'node_sha256': manifest['files'][node.relative_to(root).as_posix()]['sha256'],
                    'server_sha256': manifest['files'][server.relative_to(root).as_posix()]['sha256']}
        if not self.mcp_path.is_file():
            return None
        try:
            return json.loads(self.mcp_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None

    @staticmethod
    def address(raw: str) -> str:
        try:
            parsed = urlsplit(raw)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment or parsed.port not in (None, 443)):
                raise ValueError()
            if parsed.hostname.lower() in ('localhost', 'metadata.google.internal'):
                raise ValueError()
            try:
                address = ipaddress.ip_address(parsed.hostname)
            except ValueError:
                address = None
            if address is not None and not address.is_global:
                raise ValueError()
            return raw.rstrip('/')
        except Exception:
            raise AgentError('address_denied') from None

    def _project_model(self, course=None, secret=False, operation='teach'):
        try:
            if course and course.get('model_plan'):
                from .model_plan import validate_plan
                validate_plan(course['model_plan'])
                binding = course['model_plan']['roles'][operation]['binding']
            else:
                if course:
                    raise AgentError('learning_state_invalid')
                binding = None
            return self.registry.resolve('learning', binding=binding, secret=secret)
        except AgentError:
            raise
        except Exception as error:
            code = getattr(error, 'code', 'configuration_failed')
            raise AgentError(code) from None

    def model_config(self, course=None, operation='teach') -> dict:
        with self.lock:
            value = self._project_model(course, operation=operation)
            self.address(value['base_url'])
            if course:
                frozen = course['model_plan']['roles'][operation]
                value['capabilities'] = deepcopy(frozen['capabilities'])
                value['runtime_profile'] = validate_profile(frozen['runtime_profile'])
            return value

    def learning_plan(self):
        try:
            plan = self.registry.learning_plan()
            for row in plan['roles'].values():
                self.address(row['base_url'])
                row['runtime_profile'] = validate_profile(row['runtime_profile'])
            return plan
        except AgentError:
            raise
        except Exception as error:
            raise AgentError(getattr(error, 'code', 'configuration_failed')) from None

    def effective_plan(self, course):
        self.fingerprint(course)
        return deepcopy(course['model_plan'])

    def status(self) -> dict:
        with self.lock:
            model_error = None
            try:
                config = self.model_config()
                revision = self.fingerprint()
            except Exception as error:
                config = {'mode': 'real', 'model': '', 'base_url': '', 'key_configured': False, 'capabilities': {}}
                revision = None
                model_error = getattr(error, 'category', getattr(error, 'code', getattr(error, 'reason', 'configuration_failed')))
                if model_error not in ('model_not_configured', 'model_changed', 'capability_required',
                                       'invalid_input', 'address_denied', 'credential_unreadable'):
                    model_error = 'configuration_failed'
            trace = self._observation['last'] or {}
            trace_target = self.observation_target()
            plan = None
            try:
                plan = self.learning_plan()
            except AgentError:
                pass
            from bilinote_runtime.learning_model_plan import public_plan
            return {**config, 'learning_plan': public_plan(plan),
                    'model_ready': model_error is None, 'model_error': model_error,
                    'learning_plan_revision': identity(plan) if plan else None,
                    'key_configured': config.get('key_configured', False),
                    'storage_available': self.registry.protector.available,
                    'tracing_enabled': trace.get('mode') == 'real',
                    'trace_project': trace.get('model', 'BiliNote学习Agent'),
                    'trace_key_configured': bool(self._observation['keys'].get(trace_target['endpoint'])),
                    'trace_endpoint': trace_target['endpoint'],
                    'trace_agent_id': trace_target['agent_id'],
                    'trace_environment': trace_target['environment'],
                    'configuration_revision': revision,
                    'model_managed': True,
                    'learning_tools': self.tools_config(), 'search_providers': self.search_providers()}

    def search_providers(self):
        try:
            return [{key: row[key] for key in ('id', 'name', 'key_configured')}
                    for row in self.registry.providers()
                    if row.get('base_url', '').rstrip('/') in ('https://api.deepseek.com', 'https://api.deepseek.com/v1')
                    and row.get('enabled')]
        except Exception:
            return []

    def tools_config(self):
        from .resource_budget import validate_policy
        with self.lock:
            try:
                value = json.loads(self.tools_path.read_text(encoding='utf-8')) if self.tools_path.exists() else {}
                if value and (value.get('version') != 2 or 'limits' in value):
                    raise AgentError('learning_state_invalid')
                result = validate_policy(value)
                return {**result, 'configuration_revision': identity(result)}
            except AgentError:
                raise
            except Exception:
                raise AgentError('resource_policy_invalid') from None

    def configure_tools(self, value):
        from .resource_budget import validate_policy
        with self.lock:
            checked = validate_policy(value)
            if checked['enabled'] and checked['web']:
                provider = self.registry.provider(checked['search_provider_id'])
                if (not provider or not provider.get('enabled') or not provider.get('key_configured')
                        or provider.get('base_url', '').rstrip('/') not in
                            ('https://api.deepseek.com', 'https://api.deepseek.com/v1')):
                    raise AgentError('search_provider_required')
                checked['search_provider_revision'] = provider['connection_revision']
            self.tools_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.tools_path.with_suffix('.pending')
            try:
                with temporary.open('w', encoding='utf-8') as stream:
                    json.dump(checked, stream, ensure_ascii=False, allow_nan=False)
                    stream.flush()
                    import os
                    os.fsync(stream.fileno())
                temporary.replace(self.tools_path)
            except Exception:
                raise AgentError('save_failed') from None

    def freeze_tools(self, consent):
        value = self.tools_config()
        if (not isinstance(consent, dict) or consent.get('confirmed') is not True
                or consent.get('configuration_revision') != value['configuration_revision'] or not value['enabled']):
            raise AgentError('resource_authorization_required')
        result = {key: item for key, item in value.items() if key != 'configuration_revision'}
        selected = consent.get('capabilities')
        if selected is not None:
            flags = {'web', 'memory', 'transcript', 'download', 'audio', 'images'}
            if (not isinstance(selected, dict) or set(selected) != flags
                    or any(type(item) is not bool or item and not value.get(key) for key, item in selected.items())):
                raise AgentError('resource_authorization_required')
            result.update(selected)
        return result

    def search_key(self, course):
        policy = course.get('learning_tools') or {}
        provider = self.registry.provider(policy.get('search_provider_id'), secret=True)
        if (not provider or not provider.get('enabled') or not provider.get('api_key')
                or provider.get('connection_revision') != policy.get('search_provider_revision')
                or provider.get('base_url', '').rstrip('/') not in
                    ('https://api.deepseek.com', 'https://api.deepseek.com/v1')):
            raise AgentError('search_provider_changed')
        return provider['api_key']

    def fingerprint(self, course=None) -> str:
        if course:
            from .model_plan import frozen_plan
            from bilinote_runtime.learning_model_plan import ROLES
            frozen_plan(course)
            for role in ROLES:
                self._project_model(course, operation=role)
            return course['model_revision']
        return identity(self._project_model()['binding'])


    def configure_observation(self, value: dict) -> None:
        with self.lock:
            previous = self._observation['last'] or {}
            target = self.observation_target()
            keys = deepcopy(self._observation['keys'])
            address = value.get('endpoint', target['endpoint'])
            agent_id = value.get('agent_id', target['agent_id'])
            environment = value.get('environment', target['environment'])
            _validate_observation_target(address, agent_id, environment)
            key = value.get('api_key', '')
            if not isinstance(key, str) or key == '••••••••':
                raise AgentError()
            if key:
                keys[address] = key
            enabled = value.get('enabled', False)
            if type(enabled) is not bool or (enabled and address not in keys):
                raise AgentError('credential_required')
            project = value.get('project') or previous.get('model') or 'BiliNote学习Agent'
            if not isinstance(project, str) or not project.strip():
                raise AgentError()
            candidate = {'version': 1, 'keys': keys, 'last': {
                'mode': 'real' if enabled else 'mock', 'base_url': address if enabled else '',
                'model': project, 'endpoint': address, 'agent_id': agent_id, 'environment': environment}}
            self.observation.save(candidate)
            self._observation = candidate

    def model_key(self, course=None, operation='teach') -> str:
        value = self._project_model(course, secret=True, operation=operation)
        self.address(value['base_url'])
        if not value['api_key']:
            raise AgentError('credential_required')
        return value['api_key']

    def model_keys(self, course=None):
        from bilinote_runtime.learning_model_plan import ROLES
        return tuple(self.model_key(course, role) for role in ROLES) if course else (self.model_key(),)

    def observation_target(self) -> dict:
        """返回不含凭据的目的地；旧配置仍使用原美国项目模式。"""
        with self.lock:
            trace = self._observation['last'] or {}
            return {'endpoint': trace.get('endpoint') or trace.get('base_url') or 'https://api.smith.langchain.com',
                    'agent_id': trace.get('agent_id'), 'environment': trace.get('environment', 'local')}

    def observation_key(self, endpoint: str | None = None) -> str | None:
        with self.lock:
            return self._observation['keys'].get(endpoint or self.observation_target()['endpoint'])
