"""模型专用输入投影；来源字节与后台身份保持，资源短标记可精确还原。"""

from copy import deepcopy
import hashlib
import json
from os.path import commonprefix
import re

from .contracts import AgentError, canonical, identity


FORMAT = 'learning-input-v2'
RESOURCE = re.compile(r'bnr:[0-9a-f]{16,64}')


def title_prefix(sources):
    titles = [item.get('title', '') for item in sources]
    prefix = commonprefix(titles) if len(titles) > 1 and all(isinstance(item, str) for item in titles) else ''
    return prefix if len(prefix) >= 16 and all(item != prefix for item in titles) else ''


def _destinations(text):
    """保守识别代码外的Markdown配图；未识别语法原样保留。"""
    offset, fence = 0, None
    references = set()
    definitions = []
    for line in text.splitlines(keepends=True):
        mark = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if mark:
            token = mark.group(1)
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
            offset += len(line)
            continue
        if fence is not None:
            offset += len(line)
            continue
        # 内联代码保持原始地址；配图语法仅在可确认的完整目标上替换。
        inline = [(m.start(), m.end()) for m in re.finditer(r'(`+)(?:(?!\1).)*?\1', line)]
        for match in re.finditer(r'(?<!\\)!\[((?:\\.|[^\]\\])*)\](?:\((<?)([^\s<>]+?)(>?)\)|\[([^\]]*)\])', line):
            if any(start <= match.start() < end for start, end in inline):
                continue
            if match.group(5) is not None:
                references.add((match.group(5) or match.group(1)).strip().casefold())
            else:
                target = match.group(3)
                if '(' not in target and ')' not in target:
                    yield offset + match.start(3), offset + match.end(3), target
        definition = re.match(r'^ {0,3}\[([^\]]+)\]:\s*<?([^\s>]+)>?', line)
        if definition:
            definitions.append((definition.group(1).strip().casefold(), offset + definition.start(2),
                                offset + definition.end(2), definition.group(2)))
        offset += len(line)
    for label, start, end, target in definitions:
        if label in references:
            yield start, end, target


def project_text(text, resources, reserved=()):
    if not isinstance(text, str):
        return text
    changes = []
    for start, end, target in _destinations(text):
        if len(target) < 40 or RESOURCE.fullmatch(target):
            continue
        digest = hashlib.sha256(target.encode('utf-8')).hexdigest()
        alias = None
        for width in (16, 32, 64):
            candidate = 'bnr:' + digest[:width]
            if resources.get(candidate, target) == target and candidate not in text and candidate not in reserved:
                alias = candidate
                break
        if alias is None:
            raise AgentError('resource_projection_conflict')
        resources[alias] = target
        changes.append((start, end, alias))
    for start, end, alias in sorted(changes, reverse=True):
        text = text[:start] + alias + text[end:]
    return text


def _project(value, resources, reserved=()):
    if isinstance(value, str):
        return project_text(value, resources, reserved)
    if isinstance(value, list):
        return [_project(item, resources, reserved) for item in value]
    if isinstance(value, dict):
        return {key: _project(item, resources, reserved) for key, item in value.items()}
    return deepcopy(value)


def restore(value, context):
    resources = (context or {}).get('resources', {})
    if isinstance(value, str):
        def expand(match):
            if match.group() in (context or {}).get('literal_markers', []):
                return match.group()
            if match.group() not in resources:
                raise AgentError('resource_projection_unknown')
            return resources[match.group()]
        return RESOURCE.sub(expand, value)
    if isinstance(value, list):
        return [restore(item, context) for item in value]
    if isinstance(value, dict):
        return {key: restore(item, context) for key, item in value.items()}
    return deepcopy(value)


def tool_result(value, context):
    if isinstance(value, dict) and isinstance(value.get('evidence'), list):
        from .evidence import Evidence
        value = {**value, 'evidence': [Evidence.page(row, row['id'])
            if row.get('kind') == 'web' and isinstance(row.get('content'), str) and len(row['content']) > 12000
            else row for row in value['evidence']]}
    _remember_literals(value, context)
    return _project(value, context.setdefault('resources', {}), context['literal_markers'])


def _remember_literals(value, context):
    markers = set()
    def visit(item):
        if isinstance(item, str):
            markers.update(RESOURCE.findall(item))
        elif isinstance(item, list):
            for child in item:
                visit(child)
        elif isinstance(item, dict):
            for child in item.values():
                visit(child)
    visit(value)
    if markers & context.get('resources', {}).keys():
        raise AgentError('resource_projection_conflict')
    context['literal_markers'] = sorted(set(context.get('literal_markers', [])) | markers)


def messages(system, operation, payload, budget=None, history=None, previous_context=None):
    context = {'format': FORMAT, 'resources': deepcopy((previous_context or {}).get('resources', {})),
               'literal_markers': deepcopy((previous_context or {}).get('literal_markers', []))}
    _remember_literals(payload, context)
    resources = context['resources']
    reserved = context['literal_markers']
    result = deepcopy(history) if history else [{'role': 'system', 'content': system}]
    dynamic = {'operation': operation}
    if budget is not None:
        dynamic.update(remaining_input_tokens_estimate=budget, capacity_is_estimated=True)
    goal = _project(payload.get('goal', {}), resources, reserved)
    if operation == 'analyse':
        sections = payload.get('sections', [])
        if len(sections) != 1:
            raise AgentError('analysis_section_scope')
        section = sections[0]
        visible = {key: deepcopy(section[key]) for key in ('section_id', 'title', 'line_start', 'start', 'end') if key in section}
        prefix = payload.get('source_title_prefix', '')
        shared = {'goal': goal}
        if prefix and visible.get('title', '').startswith(prefix):
            shared['title_prefix'] = prefix
            visible['title'] = visible['title'][len(prefix):]
        result.append({'role': 'user', 'content': canonical({'operation': operation, 'payload': shared})})
        result.append({'role': 'user', 'content': canonical({'payload': {'sections': [visible]}})})
        result.append({'role': 'user', 'content': '原文片段 ' + section['section_id'] + '：\n' + project_text(section['text'], resources, reserved)})
        dynamic.update(analysis_progress={'section_id': section['section_id'],
            'remaining_cursor': section.get('remaining_cursor', '')},
            instruction='完整分析本次原文片段，沿续页位置继续，完整后标complete；引用使用本次section_id和原文资源标记。')
    elif operation == 'route':
        all_concepts = payload.get('knowledge_index', payload.get('known_concepts', []))
        index = [{key: deepcopy(item[key]) for key in ('id', 'title', 'prerequisites') if key in item}
                 for item in all_concepts]
        result.append({'role': 'user', 'content': canonical({'operation': operation,
            'payload': {'goal': goal, 'known_concepts': _project(index, resources, reserved)}})})
        dynamic['payload'] = {'concepts': _project([{key: item[key] for key in ('id', 'explanation') if key in item}
            for item in payload.get('concepts', [])], resources, reserved),
            'covered_concept_ids': deepcopy(payload.get('covered_concept_ids', []))}
        for key in ('framework_adjustment', 'previous_framework'):
            if key in payload:
                dynamic['payload'][key] = _project(payload[key], resources, reserved)
    elif operation == 'teach':
        unit = payload.get('unit', {})
        signature = identity([payload.get('goal', {}), unit])
        context['unit_signature'] = signature
        already_present = (previous_context or {}).get('unit_signature') == signature
        if not already_present:
            result.append({'role': 'user', 'content': canonical({'operation': operation,
                'payload': {'goal': goal, 'unit': _project(unit, resources, reserved),
                            'recent_attempts': _project(payload.get('recent_attempts', []), resources, reserved)}})})
        dynamic['payload'] = {key: deepcopy(payload[key]) for key in
            ('unit_activity_count', 'consecutive_obstacles', 'last_attempt_id') if key in payload}
        if 'knowledge_notes' in payload:
            context['knowledge_notes_signature'] = identity(payload['knowledge_notes'])
            if context['knowledge_notes_signature'] != (previous_context or {}).get('knowledge_notes_signature'):
                result.append({'role': 'user', 'content': canonical({'knowledge_notes':
                    _project(payload['knowledge_notes'], resources, reserved)})})
        if payload.get('knowledge_verification'):
            dynamic['payload']['knowledge_verification'] = payload['knowledge_verification']
        evidence = payload.get('teaching_evidence')
        if evidence is not None:
            for key in ('knowledge', 'course_fragments', 'memories', 'environment'):
                if key == 'environment' and not evidence.get(key):
                    continue
                rows = evidence.get(key, [])
                signature_key = key + '_signature'
                context[signature_key] = identity(rows)
                if (previous_context or {}).get(signature_key) != context[signature_key]:
                    result.append({'role': 'user', 'content': canonical({'teaching_evidence': {
                        key: _project(rows, resources, reserved)}})})
            context['memory_evidence_refs'] = [row['id'] for row in evidence.get('memories', [])]
            context['memory_history_refs'] = list(dict.fromkeys(
                (previous_context or {}).get('memory_history_refs', []) + context['memory_evidence_refs']))
        if payload.get('review_round'):
            context['review_memory_bindings'] = deepcopy(payload['review'].get('memory_bindings', []))
            if payload['review'].get('summary_revision'):
                context['review_summary_binding'] = {key: payload['review'][key]
                    for key in ('course_id', 'review_id', 'note_bindings')}
            dynamic['payload'].update(review_round=True, review=payload['review'],
                                      review_attempt=payload['review_attempt'])
    else:
        raise AgentError('request_format_unsupported')
    result.append({'role': 'user', 'content': canonical(dynamic)})
    return result, context
