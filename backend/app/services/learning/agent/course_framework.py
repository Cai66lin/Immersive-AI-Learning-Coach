"""课程框架的确定性展示；推进和等待仍由统一图负责。"""

from copy import deepcopy
import hashlib
import json


def knowledge_outline(course, units):
    documents = {}
    for unit_id, unit in zip(course.get('unit_refs', []), units):
        title = unit['theme']
        module_id = hashlib.sha256(json.dumps([course['id'], title], ensure_ascii=False,
            sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        document = documents.setdefault(module_id, {'module_id': module_id,
            'note_id': 'knowledge-' + module_id, 'title': title, 'chapters': []})
        document['chapters'].append({'unit_id': unit_id, 'title': unit['title'],
            'knowledge_ids': deepcopy(unit['concept_ids']), 'source_ids': deepcopy(unit.get('source_ids', [])),
            'sections': deepcopy(unit.get('concept_titles', []))})
    return list(documents.values())


def framework_projection(course, units):
    if course.get('state_version') != 1:
        return None
    owners = {concept: index for index, unit in enumerate(units)
              for concept in unit.get('concept_ids', [])}
    rows = []
    for index, unit in enumerate(units):
        rows.append({key: deepcopy(unit.get(key, [] if key.endswith('_ids') or key == 'teaching_supplements' else ''))
                     for key in ('title', 'theme', 'objective', 'concept_ids', 'source_ids', 'teaching_supplements')}
                    | {'number': index + 1, 'prerequisite_units': sorted({owners[key] + 1
                       for key in unit.get('prerequisite_concept_ids', []) if key in owners and owners[key] != index})})
    return {'revision': course.get('framework_revision', 0),
            'awaiting_confirmation': course.get('phase') == 'await_framework',
            'units': rows, 'documents': knowledge_outline(course, units), 'source_count': len(course.get('sources', [])),
            'covered_concepts': len(course.get('covered_concepts', [])),
            'coverage_note': '所选来源已完整分批分析；覆盖核对不保证语义绝无遗漏。'}
