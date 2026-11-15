"""课程整理意图保存在Store；已确认Markdown正文只由统一笔记仓库发布。"""

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta

from bilinote_runtime.note_repository.contracts import RepositoryError
from bilinote_runtime.note_repository.knowledge_markdown import structure, markdown_targets, note_link
from .archive import utc
from .contracts import AgentError, identity, text
from .course_framework import knowledge_outline
from .memory import Memory, NAMESPACE, applicable


INTERVALS = (1, 3, 7, 21)
ASSESSMENT_FIELDS = ('misconception', 'correct_rule', 'condition')


def learning_time(value=None):
    # shortcut: 单机使用本机学习日期；远程多时区部署时改为课程冻结时区。
    return value or datetime.now().astimezone()


def evaluate(previous, attempt_id, outcome, *, independent=True, at=None):
    """同次作答只结算一次；跨日独立应用才累计错点的后续正确证据。"""
    if outcome not in ('correct', 'incorrect') or not isinstance(attempt_id, str) or not attempt_id:
        raise AgentError('invalid_input')
    result = deepcopy(previous or {})
    signature = identity([outcome, independent])
    seen = result.setdefault('evaluations', {})
    if attempt_id in seen:
        if seen[attempt_id] != signature:
            raise AgentError('operation_conflict')
        return result
    now = learning_time(at)
    day = now.date().isoformat()
    seen[attempt_id] = signature
    if outcome == 'incorrect':
        result.update(emphasized=True, error_day=day, correct_days=[], interval_days=1,
                      due_at=(now + timedelta(days=1)).isoformat(), last_day=day)
    elif independent:
        if day <= result.get('error_day', '') or day < result.get('last_day', ''):
            return result
        days = result.setdefault('correct_days', [])
        if day != result.get('error_day') and day not in days:
            days.append(day)
        if result.get('emphasized') and len(days) >= 2:
            result['emphasized'] = False
        if result.get('last_day') != day:
            current = result.get('interval_days')
            interval = (next((item for item in INTERVALS if item > current), INTERVALS[-1])
                        if current is not None else 3)
            result.update(interval_days=interval, due_at=(now + timedelta(days=interval)).isoformat(), last_day=day)
    return result


class KnowledgeSummary:
    def __init__(self, archive, memory=None, notes=None):
        self.archive, self.memory = archive, memory
        self.notes = notes or getattr(memory, 'notes', None)

    @staticmethod
    def key(course, concept_id):
        return identity([course['id'], concept_id, course.get('knowledge_environment', {})])

    async def progress(self, key):
        value = await self.archive.store.aget((*NAMESPACE, 'learning'), key)
        return deepcopy(value.value) if value else {}

    async def save_progress(self, key, value):
        await Memory.put(self.archive.store, 'learning', key, value)

    @staticmethod
    def unit_id(course):
        index, references = course.get('unit_index', 0), course.get('unit_refs', [])
        if type(index) is not int or not 0 <= index < len(references):
            raise AgentError('source_denied')
        return references[index]

    async def note_call(self, name, *arguments):
        if self.notes is None or not callable(getattr(self.notes, name, None)):
            raise AgentError('knowledge_repository_unavailable')
        return await asyncio.to_thread(getattr(self.notes, name), *arguments)

    async def outline(self, course):
        layout = await self.archive.get('knowledge-layout', 'current')
        if layout:
            return layout['documents']
        units = [await self.archive.get('units', key) for key in course.get('unit_refs', [])]
        return knowledge_outline(course, units)

    async def pending(self, course):
        result = []
        for document in await self.outline(course):
            row = await self.archive.get('knowledge-proposals', document['module_id'])
            if row and row['status'] == 'pending':
                result.append(row)
        return result

    async def disputes(self):
        return (await self.archive.get('knowledge-disputes', 'current', {'items': []}))['items']

    @staticmethod
    def blocked_modules(documents, issues):
        blocked = set()
        owners = {row['note_id']: row['module_id'] for row in documents}
        for row in documents:
            keys = {binding['knowledge_id'] for binding in row['bindings']}
            for issue in issues:
                if not keys.intersection(issue['knowledge_ids']) or issue['status'] == 'confirmed':
                    continue
                verified = (issue['status'] == 'awaiting_confirmation' and row.get('provenance')
                    and row['provenance'][-1]['response_ref'] == issue.get('response_ref')
                    and set(issue.get('verified_sources', [])) <= set(row['source_refs']))
                if not verified:
                    blocked.add(row['module_id'])
        previous = None
        while previous != blocked:
            previous = set(blocked)
            for row in documents:
                if any(owners.get(link['note_id']) in blocked for link in row['structure']['links']):
                    blocked.add(row['module_id'])
        return sorted(blocked)

    async def reference_targets(self, course, published):
        available = {row['note_id']: row for row in published}
        if self.memory and course.get('learning_tools', {}).get('memory'):
            for key in course.get('active_memory_refs', []):
                evidence = await self.archive.get('evidence', key, {})
                if evidence.get('kind') != 'memory':
                    continue
                record = await Memory.get(self.archive.store, evidence['memory_id'])
                reference = (record or {}).get('summary_ref')
                if (reference and applicable(record, course.get('knowledge_environment', {}))
                        and await self.memory.valid(self.archive.store, evidence['memory_id'], evidence['memory_revision'])):
                    note = await self.note_call('knowledge_note', reference['note_id'])
                    if note['revision_id'] != reference['revision']:
                        raise AgentError('knowledge_reference_changed')
                    available[note['note_id']] = note
        return [{'note_id': key, 'anchors': row['structure']['anchors']} for key, row in sorted(available.items())]

    @staticmethod
    def reference_issues(documents, targets):
        available = {row['note_id']: set(row['anchors']) for row in targets}
        available.update({row['note_id']: set(structure(row['markdown'])['anchors']) for row in documents})
        issues = []
        for row in documents:
            for link in markdown_targets(row['markdown']):
                if link['image'] or not link['target'].startswith('bilinote://'):
                    continue
                target = note_link(link['target'])
                anchors = available.get(target['note_id'])
                if anchors is None or target['anchor'] not in anchors:
                    issues.append({'module_id': row['module_id'], **target, 'line': link['line'] + 1,
                        'type': 'knowledge_target_missing' if anchors is None else 'knowledge_anchor_missing'})
        return issues

    async def check_references(self, course, rows, published=None):
        published = published if published is not None else await self.note_call('knowledge_notes', course['id'])
        targets = await self.reference_targets(course, published)
        pending = {row['module_id']: row for row in await self.pending(course)}
        pending.update({row['module_id']: row for row in rows})
        issues = self.reference_issues(list(pending.values()), targets)
        issues = [row for row in issues if row['module_id'] in {item['module_id'] for item in rows}]
        if issues:
            raise AgentError('invalid_output', details=[{'path': ['documents', row['module_id'], 'markdown'],
                'line': row['line'], 'type': row['type'], 'actual': row['note_id'] + '#' + row['anchor'],
                'expected': '引用目标须有已确认或同批提交的正文及实际锚点。',
                'instruction': '修正当前MD中的引用；未来目录可保留为普通阅读规划，勿为补链接编写未学单元。'} for row in issues])

    async def preview(self, course, unit=None, concepts=()):
        documents = await self.note_call('knowledge_notes', course['id'])
        proposals = await self.pending(course)
        references, index = course.get('unit_refs', []), course.get('unit_index', 0)
        result = {'course_id': course['id'], 'unit_id': references[index] if type(index) is int and 0 <= index < len(references) else None, 'documents': proposals,
                  'published': documents, 'outline': await self.outline(course),
                  'sources': deepcopy(course.get('sources', [])),
                  'disputes': await self.disputes()}
        result['reference_targets'] = await self.reference_targets(course, documents)
        result['reference_issues'] = self.reference_issues(proposals, result['reference_targets'])
        result['blocked_modules'] = self.blocked_modules(proposals, result['disputes'])
        result['revision'] = identity(result)
        recoveries, offset = [], 0
        while True:
            page = await self.archive.store.asearch(self.archive.namespace('knowledge-review-intents'), limit=100, offset=offset)
            recoveries.extend(item.value['command'] for item in page if item.value['status'] == 'pending')
            if len(page) < 100:
                break
            offset += len(page)
        if len(recoveries) > 1:
            raise AgentError('summary_save_pending')
        result['recovery'] = recoveries[0] if recoveries else None
        edits, offset = [], 0
        while True:
            page = await self.archive.store.asearch(self.archive.namespace('knowledge-proposal-edits'), limit=100, offset=offset)
            edits.extend({'module_id': item.value['module_id'], 'command': deepcopy(item.value['command'])}
                         for item in page if item.value['status'] == 'pending')
            if len(page) < 100:
                break
            offset += len(page)
        result['edit_recoveries'] = edits
        result['tasks'] = [{**{name: value.get(name) for name in ('id', 'unit_id', 'title', 'status')},
                            'active': course.get('active_note_task') == value.get('id'),
                            'repairable': value.get('status') == 'proposed' and any(
                                row.get('provenance', []) and row['provenance'][-1]['response_ref'] == value.get('proposal_reference')
                                for row in proposals)}
                          for value in [await self.archive.get('note-tasks', key, {}) for key in course.get('note_task_refs', [])]]
        result['feedback_draft'] = await self.archive.get('knowledge-feedback-drafts', 'current')
        pending_feedback, offset = [], 0
        while True:
            page = await self.archive.store.asearch(self.archive.namespace('knowledge-feedback-edits'), limit=100, offset=offset)
            pending_feedback.extend(row.value['command'] for row in page if row.value['status'] == 'pending')
            if len(page) < 100:
                break
            offset += len(page)
        if len(pending_feedback) > 1:
            raise AgentError('summary_save_pending')
        result['feedback_recovery'] = pending_feedback[0] if pending_feedback else None
        return result

    async def save_feedback(self, course, command):
        if set(command) != {'operation_id', 'proposal_revision', 'previous_operation', 'text'} or not isinstance(command['text'], str):
            raise AgentError('invalid_input')
        operation = text(command['operation_id'], 'invalid_input')
        old = await self.archive.get('knowledge-feedback-edits', operation)
        if old:
            if old['command'] != command:
                raise AgentError('operation_conflict')
            if old['status'] == 'complete':
                return old['result']
        prior = await self.archive.get('knowledge-feedback-drafts', 'current')
        if prior and prior.get('operation_id') == operation:
            value = prior
        else:
            view = await self.preview(course)
            recovery = view.get('feedback_recovery')
            if recovery and recovery['operation_id'] != operation:
                raise AgentError('summary_save_pending')
            if ((prior or {}).get('operation_id') != command['previous_operation']
                    or view['revision'] != command['proposal_revision']):
                raise AgentError('stale_summary')
            value = {**deepcopy(command), 'status': 'draft'}
        await self.archive.put('knowledge-feedback-edits', operation, {'command': deepcopy(command), 'status': 'pending'})
        await self.archive.put('knowledge-feedback-drafts', 'current', value)
        result = {'saved': True, 'operation_id': operation}
        await self.archive.put('knowledge-feedback-edits', operation, {'command': deepcopy(command), 'status': 'complete', 'result': result})
        return result

    async def context(self, course):
        result = await self.preview(course)
        if result['published']:
            bindings = await self.note_call('repository_sources', course['sources'])
            if set(bindings) != {row['id'] for row in course['sources']}:
                raise AgentError('knowledge_reference_changed')
            for document in result['published']:
                references = []
                for source in document['sources']:
                    matched = [key for key, binding in bindings.items() if binding == source]
                    if len(matched) != 1:
                        raise AgentError('knowledge_reference_changed')
                    references.append(matched[0])
                for evidence in document.get('evidence', []):
                    key = evidence.get('id')
                    if key in bindings:
                        if evidence != {'id': key} or bindings[key] not in document['sources']:
                            raise AgentError('knowledge_reference_changed')
                    else:
                        saved = await self.archive.get('evidence', key) if key in course.get('evidence_refs', []) else None
                        if saved is None or {**saved, 'id': key} != evidence:
                            raise AgentError('knowledge_reference_changed')
                    references.append(key)
                if not references:
                    raise AgentError('knowledge_reference_changed')
                # 仓库来源身份与教学引用ID在上下文边界衔接，不改权威正文或来源记录。
                document['source_refs'] = list(dict.fromkeys(references))
        errors = []
        for key in course.get('unit_refs', []):
            unit = await self.archive.get('units', key)
            for concept in unit.get('concept_ids', []):
                progress = await self.progress(self.key(course, concept))
                errors.extend({'knowledge_id': concept, **row} for row in progress.get('actual_errors', []))
        result['actual_errors'] = errors
        return result

    async def draft(self, course, unit, concepts, rows, reference, disputes=()):
        if not isinstance(rows, list) or not isinstance(disputes, (list, tuple)):
            raise AgentError('invalid_output')
        previous = await self.archive.get('knowledge-proposal-operations', reference)
        fingerprint = identity([rows, disputes])
        if previous:
            if previous['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            prepared, issues = previous['documents'], previous['disputes']
            held = previous.get('held_documents', [])
        else:
            current = {row['note_id']: row for row in await self.note_call('knowledge_notes', course['id'])}
            outline = {row['module_id']: row for row in await self.outline(course)}
            human_knowledge = {binding['knowledge_id'] for proposal in await self.pending(course) if proposal.get('human_edited')
                               for binding in proposal['bindings']}
            source_ids = {row['id'] for row in course.get('sources', [])} | set(course.get('evidence_refs', []))
            old_issues = await self.disputes()
            verifying = course.get('knowledge_verification')
            known = set(unit.get('concept_ids', []))
            for row in [*current.values(), *await self.pending(course)]:
                known.update(binding['knowledge_id'] for binding in row.get('bindings', []))
            issues = []
            for index, issue in enumerate(disputes):
                if (not isinstance(issue, dict) or set(issue) != {'id', 'question', 'basis', 'knowledge_ids', 'source_refs'}
                        or not isinstance(issue['knowledge_ids'], list) or not isinstance(issue['source_refs'], list)
                        or set(issue['source_refs']) - source_ids):
                    raise AgentError('invalid_output')
                for field in ('id', 'question', 'basis'):
                    text(issue[field])
                if not issue['knowledge_ids'] or set(issue['knowledge_ids']) - known:
                    raise AgentError('invalid_output', details=[{'path': ['disputes', index, 'knowledge_ids'],
                        'type': 'knowledge_scope_invalid', 'expected': '疑点关联当前单元或已有正文中的合法知识身份。'}])
                issues.append({**deepcopy(issue), 'unit_id': self.unit_id(course), 'status': 'awaiting_choice'})
            prepared, seen = [], set()
            for row in rows:
                required = {'module_id', 'note_id', 'expected_head', 'expected_proposal', 'markdown',
                            'bindings', 'source_refs', 'changes', 'examples', 'personal_errors'}
                if not isinstance(row, dict) or set(row) != required or row['module_id'] in seen:
                    raise AgentError('invalid_output')
                seen.add(row['module_id'])
                plan = outline.get(row['module_id'])
                if not plan or row['note_id'] != plan['note_id']:
                    raise AgentError('source_denied')
                old = current.get(row['note_id'])
                if row['expected_head'] != (old['revision_id'] if old else None):
                    raise AgentError('stale_summary')
                prior = await self.archive.get('knowledge-proposals', row['module_id'])
                if row['expected_proposal'] != (prior['revision'] if prior and prior['status'] == 'pending' else None):
                    raise AgentError('stale_summary')
                try:
                    parsed = structure(row['markdown'])
                except RepositoryError as error:
                    raise AgentError(error.code, details=error.details) from None
                if (not isinstance(row['source_refs'], list) or not row['source_refs']
                        or set(row['source_refs']) - source_ids
                        or not isinstance(row['changes'], list) or any(not isinstance(item, str) for item in row['changes'])
                        or not isinstance(row['examples'], list) or not isinstance(row['personal_errors'], list)):
                    raise AgentError('source_denied')
                allowed = set(unit.get('concept_ids', []))
                allowed.update(item['knowledge_id'] for item in (old or {}).get('bindings', []))
                allowed.update(item['knowledge_id'] for item in (prior or {}).get('bindings', []))
                allowed.update(binding['knowledge_id'] for note in current.values() for binding in note.get('bindings', []))
                for pending in await self.pending(course):
                    allowed.update(binding['knowledge_id'] for binding in pending.get('bindings', []))
                bindings, bound = row['bindings'], set()
                if not isinstance(bindings, list) or not bindings and not parsed['links']:
                    raise AgentError('invalid_output')
                for binding in bindings:
                    if (not isinstance(binding, dict) or set(binding) != {'knowledge_id', 'anchor'}
                            or binding['knowledge_id'] not in allowed or binding['knowledge_id'] in bound
                            or binding['anchor'] not in parsed['anchors']):
                        raise AgentError('source_denied')
                    bound.add(binding['knowledge_id'])
                for error in row['personal_errors']:
                    if not isinstance(error, dict) or set(error) != {'knowledge_id', 'attempt_id'} or error['knowledge_id'] not in bound:
                        raise AgentError('assessment_required')
                    progress = await self.progress(self.key(course, error['knowledge_id']))
                    if error['attempt_id'] not in {item['attempt_id'] for item in progress.get('actual_errors', [])}:
                        raise AgentError('assessment_required')
                for example in row['examples']:
                    if (not isinstance(example, dict) or set(example) != {'anchor', 'goal', 'source_refs'}
                            or example['anchor'] not in parsed['anchors'] or not isinstance(example['source_refs'], list)
                            or set(example['source_refs']) - source_ids):
                        raise AgentError('source_denied')
                    text(example['goal'])
                value = {**deepcopy(row), 'status': 'pending', 'structure': parsed,
                         'human_edited': bool((prior or {}).get('human_edited') or
                             any(binding['knowledge_id'] in human_knowledge for binding in bindings)),
                         'base_markdown': old['markdown'] if old else '',
                         'base_structure': old['structure'] if old else {'headings': []},
                         'unit_ids': list(dict.fromkeys([*((prior or {}).get('unit_ids', [])), self.unit_id(course)])),
                         'provenance': [*((prior or {}).get('provenance', [])), {'unit_id': self.unit_id(course), 'response_ref': reference}],
                         'prior_proposal': prior['revision'] if prior else None}
                value['revision'] = identity(value)
                prepared.append(value)
            if verifying:
                references = {key for row in prepared for key in row['source_refs']}
                checked = []
                for key in references:
                    evidence = await self.archive.get('evidence', key)
                    if evidence and evidence['kind'] == 'web' and evidence.get('representation') == 'body':
                        checked.append(key)
                if not checked or not prepared:
                    error = AgentError('teaching_evidence_required')
                    error.model_feedback = {
                        'path': ['file_sources'],
                        'actual': '缺少待审修订正文。' if not prepared else '待审正文未引用已保存的web/body原始证据。',
                        'expected': '核对本人选定疑点，提交修订正文并在file_sources及references引用实际原始正文证据。',
                        'instruction': '保留草稿及疑点；已有本疑点正文可read_source复用，缺失时先用search_web／fetch_web取证，再引用实际返回的证据ID；勿只改收尾文字重试。',
                        'executed': False, 'proposal_saved': False, 'working_draft_preserved': True}
                    raise error
                issues.append({**verifying['issue'], 'status': 'awaiting_confirmation',
                    'verified_sources': checked, 'response_ref': reference})
            active_issues = [row for row in old_issues if row['id'] not in {item['id'] for item in issues}] + issues
            candidates = {row['module_id']: row for row in await self.pending(course)}
            candidates.update({row['module_id']: row for row in prepared})
            blocked = set(self.blocked_modules(list(candidates.values()), active_issues))
            held = [row for row in prepared if row['module_id'] in blocked]
            prepared = [row for row in prepared if row['module_id'] not in blocked]
            if not prepared and not issues and not held:
                raise AgentError('invalid_output')
            await self.check_references(course, prepared, list(current.values()))
            await self.archive.put('knowledge-proposal-operations', reference,
                {'fingerprint': fingerprint, 'documents': prepared, 'held_documents': held,
                 'disputes': issues, 'status': 'pending'})
        # 先保存疑点，崩溃恢复期间相关旧稿也须保持发布隔离。
        if issues:
            old_issues = await self.disputes()
            remaining = [row for row in old_issues if row['id'] not in {item['id'] for item in issues}]
            await self.archive.put('knowledge-disputes', 'current', {'items': [*remaining, *issues]})
        for row in prepared:
            if row.get('prior_proposal'):
                prior = await self.archive.get('knowledge-proposals', row['module_id'])
                if prior and prior['revision'] == row['prior_proposal']:
                    await self.archive.put('knowledge-proposal-history', prior['revision'], prior)
            await self.archive.put('knowledge-proposals', row['module_id'], row)
        await self.archive.put('knowledge-proposal-operations', reference,
            {'fingerprint': fingerprint, 'documents': prepared, 'held_documents': held,
             'disputes': issues, 'status': 'complete'})
        return await self.preview(course)

    async def save_reading_draft(self, course, module_id, command):
        operation = text(command.get('operation_id'), 'invalid_input')
        saved = await self.archive.get('knowledge-proposal-edits', operation)
        fingerprint = identity([module_id, command])
        if saved:
            if saved['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            if saved['status'] == 'complete':
                return saved['result']
            value = saved['value']
            current = await self.archive.get('knowledge-proposals', module_id)
            if current and current['revision'] not in (value['revision'], value['prior_proposal']):
                raise AgentError('stale_summary')
            await self.archive.put('knowledge-proposal-history', saved['prior']['revision'], saved['prior'])
            await self.archive.put('knowledge-proposals', module_id, value)
            result = {'saved': True, 'revision': value['revision']}
            await self.archive.put('knowledge-proposal-edits', operation, {**saved, 'status': 'complete', 'result': result})
            return result
        prior = await self.archive.get('knowledge-proposals', module_id)
        if not prior or prior['status'] != 'pending' or prior['revision'] != command.get('expected_revision'):
            raise AgentError('stale_summary')
        text(command.get('markdown'), 'invalid_input')
        try:
            parsed = structure(command['markdown'])
        except RepositoryError as error:
            raise AgentError(error.code, details=error.details) from None
        if any(row['anchor'] not in parsed['anchors'] for row in prior['bindings']):
            raise AgentError('knowledge_reference_changed')
        value = {**prior, 'markdown': command['markdown'], 'structure': parsed,
                 'human_edited': True, 'prior_proposal': prior['revision']}
        if 'note_head' in command:
            current = await self.note_call('knowledge_note', prior['note_id'])
            if current['revision_id'] != command['note_head']:
                raise AgentError('stale_summary')
            value.update(expected_head=current['revision_id'], base_markdown=current['markdown'],
                         base_structure=current['structure'])
        value['revision'] = identity(value)
        intent = {'fingerprint': fingerprint, 'status': 'pending', 'value': value, 'prior': prior,
                  'command': deepcopy(command), 'module_id': module_id}
        await self.archive.put('knowledge-proposal-edits', operation, intent)
        await self.archive.put('knowledge-proposal-history', prior['revision'], prior)
        await self.archive.put('knowledge-proposals', module_id, value)
        result = {'saved': True, 'revision': value['revision']}
        await self.archive.put('knowledge-proposal-edits', operation, {**intent, 'status': 'complete', 'result': result})
        return result

    async def decide_dispute(self, course, command):
        issues = await self.disputes()
        issue = next((row for row in issues if row['id'] == command.get('dispute_id')), None)
        if not issue or command.get('decision') not in ('verify', 'omit', 'later'):
            raise AgentError('invalid_input')
        if command['decision'] == 'verify' and not course.get('learning_tools', {}).get('web'):
            raise AgentError('resource_authorization_required')
        issue.update(status='verification_requested' if command['decision'] == 'verify' else command['decision'],
                     decision_at=utc())
        await self.archive.put('knowledge-disputes', 'current', {'items': issues})
        return deepcopy(issue)

    async def listing(self, course):
        return {'outline': await self.outline(course), 'items': await self.note_call('knowledge_notes', course['id']),
                'pending': await self.pending(course)}

    async def reading(self, course, module_id, revision=None):
        module = next((row for row in await self.outline(course) if row['module_id'] == module_id), None)
        if not module:
            raise AgentError('source_denied')
        note = await self.note_call('knowledge_note', module['note_id'])
        if revision is not None and note['revision_id'] != revision:
            raise AgentError('knowledge_reference_changed')
        return note

    @staticmethod
    def fragment(document, anchor):
        rows = document['structure']['headings']
        selected = next((row for row in rows if row['anchor'] == anchor), None)
        if selected is None:
            raise AgentError('knowledge_reference_changed')
        depth = len(selected['number'].split('.'))
        end = next((row['line'] for row in rows if row['line'] > selected['line'] and
                    (not row['number'] or len(row['number'].split('.')) <= depth)), None)
        return '\n'.join(document['markdown'].splitlines()[selected['line']:end])

    async def bindings_valid(self, bindings):
        for binding in bindings:
            note = await self.note_call('knowledge_note', binding['note_id'])
            if note['revision_id'] != binding['revision_id'] or binding['anchor'] not in note['structure']['anchors']:
                return False
        return True

    async def confirm(self, course, unit, concepts, command, *, independent=False):
        request_id = text(command.get('request_id'), 'invalid_input')
        prior = await self.archive.get('knowledge-confirmation-operations', request_id)
        if prior and prior['status'] == 'complete':
            return prior['result']
        receipt_id = text(command.get('receipt_id'), 'invalid_input')
        receipt = await self.note_call('knowledge_receipt', course['id'], receipt_id)
        if not receipt or receipt.get('saved') is not True or receipt.get('course_id') != course['id']:
            raise AgentError('summary_save_pending')
        context = receipt.get('context') or {}
        if context.get('proposal_revision') != command.get('proposal_revision'):
            raise AgentError('stale_summary')
        signatures = context.get('proposals') or {}
        pending = {row['module_id']: row for row in await self.pending(course)}
        if not prior and (not signatures or any(key not in pending or pending[key]['revision'] != value for key, value in signatures.items())):
            raise AgentError('stale_summary')
        intent = prior or {'status': 'pending', 'receipt_id': receipt_id, 'context': context, 'memory_requests': {}}
        if intent['receipt_id'] != receipt_id or intent['context'] != context:
            raise AgentError('operation_conflict')
        await self.archive.put('knowledge-confirmation-operations', request_id, intent)
        documents = {row['note_id']: row for row in await self.note_call('knowledge_notes', course['id'])}
        approved, bindings = [], []
        for result in receipt['documents']:
            note = documents.get(result['note_id'])
            if not note or note['revision_id'] != result['revision_id']:
                raise AgentError('knowledge_reference_changed')
            approved.append(note)
            bindings.extend({'note_id': note['note_id'], 'revision_id': note['revision_id'], **row} for row in note.get('bindings', []))
        by_concept = {row['id']: row for row in concepts}
        now = learning_time()
        for binding in bindings:
            concept = by_concept.get(binding['knowledge_id'])
            if concept is None:
                raise AgentError('source_denied')
            key = self.key(course, binding['knowledge_id'])
            progress = await self.progress(key)
            scope = progress.get('scope') or {'kind': 'versions' if course.get('knowledge_environment') else 'pending',
                                            'versions': deepcopy(course.get('knowledge_environment', {}))}
            progress.update(confirmed=True, title=concept['title'], knowledge_id=concept['id'], scope=scope,
                            note_binding=deepcopy(binding))
            progress.setdefault('interval_days', 1 if progress.get('emphasized') else 3)
            progress.setdefault('due_at', (now + timedelta(days=progress['interval_days'])).isoformat())
            if course.get('learning_tools', {}).get('memory'):
                if self.memory is None:
                    raise AgentError('memory_unavailable')
                record = await Memory.get(self.archive.store, progress.get('memory_id')) if progress.get('memory_id') else None
                if not record or record['status'] != 'deleted':
                    operation = identity(['knowledge-note-memory', request_id, key])
                    if operation not in intent['memory_requests']:
                        note = documents[binding['note_id']]
                        body = self.fragment(note, binding['anchor'])
                        reference = {'course_id': course['id'], 'note_id': note['note_id'], 'revision': note['revision_id'],
                                     'knowledge_id': concept['id'], 'anchor': binding['anchor']}
                        values = {'body': body, 'summary_ref': reference, 'scope': record['scope'] if record else scope}
                        if record:
                            values.update(memory_id=record['id'], expected_revision=record['revision'])
                        else:
                            values = {'record': {'kind': 'knowledge', 'knowledge_key': key,
                                'origin_course_id': course['id'], 'body': body, 'scope': scope, 'summary_ref': reference,
                                'sources': deepcopy(note['sources']), 'evidence': [{'text': body, **binding}]}}
                        intent['memory_requests'][operation] = values
                        await self.archive.put('knowledge-confirmation-operations', request_id, intent)
                    saved = await self.memory.change(self.archive.store, operation, **intent['memory_requests'][operation])
                    progress.update(memory_id=saved['id'], memory_revision=saved['revision'])
            await self.save_progress(key, progress)
        revision = identity(bindings)
        issues = await self.disputes()
        confirmed_ids = {row['knowledge_id'] for row in bindings}
        for issue in issues:
            if issue['status'] == 'awaiting_confirmation' and set(issue['knowledge_ids']) <= confirmed_ids:
                issue.update(status='confirmed', receipt_id=receipt_id)
        await self.archive.put('knowledge-disputes', 'current', {'items': issues})
        unit_ids = {identifier for key in signatures for identifier in (pending.get(key) or {}).get('unit_ids', [])}
        for unit_id in unit_ids:
            target = await self.archive.get('units', unit_id)
            selected = [row for row in bindings if row['knowledge_id'] in target['concept_ids']]
            if not selected:
                continue
            review_id = identity(['knowledge-note-review', course['id'], unit_id])
            keys = [self.key(course, row['knowledge_id']) for row in selected]
            progresses = [await self.progress(key) for key in keys]
            review = {'course_id': course['id'], 'unit_id': unit_id, 'title': target['title'],
                'summary_revision': identity(selected), 'note_bindings': selected, 'knowledge_keys': keys,
                'body': '\n\n'.join(self.fragment(documents[row['note_id']], row['anchor']) for row in selected),
                'due_at': min(row['due_at'] for row in progresses), 'status': 'due_later',
                'execution_verified': False, 'mastery_claimed': False}
            await self.archive.put('reviews', review_id, review)
            if review_id not in course.setdefault('review_refs', []):
                course['review_refs'].append(review_id)
        for key, signature in signatures.items():
            proposal = await self.archive.get('knowledge-proposals', key)
            if proposal and proposal['revision'] == signature:
                await self.archive.put('knowledge-proposals', key, {**proposal, 'status': 'applied', 'receipt_id': receipt_id})
        result = {'revision': revision, 'saved': True, 'receipt_id': receipt_id, 'note_bindings': bindings}
        await self.archive.put('knowledge-confirmation-operations', request_id, {**intent, 'status': 'complete', 'result': result})
        return result

    async def suggestions(self, course, *, at=None):
        now, result = learning_time(at), []
        for reference in course.get('review_refs', []):
            review = await self.archive.get('reviews', reference)
            if not review:
                continue
            valid = not review.get('note_bindings') or await self.bindings_valid(review['note_bindings'])
            if review.get('memory_bindings') or review.get('memory_ids'):
                from .review import ReviewRound
                try:
                    await ReviewRound(self.archive, self.memory).current(course, reference)
                except AgentError as error:
                    if error.category != 'memory_context_changed':
                        raise
                    valid = False
            progresses = [await self.progress(key) for key in review.get('knowledge_keys', [])]
            date = min((row['due_at'] for row in progresses if row.get('due_at')), default=review['due_at'])
            result.append({'id': reference, 'title': review.get('title', '知识回顾'), 'due_at': date,
                'status': review['status'] if valid else 'withdrawn', 'due': valid and datetime.fromisoformat(date) <= now,
                'memory_ids': review.get('memory_ids', []), 'resume_available': valid and bool(review.get('paused_round'))})
        return result

    async def projection(self, course):
        result = {'unit_completed': False, 'next_unit_title': None, 'knowledge_summary': None,
                  'review_suggestions': await self.suggestions(course)}
        references, index = course.get('unit_refs', []), course.get('unit_index', 0)
        if course.get('phase') != 'learn' or course.get('review_round') or not 0 <= index < len(references):
            return result
        result['unit_completed'] = references[index] in course.get('completed_units', [])
        if index + 1 < len(references):
            following = await self.archive.get('units', references[index + 1])
            result['next_unit_title'] = following.get('title') if following else None
        activity = await self.archive.get('activities', course['activity_ref']) if course.get('activity_ref') else None
        if activity and activity.get('kind') in ('summary', 'unit_complete', 'unit_boundary'):
            result['knowledge_summary'] = await self.preview(course)
        return result

    async def feedback(self, course, unit, attempt, attempt_id, rows, reference, *, at=None, memories=(), save=True):
        if not isinstance(rows, list):
            raise AgentError('invalid_output')
        if at is None and attempt.get('at'):
            at = datetime.fromisoformat(attempt['at']).astimezone()
        allowed = {identifier: self.key(course, identifier) for identifier in unit.get('concept_ids', [])}
        for row in memories:
            if row.get('knowledge_key') and row.get('status') == 'ready' and applicable(row, course.get('knowledge_environment', {})):
                allowed[row['id']] = row['knowledge_key']
        prepared, seen = [], set()
        for row in rows:
            if (not isinstance(row, dict) or row.get('knowledge_id') not in allowed
                    or row.get('outcome') not in ('correct', 'incorrect') or row['knowledge_id'] in seen
                    or set(row) - {'knowledge_id', 'outcome', 'misconception', 'correct_rule', 'condition'}):
                raise AgentError('invalid_output')
            seen.add(row['knowledge_id'])
            for field in ('misconception', 'correct_rule', 'condition'):
                if field in row and not isinstance(row[field], str):
                    raise AgentError('invalid_output')
            if row['outcome'] == 'incorrect':
                text(row.get('misconception')); text(row.get('correct_rule'))
            independent = attempt.get('evidence_kind') == 'application' and attempt.get('answer', {}).get('action') not in ('help', 'difficulty', 'skip')
            if not independent and not (attempt.get('evidence_kind') == 'recognition' and row['outcome'] == 'incorrect'):
                continue
            key = allowed[row['knowledge_id']]
            previous = await self.progress(key)
            value = evaluate(previous, attempt_id, row['outcome'], independent=independent, at=at)
            value['draft'] = {**value.get('draft', {}), **{field: row[field] for field in ASSESSMENT_FIELDS if field in row}}
            if row['outcome'] == 'incorrect':
                errors = value.setdefault('actual_errors', [])
                if not any(item['attempt_id'] == attempt_id for item in errors):
                    errors.append({'attempt_id': attempt_id, 'feedback_ref': reference,
                                   **{field: row[field] for field in ASSESSMENT_FIELDS if field in row}})
            value['evidence_refs'] = list(dict.fromkeys([*value.get('evidence_refs', []), attempt_id, reference]))
            prepared.append((key, value))
        if save:
            for key, value in prepared:
                await self.save_progress(key, value)

