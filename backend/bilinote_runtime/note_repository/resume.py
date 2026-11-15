"""导入运行仅经明确模型对应确认后接回原调度器，登记仍暂停，不新增模型循环。"""

import json
from contextlib import closing
from urllib.parse import urlsplit, urlunsplit

from .contracts import RepositoryError, canonical, digest, identity, require_public_metadata
from bilinote_runtime.model_runtime_policy import RuntimePolicyError, validate_profile


def validate_frozen_runtime(value):
    if (not isinstance(value, dict) or set(value) != {'version', 'provider_id', 'model_name', 'endpoint',
            'registry_binding', 'runtime_profile'} or value.get('version') != 1
            or not isinstance(value.get('registry_binding'), dict)):
        raise RepositoryError('runtime_configuration_unavailable')
    require_public_metadata(value)
    try:
        validate_profile(value['runtime_profile'])
    except RuntimePolicyError:
        raise RepositoryError('runtime_configuration_unavailable') from None
    return value


def freeze_model_runtime(payload, registry=None):
    from bilinote_runtime.model_registry import ModelRegistry, RegistryError
    registry = registry or ModelRegistry()
    provider_id, model_name = payload.get('provider_id'), payload.get('model_name')
    if provider_id is not None and model_name:
        row = next((item for item in registry.models(str(provider_id)) if item['model_name'] == model_name), None)
        if row is None:
            raise RegistryError('model_not_found')
        config = registry.resolve('generation', binding={'model_id': row['id'], 'revision': row['revision']})
    else:
        config = registry.resolve('generation')
    return validate_frozen_runtime({'version': 1, 'provider_id': config['provider_id'], 'model_name': config['model'],
        'endpoint': config['base_url'], 'registry_binding': config['binding'], 'runtime_profile': config['runtime_profile']})


def frozen_runtime(repository, run_id):
    with closing(repository.database.connect()) as connection:
        row = connection.execute("SELECT payload,digest FROM note_stages WHERE run_id=? AND stage='generation_runtime'",
                                 (run_id,)).fetchone()
    if row is None:
        return None
    value = json.loads(row['payload'])
    if digest(value) != row['digest']:
        raise RepositoryError('stage_integrity')
    return validate_frozen_runtime(value)


def public_model_binding(provider, model_name):
    endpoint = urlsplit(provider['base_url'])
    host = endpoint.hostname or ''
    if endpoint.port:
        host += ':' + str(endpoint.port)
    return {'provider_id': str(provider['id']), 'provider_type': provider['type'], 'model_name': model_name,
            'endpoint': urlunsplit((endpoint.scheme, host, endpoint.path, '', '')), 'revision': None}


def documents(repository, run_id, connection):
    result = {}
    for row in connection.execute('SELECT stage,payload,digest FROM note_stages WHERE run_id=?', (run_id,)):
        value = json.loads(row['payload'])
        if digest(value) != row['digest']:
            raise RepositoryError('stage_integrity')
        result[row['stage']] = value
    return result


def latest_version(stages, prefix):
    values = [(key, value) for key, value in stages.items() if key.startswith(prefix + ':')]
    if not values:
        return None
    if any(type(value.get('version')) is not int or value['version'] < 0 for _, value in values):
        raise RepositoryError('resume_plan_invalid')
    if len({value['version'] for _, value in values}) != len(values):
        raise RepositoryError('resume_plan_invalid')
    return max((value for _, value in values), key=lambda value: value['version'])


def repair_budget(repository, connection, run_id, *, automatic_attempts, manual, state):
    stages = documents(repository, run_id, connection)
    previous = latest_version(stages, 'repair-budget')
    value = {'automatic_attempts': automatic_attempts, 'manual': bool(manual), 'state': state}
    if previous and all(previous[key] == value[key] for key in value):
        return previous
    value['version'] = previous['version'] + 1 if previous else 0
    repository.save_stage(run_id, 'repair-budget:' + str(value['version']), value, connection=connection)
    return value


def current_mapping(repository, run_id):
    with closing(repository.database.connect()) as connection:
        return latest_version(documents(repository, run_id, connection), 'resume-map')


def check_actual_model(repository, run_id, actual):
    mapping = current_mapping(repository, run_id)
    if mapping is None:
        repository.save_stage(run_id, 'model_binding', actual)
        return
    if mapping['target']['binding'] != actual:
        raise RepositoryError('resume_model_changed')
    with closing(repository.database.connect()) as connection:
        original = documents(repository, run_id, connection).get('model_binding')
    if mapping['source_digest'] != (digest(original) if original is not None else None):
        raise RepositoryError('resume_source_changed')
    # 注册表修订变更亦须停止，不能只按同名模型猜测仍是原配置。
    from app.services.note_repository import resolve_public_generation_model
    current = resolve_public_generation_model(mapping['target']['registry_binding']['model_id'])
    if current != mapping['target']:
        raise RepositoryError('resume_model_changed')


def attach_run(repository, run_id, *, target, operation_id, confirmed=False):
    if confirmed is not True:
        raise RepositoryError('confirmation_required')
    require_public_metadata(target)
    request = {'run_id': identity(run_id), 'target': target}
    with repository.activities.guard, repository.database.transaction() as connection:
        saved = repository.receipt(connection, operation_id, 'resume_mapping', request)
        if saved is not None:
            return saved
        run = repository.run(run_id, connection)
        note = repository._writable(connection, run['note_id'])
        if repository.activities.busy(run['note_id']) or run['state'] in ('running', 'pausing', 'queued', 'cancelled'):
            raise RepositoryError('activity_not_settled')
        latest = connection.execute('SELECT MAX(generation) FROM note_runs WHERE note_id=?', (run['note_id'],)).fetchone()[0]
        if latest != run['generation']:
            raise RepositoryError('run_superseded')
        if run['state'] != 'succeeded' and note['head'] != run['base_head']:
            raise RepositoryError('revision_changed')
        if run['uncertain'] or connection.execute("SELECT 1 FROM note_calls WHERE run_id=? AND state IN ('intent','uncertain')", (run_id,)).fetchone():
            raise RepositoryError('charge_uncertain')
        stages = documents(repository, run_id, connection)
        # 每个声明保留的运行实体都核对；损坏不可变成重下载或重新计费的理由。
        for row in connection.execute("SELECT resource_id FROM note_resource_refs WHERE owner_kind='run' AND owner_id=?", (run_id,)):
            repository.resources.require(connection, row[0])
        if run['state'] != 'succeeded':
            resources = {row[0] for row in connection.execute("SELECT resource_id FROM note_resource_refs WHERE owner_kind='run' AND owner_id=?", (run_id,))}
            for value in stages.values():
                if isinstance(value, dict) and any(item['resource_id'] not in resources for item in value.get('artifacts', [])):
                    raise RepositoryError('stage_resource_missing')
        repair = run['state'] == 'succeeded'
        payload = dict(run['request'])
        if repair:
            note = repository._note(connection, run['note_id'])
            if note['head'] != run['revision_id']:
                raise RepositoryError('revision_changed')
            result = connection.execute('SELECT payload FROM note_revisions WHERE id=?', (note['head'],)).fetchone()
            if not result or json.loads(result[0]).get('completion', {}).get('status') != 'partial':
                raise RepositoryError('run_complete')
            if 'media' not in stages:
                raise RepositoryError('repair_media_missing')
            budget = latest_version(stages, 'repair-budget')
            if budget is None:
                raise RepositoryError('repair_budget_unverified')
            if budget['state'] == 'cancelled':
                raise RepositoryError('run_cancelled')
        else:
            configuration = stages.get('configuration')
            if not isinstance(configuration, dict) or not all(key in configuration for key in ('transcriber_type', 'whisper_model_size')):
                raise RepositoryError('runtime_configuration_unavailable')
            if not isinstance(target, dict) or set(target) != {'binding', 'registry_binding'}:
                raise RepositoryError('model_mapping_required')
            original = stages.get('model_binding')
            binding = target['binding']
            if not isinstance(binding, dict) or set(binding) != {'provider_id', 'provider_type', 'model_name', 'endpoint', 'revision'} or not isinstance(target['registry_binding'], dict):
                raise RepositoryError('model_mapping_required')
            if binding.get('model_name') != run['request'].get('model_name'):
                raise RepositoryError('model_not_equivalent')
            if original and any(original.get(key) != binding.get(key) for key in ('provider_type', 'model_name', 'endpoint')):
                raise RepositoryError('model_not_equivalent')
            if original is None and connection.execute('SELECT 1 FROM note_calls WHERE run_id=?', (run_id,)).fetchone():
                raise RepositoryError('model_binding_unverified')
            previous = latest_version(stages, 'resume-map')
            mapping = {'version': previous['version'] + 1 if previous else 0, 'target': target,
                       'source_digest': digest(original) if original is not None else None}
            repository.save_stage(run_id, 'resume-map:' + str(mapping['version']), mapping, connection=connection)
            payload.update(provider_id=binding['provider_id'], model_name=binding['model_name'], _transcriber_config=configuration)
            if 'prefetched_transcript' in stages:
                payload['prefetched_transcript'] = stages['prefetched_transcript']
            budget = None
        if repository.scheduler is None:
            raise RepositoryError('scheduler_not_ready')
        repository.scheduler.attach_saved_run(connection, run, payload, repair=repair, budget=budget)
        if not repair:
            repository.set_run_state(run_id, 'paused', connection=connection)
        result = {'saved': True, 'note_id': run['note_id'], 'run_id': run_id, 'generation': run['generation'],
                  'paused': True, 'model_requests': 0, 'repair_only': repair,
                  'model_binding': target['registry_binding'] if target else None}
        return repository.save_receipt(connection, operation_id, 'resume_mapping', request, result)
