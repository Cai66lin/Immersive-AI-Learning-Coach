"""单片段分析的稳定前缀与精确恢复上下文；不重切来源或重签旧收据。"""

from copy import deepcopy

from .contracts import AgentError, canonical, identity
from . import input_projection


FORMAT = input_projection.FORMAT






def messages(system, payload, budget=None):
    return input_projection.messages(system, 'analyse', payload, budget)[0]


def receipt_context(job, model_revision):
    if job.get('request_format') != FORMAT:
        return {}
    return {'request_format': job['request_format'],
            'resume_context': {'job': deepcopy(job), 'model_revision': model_revision}}


def call_key(job, messages):
    if job.get('request_format') != FORMAT:
        raise AgentError('learning_state_invalid')
    evidence = job['prepared_request']['evidence']
    if evidence['messages'] != messages or evidence['fingerprint'] != identity({
            key: value for key, value in evidence.items() if key != 'fingerprint'}):
        raise AgentError('request_context_changed')
    return identity([job['base_key'], job.get('correction', 0), messages, evidence['fingerprint']])


def recover(state, receipt, key, model_revision):
    context = receipt.get('resume_context') or {}
    job = context.get('job')
    if (receipt.get('request_format') != FORMAT or context.get('model_revision') != model_revision
            or not isinstance(job, dict) or job.get('request_format') != FORMAT
            or job.get('operation') not in ('analyse', 'route', 'guide', 'teach')
            or not isinstance(receipt.get('input'), list)):
        return None
    try:
        if call_key(job, receipt['input']) != key:
            return None
    except (AgentError, KeyError, TypeError):
        return None
    return {'job': deepcopy(job), 'messages': deepcopy(receipt['input'])}


async def recovery_context(archive, course, receipt, key):
    return recover({}, receipt, key, course['model_revision'])


async def saved_result(archive, course, model=None, state=None):
    """仅核对原冻结请求的完整结果，不读取当前供应商配置或发送新请求。"""
    from bilinote_runtime.learning_model_plan import operation_for
    from .model_plan import frozen_plan
    try:
        plan = frozen_plan(course)
        operation = operation_for(course['phase'])
        pending = await archive.get('pending-results', course['pending_result_ref']) if course.get('pending_result_ref') else None
        keys = [course.get('uncertain_call')]
        if pending:
            keys.insert(0, pending['response'].get('receipt'))
        if state and state.get('job', {}).get('base_key') and state.get('messages'):
            keys.append(call_key(state['job'], state['messages']))
        monitor = await archive.get('monitoring', 'current', {})
        attempts = [monitor.get('attempt_id'), *getattr(model, 'pending_attempts', ())]
        for attempt_id in dict.fromkeys(value for value in attempts if value):
            attempt = await archive.get('model-attempts', attempt_id)
            if attempt:
                keys.append(attempt.get('receipt'))
        for key in dict.fromkeys(key for key in keys if key):
            if key in course.get('applied_receipts', []):
                continue
            receipt = await archive.get('calls', key)
            if not receipt or receipt.get('operation') != operation:
                continue
            context = await recovery_context(archive, course, receipt, key)
            if not context:
                continue
            job = context['job']
            binding = plan['roles'][operation]['binding']
            if job.get('operation') != operation or job.get('model_binding') != binding or receipt.get('model_binding') != binding:
                continue
            response = receipt.get('response') if receipt.get('status') == 'complete' else None
            if response is None and receipt.get('attempt_id'):
                attempt_id = receipt['attempt_id']
                attempt = await archive.get('model-attempts', attempt_id)
                evidence = job['prepared_request']['evidence']
                if not attempt or attempt.get('receipt') != key or attempt.get('request') != evidence:
                    continue
                saved = await archive.get('model-attempt-results', attempt_id)
                response = saved.get('response') if saved and saved.get('status') == 'complete' else None
                if response is None and model is not None:
                    response = getattr(model, 'cached', lambda *_: None)(attempt_id, evidence['fingerprint'])
            if (not isinstance(response, dict) or not isinstance(response.get('message'), dict)
                    or not response.get('finish_reason') or response.get('error')
                    or response.get('model_binding', binding) != binding
                    or response.get('request_fingerprint', job['prepared_request']['evidence']['fingerprint'])
                        != job['prepared_request']['evidence']['fingerprint']):
                continue
            if pending:
                pending_job = deepcopy(pending.get('job'))
                if not isinstance(pending_job, dict) or pending_job.pop('recovery_only', True) is not True:
                    return None
                if (pending_job != job or pending.get('messages') != context['messages']
                        or pending.get('response') != response):
                    return None
            return {**context, 'response': {**deepcopy(response), 'receipt': key}}
    except (AgentError, KeyError, TypeError, AttributeError):
        return None
    return None
