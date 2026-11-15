"""课程方案在图内应用；当前工具组收尾前只保存待应用方案。"""

from copy import deepcopy
from bilinote_runtime.learning_model_plan import ROLES, public_plan, operation_for
from .contracts import AgentError, identity
from bilinote_runtime.model_runtime_policy import RuntimePolicyError, validate_profile


def validate_plan(plan):
    if not isinstance(plan, dict) or set(plan) != {'version', 'roles'} or plan['version'] != 1:
        raise AgentError('model_changed')
    if not isinstance(plan['roles'], dict) or set(plan['roles']) != set(ROLES):
        raise AgentError('model_changed')
    for row in plan['roles'].values():
        if not isinstance(row, dict) or 'api_key' in row or not isinstance(row.get('binding'), dict):
            raise AgentError('model_changed')
        if not row.get('runtime_profile'):
            raise AgentError('learning_state_invalid')
        if row.get('runtime_profile'):
            try:
                validate_profile(row['runtime_profile'])
            except RuntimePolicyError:
                raise AgentError('model_changed') from None


def protocol_complete(messages):
    pending = set()
    for message in messages:
        if message.get('role') == 'assistant':
            if pending:
                return False
            calls = message.get('tool_calls') or []
            ids = [call.get('id') for call in calls]
            if any(not isinstance(key, str) or not key for key in ids) or len(ids) != len(set(ids)):
                return False
            pending.update(ids)
        elif message.get('role') == 'tool':
            key = message.get('tool_call_id')
            if key not in pending:
                return False
            pending.remove(key)
        elif pending:
            return False
    return not pending


def switch_request_allowed(course):
    return (course.get('status') in ('waiting', 'paused')
            and not course.get('pending_result_ref')
            and course.get('failure') in (None, 'provider_rejected'))


def frozen_plan(course):
    plan = course.get('model_plan')
    if plan is None:
        raise AgentError('learning_state_invalid')
    validate_plan(plan)
    if course.get('model_revision') != identity(plan):
        raise AgentError('model_changed')
    return plan


async def failed_request(archive, course):
    if course.get('failure') != 'provider_rejected':
        return None
    latest = next((row.get('receipt') for row in reversed(course.get('usage', [])) if row.get('receipt')), None)
    key = course.get('uncertain_call') or latest
    receipt = await archive.get('calls', key) if key else None
    if course.get('uncertain_call') and receipt and receipt.get('status') == 'complete':
        key = latest
        receipt = await archive.get('calls', key) if key else None
    if (not receipt or receipt.get('status') != 'failed' or receipt.get('category') != course['failure']
            or receipt.get('operation') != operation_for(course['phase']) or not isinstance(receipt.get('input'), list)):
        raise AgentError('model_switch_unsafe')
    plan = frozen_plan(course)
    binding = plan['roles'][receipt['operation']]['binding']
    if receipt.get('model_binding') != binding:
        raise AgentError('model_switch_unsafe')
    context = receipt.get('resume_context')
    if context and context.get('model_revision') != course['model_revision']:
        raise AgentError('model_switch_unsafe')
    return {'receipt': key, 'evidence': identity(receipt)}


async def charge_settled(archive, course):
    key = course.get('uncertain_call')
    if not key:
        return True
    receipt = await archive.get('calls', key)
    return bool(receipt and receipt.get('status') in ('complete', 'failed'))


async def activate_pending(archive, course, settings):
    plan = course.get('pending_model_plan')
    if plan is None or course.get('activity_ref'):
        return False
    frozen_plan(course)
    if course.get('pending_result_ref') or course.get('status') == 'uncertain' or not await charge_settled(archive, course):
        raise AgentError('model_switch_unsafe')
    if course.get('protocol_ref'):
        protocol = await archive.get('protocols', course['protocol_ref'])
        if not protocol or not protocol_complete(protocol.get('messages', [])):
            raise AgentError('model_switch_unsafe')
    candidate = {**course, 'model_plan': deepcopy(plan), 'model_revision': identity(plan)}
    settings.fingerprint(candidate)
    rejected = await failed_request(archive, course)
    previous = course.get('model_revision')
    course.update(model_plan=deepcopy(plan), model_revision=identity(plan), model_mode='real', protocol_ref=None)
    course.pop('pending_model_plan', None)
    if rejected:
        course.setdefault('dismissed_calls', {})[rejected['receipt']] = rejected['evidence']
        course.update(failure=None)
        course.pop('uncertain_call', None)
    course.setdefault('model_plan_changes', []).append({'from_revision': previous,
        'to_revision': course['model_revision'], 'after_course_revision': course['revision'],
        'after_usage_count': len(course.get('usage', [])), **({'rejected_request': rejected} if rejected else {})})
    return True


async def request_switch(archive, course, settings, command):
    if (settings.registry is None or not switch_request_allowed(course)
            or command.get('confirm_model_plan') is not True or not await charge_settled(archive, course)):
        raise AgentError('model_switch_unsafe')
    frozen_plan(course)
    if course.get('activity_ref'):
        settings.fingerprint(course)
    plan = settings.learning_plan()
    if command.get('expected_plan_revision') != identity(plan):
        raise AgentError('stale_configuration')
    course['pending_model_plan'] = deepcopy(plan)
    return await activate_pending(archive, course, settings)


def display_plan(course):
    return {'model_plan': public_plan(course.get('model_plan')),
            'model_plan_pending': course.get('pending_model_plan') is not None,
            'model_switch_available': switch_request_allowed(course)}
