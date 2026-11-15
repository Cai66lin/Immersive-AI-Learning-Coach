"""复习先保存真实作答，再复用教学模型反馈并由用户完成回合。"""

from .archive import utc
from .contracts import AgentError, validate_answer, identity
from copy import deepcopy
from .knowledge_summary import KnowledgeSummary
from .memory import Memory, applicable


class ReviewRound:
    def __init__(self, archive, memory=None):
        self.archive = archive
        self.memory = memory or Memory(None)

    async def current(self, course, review_id):
        review = await self.archive.get('reviews', review_id)
        if not review:
            raise AgentError('review_unavailable')
        if review.get('summary_revision'):
            active = course.get('review_round') or {}
            frozen = active if active.get('review_id') == review_id else review.get('paused_round') or {}
            expected = frozen.get('summary_revision', review['summary_revision'])
            if (review['summary_revision'] != expected or not review.get('note_bindings')
                    or not await KnowledgeSummary(self.archive, self.memory).bindings_valid(review['note_bindings'])):
                raise AgentError('memory_context_changed')
        bindings = review.get('memory_bindings')
        if bindings is None and review.get('memory_ids'):
            bindings = []
            for identifier in review['memory_ids']:
                record = await Memory.get(self.archive.store, identifier)
                if not record or review_id != identity(['related-review', course['id'], identifier, record['revision']]):
                    raise AgentError('memory_context_changed')
                bindings.append({'id': identifier, 'revision': record['revision']})
        for binding in bindings or []:
            record = await Memory.get(self.archive.store, binding['id'])
            if (not course.get('learning_tools', {}).get('memory') or not record
                    or record['status'] != 'ready' or record['revision'] != binding['revision']
                    or not await self.memory.summary_valid(self.archive.store, record)
                    or not applicable(record, course.get('knowledge_environment', {}))
                    or len(bindings) == 1 and review['body'] != record['body']):
                raise AgentError('memory_context_changed')
        return {**review, 'memory_bindings': bindings or []}

    async def withdraw(self, course):
        round = course['review_round']
        review = await self.archive.get('reviews', round['review_id'])
        review['paused_round'] = {
            'round': deepcopy(round), 'activity_ref': course.get('activity_ref'),
            'protocol_ref': course.get('protocol_ref'), 'pending_result_ref': course.get('pending_result_ref'),
            'previous': review.get('paused_round'), 'source_withdrawn': True}
        await self.archive.put('reviews', round['review_id'], review)
        course.update(round['return'])
        course.update(review_round=None, status='paused')
        course.pop('pending_result_ref', None)

    async def start(self, course, review_id, memory_id=None):
        if not course.get('learning_tools', {}).get('enabled') or course.get('review_round'):
            raise AgentError('review_unavailable')
        if memory_id is not None:
            record = await Memory.get(self.archive.store, memory_id)
            permitted = False
            for reference in course.get('active_memory_refs', []):
                evidence = await self.archive.get('evidence', reference)
                if evidence and evidence.get('memory_id') == memory_id and record and evidence.get('memory_revision') == record['revision']:
                    permitted = True
            if (not permitted or not course.get('learning_tools', {}).get('memory') or not record
                    or record['status'] != 'ready' or not await self.memory.summary_valid(self.archive.store, record)
                    or not applicable(record, course.get('knowledge_environment', {}))
                    or not course.get('unit_refs')):
                raise AgentError('review_unavailable')
            review_id = identity(['related-review', course['id'], memory_id, record['revision']])
            if not await self.archive.get('reviews', review_id):
                await self.archive.put('reviews', review_id, {
                    'course_id': course['id'], 'unit_id': course['unit_refs'][min(course['unit_index'], len(course['unit_refs']) - 1)],
                    'body': record['body'], 'title': record['body'].split('\n')[0][:100], 'memory_ids': [memory_id],
                    'memory_bindings': [{'id': memory_id, 'revision': record['revision']}],
                    'knowledge_keys': [record['knowledge_key']] if record.get('knowledge_key') else [],
                    'due_at': utc(), 'status': 'suggested', 'execution_verified': False, 'mastery_claimed': False})
            if review_id not in course.setdefault('review_refs', []):
                course['review_refs'].append(review_id)
        if review_id not in course.get('review_refs', []):
            raise AgentError('review_unavailable')
        review = await self.current(course, review_id)
        returning = {key: deepcopy(course[key]) for key in ('phase', 'status', 'protocol_ref',
            'activity_ref', 'unit_index', 'unit_activity_count', 'unit_attempt_refs', 'unit_boundary',
            'consecutive_obstacles') if key in course}
        returning.setdefault('activity_ref', None)
        if review.get('paused_round'):
            saved = review['paused_round']
            restored = deepcopy(saved['round'])
            restored['return'] = returning
            course.update(phase='learn', status='waiting', review_round=restored,
                          activity_ref=saved['activity_ref'], protocol_ref=saved['protocol_ref'])
            return
        activity = {'kind': 'practice', 'title': '回忆与应用：' + review.get('title', '已学知识'),
            'body': '选择一个实际情境，写下适用条件、处理步骤和检查结果的方法。',
            'answer_prompt': '结合自己的例子回忆并应用这项知识。', 'references': []}
        course['review_round'] = {'review_id': review_id, 'unit_id': review['unit_id'],
            'summary_revision': review.get('summary_revision'),
            'return': returning,
            'attempt_ref': None, 'feedback_ref': None, 'stage': 'practice'}
        course.update(phase='learn', status='waiting', protocol_ref=None,
                      activity_ref=await self.archive.artifact('activities', activity))
        course['review_round']['practice_ref'] = course['activity_ref']

    async def accept(self, course, command):
        round = course.get('review_round')
        if not round:
            return False
        activity = await self.archive.get('activities', course['activity_ref'])
        if command.get('activity_id') != course['activity_ref']:
            raise AgentError('stale_activity')
        raw = command.get('answer', {})
        if isinstance(raw, dict) and raw.get('action') in ('skip', 'defer'):
            review = await self.archive.get('reviews', round['review_id'])
            review['paused_round'] = {'round': round, 'activity_ref': course['activity_ref'],
                                     'protocol_ref': course['protocol_ref']}
            await self.archive.put('reviews', round['review_id'], review)
            course.update(round['return']); course.update(review_round=None)
            return True
        try:
            await self.current(course, round['review_id'])
        except AgentError as error:
            if error.category != 'memory_context_changed':
                raise
            await self.withdraw(course)
            return True
        if activity['kind'] == 'feedback' and isinstance(raw, dict) and raw.get('action') == 'practice':
            round.update(stage='practice', attempt_ref=None)
            course.update(activity_ref=round['practice_ref'], protocol_ref=None, status='waiting')
            return True
        answer = validate_answer(activity, raw)
        if activity['kind'] == 'practice':
            if answer.get('action') not in ('continue', 'help', 'difficulty', None):
                raise AgentError('review_answer_required')
            helping = answer.get('action') in ('help', 'difficulty')
            attempt = {'activity_id': course['activity_ref'], 'review_id': round['review_id'],
                'answer': answer, 'at': utc(), 'evidence_kind': 'help_requested' if helping else 'application',
                'execution_verified': False, 'mastery_claimed': False}
            round['help_ref' if helping else 'attempt_ref'] = await self.archive.artifact('review_attempts', attempt)
            round['stage'] = 'help' if helping else 'answer'
            course.update(activity_ref=None, status='running')
        elif activity['kind'] == 'feedback' and round.get('stage') == 'help':
            round['stage'] = 'practice'
            course.update(activity_ref=round['practice_ref'], protocol_ref=None, status='waiting')
        elif activity['kind'] == 'feedback' and round.get('attempt_ref'):
            if answer.get('action') != 'continue':
                raise AgentError('review_answer_required')
            review = await self.archive.get('reviews', round['review_id'])
            if round.get('assessments'):
                unit = await self.archive.get('units', round['unit_id'])
                attempt = await self.archive.get('review_attempts', round['attempt_ref'])
                memories = []
                for row in round.get('memories', []):
                    current = await Memory.get(self.archive.store, row['id'])
                    if (current and current['status'] == 'ready' and current['revision'] == row['revision']
                            and await self.memory.summary_valid(self.archive.store, current)):
                        memories.append(current)
                eligible = set(unit.get('concept_ids', [])) | {row['id'] for row in memories}
                await KnowledgeSummary(self.archive).feedback(course, unit, attempt, round['attempt_ref'],
                    [row for row in round['assessments'] if row['knowledge_id'] in eligible],
                    course['activity_ref'], memories=memories)
            review.update(status='reviewed', reviewed_at=utc(),
                review_attempt_refs=[*review.get('review_attempt_refs', []), round['attempt_ref']],
                feedback_ref=course['activity_ref'], execution_verified=False, mastery_claimed=False)
            review.pop('paused_round', None)
            if review.get('knowledge_keys'):
                progress = [await KnowledgeSummary(self.archive).progress(key) for key in review['knowledge_keys']]
                review.update(status='due_later', due_at=min(row['due_at'] for row in progress))
            await self.archive.put('reviews', round['review_id'], review)
            course.update(round['return'])
            course.update(review_round=None)
        else:
            raise AgentError('review_feedback_required')
        return True

    async def payload(self, course):
        round = course['review_round']
        review = await self.current(course, round['review_id'])
        attempt = await self.archive.get('review_attempts', round.get('help_ref') if round.get('stage') == 'help' else round['attempt_ref'])
        unit = await self.archive.get('units', round['unit_id'])
        return {'unit': unit, 'review': {'review_id': round['review_id'], **{key: value for key, value in review.items() if key != 'paused_round'}},
                'review_attempt': attempt, 'review_round': True}
