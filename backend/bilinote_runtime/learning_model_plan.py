"""学习模型职责是现有用途的配置，不增加新的模型节点。"""

from copy import deepcopy

ROLES = ('guide', 'analyse', 'route', 'teach')


def operation_for(phase):
    if phase == 'await_framework':
        return 'route'
    if phase in ('await_prepare', 'index'):
        return 'analyse'
    return phase if phase in ('guide', 'analyse', 'route') else 'teach'


def public_plan(plan):
    if not plan:
        return None
    return {'version': 1, 'roles': {role: {key: deepcopy(value) for key, value in row.items()
        if key in ('model', 'provider_id', 'provider_name', 'binding', 'capabilities', 'inherited', 'runtime_profile')}
        for role, row in plan['roles'].items()}}
