"""统一图的协议、公开投影与校验；内容数量不作为知识完整性的上限。"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
import random
import re
from typing import Any, TypedDict


PROTOCOL = 4
STATE_VERSION = 1


class AgentError(Exception):
    """只向公开接口返回固定类别，不透传供应商或凭据错误。"""

    def __init__(self, category: str = 'invalid_input', *, details=None):
        from bilinote_runtime.note_repository.contracts import diagnostic_details
        super().__init__(category)
        self.category = category
        self.details = diagnostic_details(details)


COMMANDS = frozenset(('create', 'pause', 'start_review', 'apply_learning_tools', 'review_notes', 'decide_note_dispute', 'organize_notes', 'defer_note_task', 'continue',
    'confirm_retry', 'confirm_resource', 'recover_resource', 'apply_model_plan', 'rename',
    'revise', 'prepare', 'confirm_framework', 'revise_framework', 'answer'))


def validate_command(value):
    if (not isinstance(value, dict) or not isinstance(value.get('kind'), str)
            or value['kind'] not in COMMANDS):
        raise AgentError('invalid_input')
    return value


class AgentState(TypedDict, total=False):
    course_id: str
    command: dict[str, Any]
    course: dict[str, Any]
    job: dict[str, Any]
    response: dict[str, Any]
    messages: list[dict[str, Any]]
    pending: dict[str, Any]
    public: dict[str, Any]
    route: str
    failed: str
    failure_detail: dict[str, Any]
    observation: dict[str, Any]


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def identity(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def text(value: Any, category: str = 'invalid_output') -> str:
    if not isinstance(value, str) or not value.strip():
        raise AgentError(category)
    return value


def fixed_object(value: Any, required: set[str], optional: set[str] | None = None) -> dict:
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - (optional or set()):
        raise AgentError('invalid_output')
    return value


def validate_activity(value: dict) -> dict:
    fixed_object(value, {'kind', 'title', 'body'}, {
        'options', 'correct_option_id', 'hint', 'references', 'answer_prompt',
        'recognition', 'feedback', 'knowledge_ids', 'disputes', 'assessments', 'ordered_options',
    })
    if value['kind'] not in ('choice', 'lesson', 'example', 'practice', 'summary', 'feedback', 'unit_complete'):
        raise AgentError('invalid_output')
    text(value['title'])
    text(value['body'])
    if 'knowledge_ids' in value and (not isinstance(value['knowledge_ids'], list)
            or any(not isinstance(key, str) or not key for key in value['knowledge_ids'])
            or len(set(value['knowledge_ids'])) != len(value['knowledge_ids'])):
        raise AgentError('invalid_output')
    if value['kind'] == 'choice':
        options = value.get('options')
        if not isinstance(options, list) or len(options) < 2:
            raise AgentError('invalid_output')
        identifiers = []
        for option in options:
            fixed_object(option, {'id', 'label'}, {'description'})
            identifiers.append(text(option['id']))
            text(option['label'])
        if len(identifiers) != len(set(identifiers)):
            raise AgentError('invalid_output')
        if value.get('recognition') and len(options) != 4:
            raise AgentError('invalid_output')
        if value.get('correct_option_id') is not None and value['correct_option_id'] not in identifiers:
            raise AgentError('invalid_output')
    references = value.get('references', [])
    if not isinstance(references, list) or any(not isinstance(item, str) for item in references):
        raise AgentError('invalid_output')
    if 'documents' in value and not isinstance(value['documents'], list):
        raise AgentError('invalid_output')
    if 'disputes' in value and not isinstance(value['disputes'], list):
        raise AgentError('invalid_output')
    return value


def prepare_activity(activity, seed):
    """展示顺序随活动持久保存，评分和原始模型调用继续使用原选项ID。"""
    if activity['kind'] != 'choice' or activity.get('correct_option_id') is None or activity.get('ordered_options') is True:
        return activity
    result = deepcopy(activity)
    options = deepcopy(activity['options'])
    random.Random(identity(seed)).shuffle(options)
    displayed = []
    for index, option in enumerate(options):
        label = re.sub(r'^\s*[A-Z][.、．:：)）]\s*', '', option['label'])
        item = deepcopy(option)
        if re.fullmatch(r'\s*[A-Z]\s*', label) and option.get('description', '').strip():
            label = option['description']
            item.pop('description', None)
        item['label'] = chr(65 + index) + '. ' + label
        displayed.append(item)
    result['display_options'] = displayed
    result['display_order'] = [option['id'] for option in options]
    return result


def require_content_reference(body):
    """新反馈按选项内容说明原因，当前编号由程序根据已存顺序呈现。"""
    plain = re.sub(r'```[\s\S]*?```|`[^`\n]*`', '', body).replace('*', '')
    match = re.search(r'(?:选项|选择了?|选了|答案(?:是|为)?)\s*[A-H](?![A-Za-z0-9_])', plain)
    if match:
        error = AgentError('option_content_required')
        error.model_feedback = {'path': ['body'], 'actual': ' '.join(match.group().split()),
            'expected': '引用实际选项文字解释原因，当前编号由程序呈现。',
            'instruction': '把字母指代改为实际选项文字并说明理由，不用“选了A”等表述；所选及正确选项编号由程序按已存顺序显示。',
            'executed': False, 'activity_saved': False}
        raise error


def public_activity(activity: dict | None) -> dict | None:
    if activity is None:
        return None
    allowed = {'id', 'kind', 'title', 'body', 'options', 'hint', 'references',
               'answer_prompt', 'method_fields', 'status', 'feedback', 'review_available',
               'selection_feedback', 'next_unit_title', 'summary_confirmed'}
    result = {name: value for name, value in activity.items() if name in allowed}
    if activity.get('display_options'):
        result['options'] = deepcopy(activity['display_options'])
    return result


def validate_answer(activity: dict, answer: dict) -> dict:
    if not isinstance(answer, dict):
        raise AgentError()
    if 'text' in answer and not isinstance(answer['text'], str):
        raise AgentError()
    if 'help_direction' in answer and not isinstance(answer['help_direction'], str):
        raise AgentError()
    if 'notes_operation_id' in answer and (not isinstance(answer['notes_operation_id'], str) or not answer['notes_operation_id']):
        raise AgentError()
    if answer.get('action') in ('help', 'difficulty', 'skip', 'dispute'):
        return answer
    if activity['kind'] == 'unit_boundary':
        if answer.get('action') not in ('next_unit', 'complete_course'):
            raise AgentError()
        return answer
    if activity['kind'] in ('summary', 'unit_complete') and answer.get('action') in ('confirm_notes', 'defer_notes', 'decide_dispute'):
        if answer.get('action') == 'confirm_notes' and answer.get('confirm_notes') is not True:
            raise AgentError()
        return answer
    if activity['kind'] in ('summary', 'unit_complete'):
        raise AgentError('summary_confirmation_required')
    if activity['kind'] == 'choice':
        selected = answer.get('selected')
        if selected not in {item['id'] for item in activity['options']}:
            raise AgentError()
    elif activity['kind'] == 'practice':
        if not isinstance(answer.get('text'), str) or not answer['text'].strip():
            if answer.get('action') != 'skip':
                raise AgentError()
    elif answer.get('action') not in ('continue', 'skip', 'help', 'dispute'):
        raise AgentError()
    return answer
