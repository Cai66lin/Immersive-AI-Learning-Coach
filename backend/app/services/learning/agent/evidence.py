"""教学证据保留类型和出处，课程笔记覆盖与补课证据分别核对。"""

import asyncio
from copy import deepcopy
import json

from .contracts import AgentError, identity
from .resource_budget import ResourceBudget
from .memory import Memory, applicable
from .knowledge_summary import KnowledgeSummary

MEMORY_TITLES = {'experience': '学情经历', 'method': '个人方法', 'knowledge': '有来源知识', 'inference': '待确认推测'}


class Evidence:
    def __init__(self, archive, services):
        self.archive, self.services = archive, services

    async def register(self, course, rows, operation_id):
        references = []
        for index, item in enumerate(rows):
            if item.get('kind') not in ('web', 'transcript', 'memory'):
                raise AgentError('source_denied')
            policy = course.get('learning_tools') or {}
            capability = 'web' if item['kind'] == 'web' else item['kind']
            if policy.get('enabled') is not True or policy.get(capability) is not True:
                raise AgentError('source_denied')
            content = item.get('content') or item.get('summary')
            if not isinstance(content, str) or not content.strip():
                continue
            row = {**deepcopy(item), 'content': content, 'operation_id': operation_id,
                   'representation': item.get('representation') or
                       ('body' if item.get('content') else 'search_summary')}
            identifier = 'evidence-' + identity([operation_id, index, row])
            existing = await self.archive.get('evidence', identifier)
            if existing is not None and existing != row:
                raise AgentError('artifact_conflict')
            if existing is None:
                await self.archive.put('evidence', identifier, row)
            if identifier not in course.setdefault('evidence_refs', []):
                course['evidence_refs'].append(identifier)
            references.append({'id': identifier, **row})
        return references

    async def read(self, course, identifier, offset=0, length=12000):
        if (identifier not in course.get('evidence_refs', []) or type(offset) is not int
                or type(length) is not int or offset < 0 or not 1 <= length <= 24000):
            raise AgentError('source_denied')
        row = await self.archive.get('evidence', identifier)
        if not row:
            raise AgentError('source_denied')
        if row['kind'] == 'memory' and not await self.services.memory.valid(
                self.archive.store, row['memory_id'], row['memory_revision']):
            raise AgentError('memory_changed')
        return self.page(row, identifier, offset, length)

    @staticmethod
    def page(row, identifier, offset=0, length=12000):
        end = min(len(row['content']), offset + length)
        if offset > end:
            raise AgentError('invalid_input')
        return {**row, 'id': identifier, 'content': row['content'][offset:end],
                'start': offset, 'end': end, 'total_chars': len(row['content']),
                'complete': offset == 0 and end == len(row['content']),
                'next_offset': end if end < len(row['content']) else None}

    async def references(self, course, identifiers, frozen_refs=()):
        note_ids = {source['id'] for source in course['sources']}
        for identifier in identifiers:
            if identifier not in note_ids:
                if identifier in frozen_refs and identifier in course.get('evidence_refs', []):
                    if not await self.archive.get('evidence', identifier):
                        raise AgentError('source_denied')
                else:
                    await self.read(course, identifier, length=1)

    async def refresh_messages(self, messages, context):
        binding = (context or {}).get('review_summary_binding')
        if binding:
            review = await self.archive.get('reviews', binding['review_id'])
            if (binding['course_id'] != self.archive.course_id or not review
                    or review.get('note_bindings') != binding['note_bindings']
                    or not await KnowledgeSummary(self.archive, self.services.memory).bindings_valid(binding['note_bindings'])):
                raise AgentError('memory_context_changed')
        for binding in (context or {}).get('review_memory_bindings', []):
            record = await self.services.memory.get(self.archive.store, binding['id'])
            if (not record or record['status'] != 'ready' or record['revision'] != binding['revision']
                    or not await self.services.memory.summary_valid(self.archive.store, record)
                    or (context or {}).get('memory_policy_allowed') is False
                    or not applicable(record, (context or {}).get('knowledge_environment', {}))):
                raise AgentError('memory_context_changed')
        revoked, versions, bodies = set(), {}, []
        replacements = {}
        async def permitted(row):
            if (context or {}).get('memory_policy_allowed') is False:
                return False
            if not await self.services.memory.valid(self.archive.store, row['memory_id'], row['memory_revision']):
                return False
            if 'knowledge_environment' in (context or {}):
                record = await self.services.memory.get(self.archive.store, row['memory_id'])
                return bool(record and applicable(record, context['knowledge_environment']))
            return True
        for reference in (context or {}).get('memory_evidence_refs', []):
            row = await self.archive.get('evidence', reference)
            if row and row['kind'] == 'memory' and await permitted(row):
                replacements[row['memory_id']] = row['content']
        for reference in (context or {}).get('memory_history_refs', []):
            row = await self.archive.get('evidence', reference)
            if row and row['kind'] == 'memory' and not await permitted(row):
                revoked.add(reference)
                versions.setdefault(row['memory_id'], set()).add(row['memory_revision'])
                if replacements.get(row['memory_id']) != row['content']:
                    bodies.append(row['content'])
        if not revoked:
            return messages
        def clean(value):
            if isinstance(value, dict):
                identifier = value.get('memory_id', value.get('id'))
                revision = value.get('memory_revision', value.get('revision'))
                if (isinstance(value.get('id'), str) and value['id'] in revoked or
                        isinstance(identifier, str) and identifier in versions and
                        (revision is None or revision in versions[identifier])):
                    return {'id': value.get('id'), 'memory_id': value.get('memory_id'), 'status': 'withdrawn'}
                return {key: clean(item) for key, item in value.items()}
            if isinstance(value, list):
                return [clean(item) for item in value]
            return value
        result = deepcopy(messages)
        for message in result:
            content = message.get('content')
            if message['role'] in ('user', 'tool') and isinstance(content, str):
                try:
                    message['content'] = json.dumps(clean(json.loads(content)), ensure_ascii=False,
                        sort_keys=True, separators=(',', ':'))
                except (ValueError, TypeError):
                    pass
            def contains(value):
                if isinstance(value, str):
                    return any(body and body in value for body in bodies)
                if isinstance(value, dict):
                    return any(contains(item) for item in value.values())
                if isinstance(value, list):
                    return any(contains(item) for item in value)
                return False
            if contains(message):
                raise AgentError('memory_context_changed')
        return result

    async def context(self, course, unit, concepts):
        source_ids = set(unit.get('source_ids', []))
        knowledge = [row for row in concepts if row['id'] in
                     set(unit.get('concept_ids', []) + unit.get('prerequisite_concept_ids', []))]
        query = ' '.join([unit.get('title', ''), unit.get('objective', ''),
                          *[row['title'] for row in knowledge]])
        chunks = await asyncio.to_thread(self.services.retrieval.search, course['sources'], query,
            list(source_ids) or [source['id'] for source in course['sources']])
        policy = course.get('learning_tools') or {}
        memories = await self.services.memory.search(self.archive.store, query,
            version=course.get('knowledge_environment')) if policy.get('memory') is True else []
        memory_rows = await self.register(course, [{'kind': 'memory', 'content': row['body'],
            'title': MEMORY_TITLES[row['kind']], 'memory_id': row['id'], 'memory_revision': row['revision'],
            'version': row.get('version'), 'sources': row.get('sources', []),
            'scope': row.get('scope'),
            'saved_evidence': row['evidence']} for row in memories],
            identity(['teaching_memory', course['id'], unit, [(r['id'], r['revision']) for r in memories]]))
        course['active_memory_refs'] = [row['id'] for row in memory_rows]
        return {'knowledge': knowledge, 'course_fragments': chunks, 'memories': memory_rows,
                'environment': course.get('knowledge_environment', {})}

    async def projection(self, course):
        tasks = []
        for source in course['sources']:
            check = await self.archive.get('transcript_checks', source['id'])
            if check:
                tasks.append({'source_id': source['id'], 'title': source['title'],
                    'status': check['status'], 'reason': check.get('reason')})
        related, seen = [], set()
        if course.get('learning_tools', {}).get('memory'):
            for reference in course.get('active_memory_refs', []):
                evidence = await self.archive.get('evidence', reference)
                if not evidence or evidence.get('kind') != 'memory' or evidence['memory_id'] in seen:
                    continue
                record = await Memory.get(self.archive.store, evidence['memory_id'])
                if (not record or record['status'] != 'ready' or record['revision'] != evidence['memory_revision']
                        or not applicable(record, course.get('knowledge_environment', {}))):
                    continue
                seen.add(record['id'])
                progress = await KnowledgeSummary(self.archive).progress(record['knowledge_key']) if record.get('knowledge_key') else {}
                if record.get('origin_course_id') == course['id']:
                    if any(row.get('attempt_id') in course.get('unit_attempt_refs', []) for row in record.get('evidence', [])):
                        continue
                    index = course.get('unit_index', 0)
                    if 0 <= index < len(course.get('unit_refs', [])):
                        unit = await self.archive.get('units', course['unit_refs'][index])
                        if progress.get('knowledge_id') in unit.get('concept_ids', []):
                            continue
                related.append({'id': record['id'], 'title': progress.get('title') or record['body'].split('\n')[0][:100],
                                'emphasized': bool(progress.get('emphasized'))})
        return {'evidence': await self.public(course), 'source_tasks': tasks, 'related_memories': related,
                'resource_budget': await ResourceBudget(self.archive, course).status(),
                **await KnowledgeSummary(self.archive, self.services.memory).projection(course)}

    async def public(self, course):
        result = []
        for identifier in course.get('evidence_refs', []):
            row = await self.archive.get('evidence', identifier)
            if row:
                valid = row['kind'] != 'memory' or await self.services.memory.valid(
                    self.archive.store, row['memory_id'], row['memory_revision'])
                result.append({'id': identifier, 'kind': row['kind'], 'title': row.get('title', ''),
                    'url': row.get('url'), 'version': row.get('version'),
                    'scope': row.get('scope'),
                    'representation': row['representation'], 'available': valid})
        return result
