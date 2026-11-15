"""迁入任务的请求与分块缓存守卫，失败保留原缓存而非静默重做。"""

import json
from pathlib import Path


def runtime_payload(repository, job, registry):
    imported = repository.history_transfer(job['task_id'])
    if not imported or imported['generation'] != job['generation']:
        return dict(job['payload'])
    from app.services.task_control_state import CheckpointInvalid
    if imported['reason'] != 'ready' or not imported['frontend_saved'] or not imported['binding']:
        raise CheckpointInvalid('迁入断点或模型映射尚未确认，未开始生成')
    try:
        resolved = registry.resolve('generation', binding=json.loads(imported['binding']), secret=False)
        if resolved['model'] != job['payload']['model_name']:
            raise ValueError()
    except Exception:
        raise CheckpointInvalid('迁入任务所绑定模型已变化，未开始生成') from None
    # context.job仍保存原请求，阶段签名不能随供应商ID适配被重算。
    from .references import relocate
    mapping = json.loads(imported.get('relocation') or '{}')
    return {**relocate(job['payload'], mapping.get('paths', {}), mapping.get('source_root'), mapping.get('target_root')),
            'provider_id': resolved['provider_id']}


def guard_gpt(gpt, imported, required_caches=()):
    if not imported:
        return gpt
    from app.services.task_control_state import CheckpointInvalid
    original = getattr(gpt, '_load_checkpoint', None)
    if original is None:
        raise CheckpointInvalid('当前模型适配器不能核验迁入分块，未开始生成')

    def load(key, signature):
        path = gpt._checkpoint_path(key)
        if Path(path).name in required_caches and not Path(path).is_file():
            raise CheckpointInvalid('迁入的模型分块缓存缺失，未静默重做')
        if Path(path).exists():
            try:
                data = json.loads(Path(path).read_text(encoding='utf-8'))
                if data.get('source_signature') != signature or data.get('version') != 1:
                    raise ValueError()
                if not isinstance(data.get('partials'), list) or any(not isinstance(item, str) for item in data['partials']):
                    raise ValueError()
            except Exception:
                raise CheckpointInvalid('迁入模型分块与当前输入不一致；缓存已保留，未静默重做') from None
        return original(key, signature)

    gpt._load_checkpoint = load
    return gpt
