"""独立整理任务保留课堂证据和工作草稿，正式正文仍由原仓库发布。"""
from copy import deepcopy
from pathlib import Path

from bilinote_runtime.note_repository.contracts import RepositoryError
from bilinote_runtime.note_repository.knowledge_markdown import maintain_structure
from .contracts import AgentError, identity, text
from .knowledge_summary import KnowledgeSummary
from .mcp_tools import safe_path
from bilinote_runtime.note_repository.knowledge_markdown import structure, sync_references


class NoteTasks:
    def __init__(self, archive, services):
        self.archive, self.services = archive, services
        self.summary = KnowledgeSummary(archive, services.memory)

    async def get(self, key):
        value = await self.archive.get('note-tasks', key)
        if not value or value['course_id'] != self.archive.course_id:
            raise AgentError('source_denied')
        if value.get('latest_operation'):
            operation = await self.archive.get('mcp-operations', value['latest_operation'])
            if operation and operation['status'] == 'complete':
                value['drafts'] = deepcopy(operation['files'])
        return value

    async def create(self, course, activity, reference):
        unit_id = KnowledgeSummary.unit_id(course)
        key = identity([course['id'], unit_id, reference])
        if not await self.archive.get('note-tasks', key):
            await self.archive.put('note-tasks', key, {'id': key, 'course_id': course['id'], 'unit_id': unit_id,
                'activity_ref': reference, 'title': activity['title'], 'instruction': activity['body'],
                'status': 'queued', 'attempt_refs': list(course.get('unit_attempt_refs', [])),
                'protocol_ref': activity.get('protocol_ref'), 'drafts': {}, 'generation': reference})
        if key not in course.setdefault('note_task_refs', []):
            course['note_task_refs'].append(key)
        course['active_note_task'] = key
        if course.get('knowledge_verification'):
            task = await self.get(key)
            task['return'] = deepcopy(course['knowledge_verification']['return'])
            await self.archive.put('note-tasks', key, task)
        elif unit_id not in course['completed_units']:
            course['completed_units'].append(unit_id)
        return key

    async def baseline(self, course):
        context = await self.summary.context(course)
        frozen = {'published': {row['note_id']: row['revision_id'] for row in context['published']},
                  'proposals': {row['module_id']: row['revision'] for row in context['documents']}}
        return context, frozen

    async def validate(self, course, task):
        _, current = await self.baseline(course)
        if task.get('baseline') != current:
            raise AgentError('stale_summary')

    async def restart(self, course, task, operation, *, review_feedback=None):
        if task.get('held_modules'):
            await self.validate(course, task)
        generation = identity([task['id'], operation])
        if task.get('generation') == generation and task.get('review_feedback') != review_feedback:
            raise AgentError('operation_conflict')
        if task.get('generation') != generation:
            task.setdefault('generations', []).append({key: deepcopy(task[key]) for key in
                ('generation', 'drafts', 'latest_operation', 'baseline', 'proposal_reference', 'review_feedback') if key in task})
        task.pop('latest_operation', None)
        task['review_feedback'] = deepcopy(review_feedback)
        task.update(status='queued', generation=generation, resume_drafts=bool(task.get('held_modules')),
                    **{'return': {key: deepcopy(course.get(key)) for key in
                        ('phase', 'status', 'activity_ref', 'protocol_ref', 'unit_index', 'unit_boundary')}})
        await self.archive.put('note-tasks', task['id'], task)
        course['active_note_task'] = task['id']

    async def begin(self, course):
        mcp = self.services.mcp
        if mcp is None or not mcp.status()['ready']:
            raise AgentError('mcp_not_ready')
        task = await self.get(course['active_note_task'])
        if task['status'] == 'working':
            await self.validate(course, task)
            return task
        context, frozen = await self.baseline(course)
        unit = await self.archive.get('units', task['unit_id'])
        concepts = []
        for refs in course['analysis_refs'].values():
            for ref in refs:
                concepts.extend((await self.archive.get('analyses', ref))['concepts'])
        names = {row['id']: row['title'] for row in concepts}
        workspace = mcp.prepare_workspace(task)
        documents = {row['module_id']: row for row in context['published']}
        proposals = {row['module_id']: row for row in context['documents']}
        paths, bindings, bases = {}, {}, {}
        for plan in context['outline']:
            module = plan['module_id']
            prior = proposals.get(module) or documents.get(module)
            filename = module[:16] + '.md'
            if filename in paths:
                raise AgentError('mcp_workspace_conflict')
            paths[filename] = module
            known = {row['knowledge_id']: row['anchor'] for row in (prior or {}).get('bindings', [])}
            for chapter in plan['chapters']:
                for key in chapter['knowledge_ids']:
                    known.setdefault(key, 'k-' + identity([course['id'], key])[:32])
            bindings[module] = known
            if prior:
                bases[module] = prior['markdown']
            elif any(chapter['unit_id'] == task['unit_id'] for chapter in plan['chapters']):
                lines = ['# ' + plan['title'], '', '## 目录', '', '## 1 ' + unit['title'], '']
                for index, key in enumerate(unit['concept_ids'], 1):
                    lines.extend(['<a id="' + known[key] + '"></a>', '### 1.' + str(index) + ' ' + names[key], '', ''])
                bases[module] = '\n'.join(lines)
        previous_drafts = deepcopy(task.get('drafts', {}))
        written = {}
        for name, module in paths.items():
            path = safe_path(workspace, workspace / name)
            body = previous_drafts.get(name) if task.get('resume_drafts') and name in previous_drafts else bases.get(module)
            if body is not None:
                path.write_bytes(body.encode('utf-8'))
                written[name] = body
            elif path.exists():
                # 原现场保留在任务草稿；新一轮只允许模型显式重建该文件。
                raise AgentError('mcp_workspace_conflict')
        definitions, binding = await mcp.definitions(workspace)
        task.update(status='working', paths=paths, bindings=bindings, bases=bases, baseline=frozen,
                    drafts=written,
                    binding=binding, tool_definitions=definitions, context=context, previous_drafts=previous_drafts)
        await self.archive.put('note-tasks', task['id'], task)
        return task

    async def payload(self, course):
        task = await self.begin(course)
        workspace = self.services.mcp.workspace(task)
        unit = await self.archive.get('units', task['unit_id'])
        suggestion = await self.archive.get('activities', task['activity_ref'], {})
        knowledge_ids = suggestion.get('knowledge_ids', [])
        if not isinstance(knowledge_ids, list) or any(key not in unit['concept_ids'] for key in knowledge_ids):
            raise AgentError('learning_state_invalid')
        classroom, references = [], []
        for ref in task['attempt_refs']:
            attempt = await self.archive.get('attempts', ref)
            activity = await self.archive.get('activities', attempt['activity_id']) if attempt else None
            if not attempt or not activity:
                raise AgentError('learning_state_invalid')
            classroom.append({'attempt_id': ref, 'attempt': attempt, 'activity': activity,
                              'activity_origin': 'teaching_model'})
            references.extend(activity.get('references', []))
        references.extend(suggestion.get('references', []))
        verification = course.get('knowledge_verification')
        if verification:
            issue = verification['issue']
            if issue.get('unit_id') != task['unit_id']:
                raise AgentError('learning_state_invalid')
            references.extend(issue.get('source_refs', []))
            references.extend(issue.get('verified_sources', []))
        from .evidence import Evidence
        evidence = Evidence(self.archive, self.services)
        await evidence.references(course, references)
        source_evidence = [await evidence.read(course, ref) for ref in dict.fromkeys(references)
                           if ref in course.get('evidence_refs', [])]
        context = deepcopy(task['context'])
        published = {row['module_id']: row for row in context['published']}
        proposals = {row['module_id']: row for row in context['documents']}
        documents = []
        for name, module in task['paths'].items():
            prior = proposals.get(module)
            changed = name in task['drafts'] and task['drafts'][name] != task['bases'].get(module)
            if prior and prior.get('human_edited'):
                state = 'unconfirmed_human_edited'
            elif prior or changed:
                state = 'unconfirmed_model'
            else:
                state = 'confirmed' if module in published else 'outline_only'
            documents.append({'module_id': module, 'path': str(workspace / name), 'bindings': task['bindings'][module],
                              'content_state': state, 'has_confirmed_version': module in published})
        for row in context['documents']:
            row.pop('changes', None)
        payload = {'task_id': task['id'], 'teaching_suggestion': {
                'origin': 'teaching_model', 'activity_id': task['activity_ref'], 'knowledge_ids': knowledge_ids,
                'references': suggestion.get('references', []),
                'disputes': suggestion.get('disputes', [])},
            'unit': unit, 'drafts': task['drafts'], 'documents': documents,
            'knowledge_notes': context, 'previous_drafts': task['previous_drafts'],
            'classroom': classroom, 'source_evidence': source_evidence,
            'instruction_for_files': '在本任务目录读写MD，可按知识主题新增MD或拆合正文。保留认可原文、本人修改、示例重心和稳定锚点；按主题组织关系。目录规划和预分配的绑定不表示已有正文；知识链接只能指向已确认且获授权的正文或本批实际写出的正文及锚点。未来主题可用普通文字介绍阅读路线，不称其已整理，不为补链接提前编写未学单元。写完调用collect_summary，file_sources按文件名逐篇声明实际引用，references为总引用；只提交变更说明及必要语义，不传documents或版本字段。'}
        if verification:
            payload['knowledge_verification'] = deepcopy(verification['issue'])
        if task.get('review_feedback'):
            payload['review_feedback'] = deepcopy(task['review_feedback'])
        return task, payload

    async def invoke(self, course, job, name, arguments, operation):
        task = await self.get(job['note_task'])
        await self.validate(course, task)
        if name == 'write_file' and isinstance(arguments.get('path'), str):
            workspace = self.services.mcp.workspace(task)
            path = safe_path(workspace, arguments['path'])
            if path.parent != workspace or path.suffix != '.md' or not path.stem or len(path.name) > 80:
                raise AgentError('source_denied')
            if path.name not in task['paths']:
                module = identity([course['id'], task['id'], path.name])
                task['paths'][path.name] = module
                task['bindings'][module] = {}
                task['context']['outline'].append({'module_id': module, 'note_id': 'knowledge-' + module,
                    'title': path.stem, 'chapters': []})
        task['latest_operation'] = operation
        await self.archive.put('note-tasks', task['id'], task)
        result = await self.services.mcp.invoke(self.archive, task, operation, name, arguments)
        receipt = await self.archive.get('mcp-operations', operation)
        task['drafts'] = deepcopy(receipt['files'])
        await self.archive.put('note-tasks', task['id'], task)
        return result

    async def finish(self, course, job, arguments, reference):
        task = await self.get(job['note_task'])
        if task['status'] in ('proposed', 'deferred') and task.get('proposal_reference') == reference:
            result = await self.summary.preview({**course, 'active_note_task': None})
            course.pop('active_note_task', None)
            return result
        signature = identity([task['id'], arguments])
        intent = await self.archive.get('note-task-finishes', reference)
        if intent:
            if intent['signature'] != signature:
                raise AgentError('operation_conflict')
            _, current = await self.baseline(course)
            operation = await self.archive.get('knowledge-proposal-operations', reference, {})
            own = {row['module_id']: row['revision'] for row in operation.get('documents', [])}
            if (current['published'] != task['baseline']['published'] or any(
                    current['proposals'].get(module) not in (task['baseline']['proposals'].get(module), own.get(module))
                    for module in set(current['proposals']) | set(task['baseline']['proposals']))):
                raise AgentError('stale_summary')
            return await self.commit(course, task, intent['rows'], intent['disputes'], reference)
        await self.validate(course, task)
        plans = {row['module_id']: row for row in task['context']['outline']}
        existing = {row['module_id']: row for row in task['context']['published']}
        proposals = {row['module_id']: row for row in task['context']['documents']}
        declared = arguments.get('file_sources')
        if not isinstance(declared, list) or len({row.get('file') for row in declared}) != len(declared):
            raise AgentError('invalid_output')
        sources = {row['file']: row['references'] for row in declared}
        if set(sources) - set(task['paths']):
            raise AgentError('source_denied')
        bodies, parsed = {}, {}
        for filename, body in task['drafts'].items():
            module = task['paths'][filename]
            try:
                maintained = maintain_structure(body, previous=task['bases'].get(module, ''), seed=plans[module]['note_id'], defer_links=True)
            except RepositoryError as error:
                raise AgentError(error.code, details=error.details) from None
            bodies[filename] = maintained['markdown']
            parsed[plans[module]['note_id']] = maintained['structure']
        # 未编辑的正式文档也参与引用闭包，受影响时一起成为待审变更。
        for module, prior in {**existing, **proposals}.items():
            filename = next(name for name, key in task['paths'].items() if key == module)
            if filename not in bodies:
                bodies[filename] = prior['markdown']
                parsed[plans[module]['note_id']] = structure(prior['markdown'])
        known = {key: anchor for mapping in task['bindings'].values() for key, anchor in mapping.items()}
        moves = {}
        for anchor in set(known.values()):
            owners = [note_id for note_id, doc in parsed.items() if anchor in doc['anchors']]
            if len(owners) > 1:
                raise AgentError('invalid_output', details=[{'path': ['files'], 'type': 'knowledge_owner_ambiguous',
                    'expected': '同一知识的稳定锚点只保留在一篇正文，其余位置用链接引用。'}])
            if owners:
                for module, previous in task['bases'].items():
                    if anchor in structure(previous)['anchors']:
                        old_id = plans[module]['note_id']
                        if old_id != owners[0]:
                            moves[old_id, anchor] = owners[0]
        rows = []
        for filename, body in bodies.items():
            module = task['paths'][filename]
            try:
                body = sync_references(body, plans[module]['note_id'], parsed, moves=moves)
            except RepositoryError as error:
                if error.code == 'knowledge_reference_changed':
                    issues = self.summary.reference_issues([{'module_id': module, 'note_id': plans[module]['note_id'], 'markdown': body}],
                        [{'note_id': key, 'anchors': value['anchors']} for key, value in parsed.items()])
                    missing = [row for row in issues if row['type'] == 'knowledge_anchor_missing']
                    if missing:
                        raise AgentError('invalid_output', details=[{'path': ['files', filename, 'markdown'],
                            'line': row['line'], 'type': row['type'], 'actual': row['note_id'] + '#' + row['anchor'],
                            'expected': '引用正文中实际存在的稳定锚点。', 'instruction': '修正当前MD的知识链接，保留原文。'} for row in missing]) from None
                raise AgentError(error.code, details=error.details) from None
            if body == task['bases'].get(module):
                continue
            prior = proposals.get(module) or existing.get(module) or {}
            explicit = task['drafts'].get(filename) != task['bases'].get(module)
            if explicit and filename not in sources:
                raise AgentError('invalid_output', details=[{'path': ['file_sources'], 'type': 'actual_sources_required',
                    'expected': '为每篇实际编辑的MD分别声明引用来源。'}])
            try:
                maintained = maintain_structure(body, previous=task['bases'].get(module, ''), seed=plans[module]['note_id'])
            except RepositoryError as error:
                raise AgentError(error.code, details=error.details) from None
            anchors = maintained['structure']['anchors']
            bound = [{'knowledge_id': key, 'anchor': anchor} for key, anchor in known.items() if anchor in anchors]
            rows.append({'module_id': module, 'note_id': plans[module]['note_id'],
                'expected_head': task['baseline']['published'].get(plans[module]['note_id']),
                'expected_proposal': task['baseline']['proposals'].get(module),
                'markdown': maintained['markdown'], 'bindings': bound,
                'source_refs': sources[filename] if explicit else prior['source_refs'], 'changes': [arguments['body']],
                'examples': [row for row in arguments.get('examples', prior.get('examples', [])) if row['anchor'] in anchors],
                'personal_errors': [row for row in arguments.get('personal_errors', prior.get('personal_errors', []))
                                    if row['knowledge_id'] in {item['knowledge_id'] for item in bound}]})
            plans[module]['title'] = maintained['structure']['title']
            plans[module]['chapters'] = []
            for unit_id in course['unit_refs']:
                unit = await self.archive.get('units', unit_id)
                keys = [key for key in unit['concept_ids'] if key in {item['knowledge_id'] for item in bound}]
                if keys:
                    plans[module]['chapters'].append({'unit_id': unit_id, 'title': unit['title'],
                        'knowledge_ids': keys, 'source_ids': rows[-1]['source_refs'], 'sections': []})
        disputes = arguments.get('disputes', [])
        try:
            await self.summary.check_references(course, rows, list(existing.values()))
        except AgentError as error:
            names = {module: name for name, module in task['paths'].items()}
            details = deepcopy(error.details)
            for detail in details:
                path = detail.get('path', [])
                if len(path) > 1 and path[0] == 'documents':
                    detail['path'] = ['files', names.get(path[1], path[1]), *path[2:]]
            raise AgentError(error.category, details=details) from None
        await self.archive.put('note-task-finishes', reference, {'signature': signature, 'rows': rows, 'disputes': disputes,
            'outline': task['context']['outline']})
        return await self.commit(course, task, rows, disputes, reference)

    async def commit(self, course, task, rows, disputes, reference):
        finish = await self.archive.get('note-task-finishes', reference)
        await self.archive.put('knowledge-layout', 'current', {'documents': finish['outline']})
        unit = await self.archive.get('units', task['unit_id'])
        original_index = course['unit_index']
        course['unit_index'] = course['unit_refs'].index(task['unit_id'])
        try:
            result = await self.summary.draft(course, unit, [], rows, reference, disputes)
        finally:
            course['unit_index'] = original_index
        operation = await self.archive.get('knowledge-proposal-operations', reference)
        held = operation.get('held_documents', [])
        keys = {binding['knowledge_id'] for row in held for binding in row['bindings']}
        task.update(status='deferred' if held else 'proposed', proposal_reference=reference,
                    held_modules=[row['module_id'] for row in held],
                    dispute_ids=[row['id'] for row in result['disputes'] if keys.intersection(row['knowledge_ids'])])
        if held:
            task['context'], task['baseline'] = await self.baseline(course)
        await self.archive.put('note-tasks', task['id'], task)
        result = await self.summary.preview({**course, 'active_note_task': None})
        course.pop('active_note_task', None)
        return result

    async def defer(self, course):
        task = await self.get(course['active_note_task'])
        offset = 0
        while True:
            rows = await self.archive.store.asearch(self.archive.namespace('mcp-operations'), limit=100, offset=offset)
            if any(row.value.get('task_id') == task['id'] and row.value['status'] in ('started', 'uncertain') for row in rows):
                raise AgentError('mcp_operation_uncertain')
            if len(rows) < 100:
                break
            offset += len(rows)
        task['status'] = 'deferred'
        await self.archive.put('note-tasks', task['id'], task)
        course.pop('active_note_task', None)
        return task

    async def listing(self, course):
        return [{**{key: row.get(key) for key in ('id', 'unit_id', 'title', 'status')}, 'active': course.get('active_note_task') == row['id']}
                for row in [await self.get(ref) for ref in course.get('note_task_refs', [])]]
