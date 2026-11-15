"""完整学习主图与业务子图；所有业务循环和人工等待均由图编排。"""

from __future__ import annotations

from copy import deepcopy
from asyncio import to_thread
from datetime import datetime, timezone
import json
import math
import uuid

from jsonschema import Draft202012Validator
from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from langgraph.errors import GraphInterrupt

from .archive import Archive, utc
from .contracts import (AgentError, AgentState, PROTOCOL, STATE_VERSION, canonical, identity, text,
                        validate_activity, validate_answer, prepare_activity, require_content_reference)
from .model import SYSTEM, NOTES_SYSTEM
from .runtime import Services
from .tools import KNOWN_TOOL_NAMES, PUBLISH, tools_for, note_finish_tool
from .mcp_tools import FILE_TOOLS, check_result
from .note_tasks import NoteTasks
from .model_plan import activate_pending, display_plan, request_switch, charge_settled, failed_request
from bilinote_runtime.learning_model_plan import operation_for, public_plan
from bilinote_runtime.model_runtime_policy import (RequestBudgetError, RuntimePolicyError,
                                                 ensure_request_budget, validate_profile)
from . import analysis_requests, input_projection
from .cost_evidence import request_evidence, usage as normalize_usage
from .evidence import Evidence, MEMORY_TITLES
from .review import ReviewRound
from .knowledge_summary import KnowledgeSummary
from .memory import environment
from .resource_budget import ResourceBudget, validate_policy


class AnalysisOutputError(AgentError):
    """只携带已发送片段的纠正范围，不转换或猜测模型的来源编号。"""

    def __init__(self, category, section_ids):
        super().__init__(category)
        self.section_ids = set(section_ids)


def estimate_tokens(value) -> int:
    """保守组织请求的字符估算，不表示供应商精确分词，不用于丢弃内容。"""
    body = value if isinstance(value, str) else canonical(value)
    return math.ceil(sum(2 if ord(char) > 127 else .4 for char in body))


def applied_receipt(course, receipt):
    if not receipt:
        return
    if receipt not in course.setdefault('applied_receipts', []):
        course['applied_receipts'].append(receipt)
    parents = {receipt}
    correction = course.get('correction_request')
    if correction and correction['receipt'] == receipt:
        parents.add(correction['source_receipt'])
        parents.update(correction.get('parent_receipts', []))
        course.pop('correction_request')
    if course.get('uncertain_call') in parents:
        course.pop('uncertain_call', None)


class Program:
    def __init__(self, services: Services):
        self.services = services

    def archive(self, state, runtime):
        return Archive(runtime.store, state['course_id'])

    @staticmethod
    def correction_target(job):
        operation = job['operation']
        targets = ([target.split('|', 1)[0] for target in job['targets']] if operation == 'analyse'
                   else ['route'] if operation == 'route' else [job['base_key']])
        return identity([operation, targets])

    async def complete_correction(self, archive, course, job, published=False):
        if job['operation'] == 'analyse' and not all(target.split('|', 1)[0] in course['analysis_done'] for target in job['targets']):
            return
        if job['operation'] == 'route' and not all(target in course['covered_concepts'] for target in job['targets']):
            return
        if job['operation'] in ('guide', 'teach') and not published:
            return
        monitor = await self.services.monitor(archive, course)
        if monitor.status().get('correction'):
            await monitor.complete_correction(self.correction_target(job))

    @staticmethod
    def output_failure(category, call, schema, violations, executed, course):
        function = call.get('function', {}) if isinstance(call, dict) else {}
        function = deepcopy(function) if isinstance(function, dict) else {}
        name = function.get('name')
        errors = [{'path': ['*' if isinstance(part, int) else part for part in item.absolute_path],
                   'type': item.validator, 'expected': item.validator_value} for item in violations]
        errors = errors or [{'path': [], 'type': category}]
        signature = {'tool': 'unknown_tool' if category == 'unknown_tool' else name if isinstance(name, str) else 'invalid_tool',
                     'errors': sorted({canonical({'path': item['path'], 'type': item['type']}) for item in errors})}
        return {'category': category, 'signature': signature, 'failed_call': function,
                'errors': errors, 'expected_fields': sorted((schema or {}).get('properties', {})),
                'required_fields': (schema or {}).get('required', []), 'executed_tools': executed,
                'saved_progress': {'analysed': len(course.get('analysis_done', [])),
                                   'covered': len(course.get('covered_concepts', []))}}

    def model_config(self, course=None, operation=None):
        settings = self.services.settings
        return settings.model_config(course, operation or operation_for((course or {}).get('phase')))

    def fingerprint(self, course):
        settings = self.services.settings
        return settings.fingerprint(course)

    def begin_observation(self, course):
        try:
            return self.services.observer.begin(course)
        except (AgentError, RuntimePolicyError):
            # 模型或脱敏凭据不可用时不上传该动作；必要保存不能依赖观测配置。
            self.services.observer.failed = True
            return {'enabled': False, 'root_id': str(uuid.uuid4()), 'project': ''}

    async def view(self, archive, course):
        result = await archive.public(course)
        result.update(resource_budget=await ResourceBudget(archive, course).status(),
                      monitoring=(await self.services.monitor(archive, course)).status())
        result.update(knowledge_environment=course.get('knowledge_environment', {}))
        result['saved_result_available'] = await analysis_requests.saved_result(archive, course, self.services.model) is not None
        if course.get('learning_tools', {}).get('enabled'):
            result.update(learning_tools=deepcopy(course['learning_tools']),
                **await Evidence(archive, self.services).projection(course),
                resource_uncertain=course.get('resource_uncertain', False),
                review_round=bool(course.get('review_round')),
                review_stage=(course.get('review_round') or {}).get('stage'),
                knowledge_environment=course.get('knowledge_environment', {}))
        else:
            result.update(await KnowledgeSummary(archive, self.services.memory).projection(course))
        if getattr(self.services.settings, 'registry', None) is not None:
            result.update(display_plan(course))
            if not await charge_settled(archive, course):
                result['model_switch_available'] = False
            if course.get('failure'):
                try:
                    await failed_request(archive, course)
                except AgentError:
                    result['model_switch_available'] = False
            try:
                result['model_plan'] = public_plan(self.services.settings.effective_plan(course))
            except (AgentError, RuntimePolicyError):
                result['model_plan'] = public_plan(course.get('model_plan'))
                result.update(readonly=True, readonly_reason='model_changed')
                if course.get('activity_ref'):
                    result['model_switch_available'] = False
        result['observability_missing'] = self.services.observer.failed
        return result

    @staticmethod
    def applied_tools(course, command):
        for entry in course.get('tool_authorizations', []):
            if entry['request_id'] == command.get('request_id'):
                if entry.get('signature') != identity(command):
                    raise AgentError('operation_conflict')
                return True
        return False

    async def apply_tools(self, archive, course, command):
        if self.applied_tools(course, command):
            return False
        if (command.get('expected_revision') != course['revision']
                or course['status'] not in ('paused', 'waiting', 'failed', 'complete')
                or course.get('pending_result_ref') or course.get('review_round')
                or self.services.pending_saves() or course.get('failure') in ('save_failed', 'monitoring_save_failed')
                or not await charge_settled(archive, course)):
            raise AgentError('resource_authorization_required')
        consent = command.get('learning_tools')
        policy = (await to_thread(self.services.settings.freeze_tools, consent)
                  if consent is not None else deepcopy(course.get('learning_tools') or {}))
        budget = ResourceBudget(archive, course)
        if consent is not None:
            await budget.validate_update(policy)
        elif (await budget.status())['pending']:
            raise AgentError('resource_request_uncertain')
        versions = environment(command.get('knowledge_environment', course.get('knowledge_environment', {})))
        course.setdefault('tool_authorizations', []).append({'request_id': text(command.get('request_id'), 'invalid_input'),
            'signature': identity(command),
            'previous': deepcopy(course.get('learning_tools') or {}), 'policy': deepcopy(policy),
            'environment': versions, 'configuration_revision': consent['configuration_revision'] if consent else None, 'at': utc()})
        course.update(learning_tools=policy, knowledge_environment=versions,
                      tools_revision=identity([policy, versions]),
                      guidance_tools_revision=consent['configuration_revision'] if consent else course.get('guidance_tools_revision'))
        if consent is not None and course.get('failure') == 'money_budget_waiting':
            course.update(failure=None, status='paused')
        return True

    def observed(self, function, name, configuration=False):
        async def node(state: AgentState, runtime: Runtime, config):
            started = datetime.now(timezone.utc)
            try:
                result = await function(state, runtime, config) if configuration else await function(state, runtime)
            except GraphInterrupt:
                raise
            except Exception as error:
                self.services.busy_courses.discard(state.get('course_id', ''))
                self.services.observer.finish(state.get('observation', {}),
                                              {'error': error.category if isinstance(error, AgentError) else 'node_failed'})
                raise
            observation = result.get('observation', state.get('observation', {}))
            self.services.observer.span(observation, '节点：' + name,
                {'course_id': state.get('course_id'), 'phase': state.get('course', {}).get('phase')},
                {'route': result.get('route'), 'public': result.get('public')}, started=started)
            return result
        return node

    async def initialize(self, state: AgentState, runtime: Runtime, config):
        identifier = state.get('course_id') or config['configurable']['thread_id']
        uuid.UUID(identifier)
        archive = Archive(runtime.store, identifier)
        course = await archive.course()
        command = state.get('command') or {}
        if command:
            from .contracts import validate_command
            validate_command(command)
        handled_command = False
        if course:
            await self.notes_gate(archive, command)
        if command.get('kind') == 'review_notes':
            return await self.review_notes(archive, course, command)
        if command.get('kind') == 'decide_note_dispute':
            return await self.decide_note_dispute(archive, course, command)
        if command.get('kind') in ('organize_notes', 'defer_note_task'):
            return await self.note_command(archive, course, command)
        if course is None:
            if command.get('kind') != 'create' or command.get('consent_catalogue') is not True:
                raise AgentError('consent_required')
            settings = self.services.settings
            plan = await to_thread(settings.learning_plan)
            model_config = plan['roles']['guide']
            snapshot = await to_thread(self.services.catalogue.snapshot, command.get('source_ids', []))
            default_name = snapshot[0]['title'] + (f'等{len(snapshot)}篇' if len(snapshot) > 1 else '') + ' · 学习课程'
            course = {'id': identifier, 'protocol': PROTOCOL, 'name': command.get('name') or default_name,
                'state_version': STATE_VERSION, 'run_id': str(uuid.uuid4()), 'learning_tools': validate_policy({}),
                'route_round': 0, 'framework_revision': 0, 'framework_history': [],
                'created_at': utc(), 'phase': 'guide', 'status': 'running', 'revision': 0,
                'sources': snapshot, 'model_revision': identity(plan), 'model_plan': plan,
                'model_mode': model_config['mode'], 'goal': {}, 'guide_answers': [], 'guide_activity_refs': [],
                'analysis_refs': {}, 'analysis_done': [], 'analysis_cursors': {}, 'unit_refs': [],
                'covered_concepts': [], 'unit_index': 0, 'unit_activity_count': 0, 'activity_refs': [],
                'attempt_refs': [], 'unit_attempt_refs': [], 'summary_refs': [], 'review_refs': [], 'completed_units': [], 'deferred_units': [],
                'usage': [], 'event_refs': [], 'preparation': {'analysed': 0, 'total': 0},
                'failure': None, 'activity_ref': None, 'protocol_ref': None}
            if command.get('learning_tools') is not None:
                policy = await to_thread(settings.freeze_tools, command['learning_tools'])
                course['learning_tools'] = {**policy, **dict.fromkeys(
                    ('web', 'transcript', 'memory', 'download', 'audio', 'images'), False)}
                course['guidance_tools_revision'] = command['learning_tools']['configuration_revision']
            course = await archive.publish(course, text(command.get('request_id'), 'invalid_input'), 'created')
        if course.get('protocol') != PROTOCOL:
            raise AgentError('readonly_course')
        if course.get('state_version') != STATE_VERSION:
            raise AgentError('learning_state_invalid')
        if command.get('kind') == 'pause':
            if command.get('expected_revision') != course['revision']:
                raise AgentError('stale_revision')
            course['status'] = 'paused'
            course = await archive.publish(course, text(command.get('request_id')), 'paused')
        if course['status'] not in ('waiting', 'paused', 'failed', 'uncertain') and not self.services.pending_saves():
            await to_thread(self.services.catalogue.ensure, course['sources'])
            if course['model_revision'] != await to_thread(self.fingerprint, course):
                raise AgentError('model_changed')
        if command.get('kind') == 'start_review' and course['status'] == 'complete':
            if not course.get('learning_tools', {}).get('enabled'):
                raise AgentError('review_unavailable')
            if command.get('expected_revision') != course['revision']:
                raise AgentError('stale_revision')
            if not await charge_settled(archive, course):
                raise AgentError('charge_confirmation_required')
            await ReviewRound(archive, self.services.memory).start(course, command.get('review_id'), command.get('memory_id'))
            course = await archive.publish(course, text(command.get('request_id')), 'review_started')
            handled_command = True
        if command.get('kind') == 'apply_learning_tools' and course['status'] == 'complete':
            if await self.apply_tools(archive, course, command):
                course = await archive.publish(course, text(command.get('request_id')), 'learning_tools_applied')
            handled_command = True
        if course['status'] == 'running':
            self.services.busy_courses.add(identifier)
        waiting = course['status'] in ('waiting', 'paused', 'failed', 'uncertain') or course['phase'] in ('await_prepare', 'await_framework')
        incoming = command if waiting and not handled_command and command.get('kind') not in ('create', 'pause') else None
        return {'course_id': identifier, 'course': course, 'public': await self.view(archive, course),
                'observation': self.begin_observation(course),
                'command': {**incoming, '_explicit_entry': True} if incoming else None}

    async def dispatch(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        if state.get('route') == 'summary_saved':
            return {'course': course, 'route': 'finish' if course['status'] == 'complete' else 'wait',
                    'command': None, 'public': await self.view(archive, course)}
        if course['status'] in ('waiting', 'paused', 'failed', 'uncertain') or course['phase'] in ('await_prepare', 'await_framework'):
            return {'course': course, 'route': 'wait', 'public': await self.view(archive, course)}
        if self.services.pending_saves() and state.get('job') and state.get('messages'):
            return {'course': course, 'route': 'preparation' if course['phase'] in ('analyse', 'route', 'index') else
                    'guidance' if course['phase'] == 'guide' else 'teaching', 'public': await self.view(archive, course)}
        await to_thread(self.services.catalogue.ensure, course['sources'])
        try:
            current_binding = course['model_revision'] == await to_thread(self.fingerprint, course)
        except (AgentError, RuntimePolicyError):
            current_binding = False
        if not current_binding and await analysis_requests.saved_result(archive, course, self.services.model, state) is None:
            raise AgentError('model_changed')
        if course['status'] in ('waiting', 'paused', 'failed', 'uncertain') or course['phase'] in ('await_prepare', 'await_framework'):
            route = 'wait'
        elif course['phase'] in ('analyse', 'route', 'index'):
            route = 'preparation'
        elif course['phase'] == 'guide':
            route = 'guidance'
        elif course.get('active_note_task'):
            route = 'organizing'
        elif course['phase'] == 'learn':
            route = 'teaching'
        elif course['phase'] == 'review':
            route = 'review'
        else:
            route = 'finish'
        return {'course': course, 'route': route, 'public': await self.view(archive, course)}

    async def wait(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        self.services.busy_courses.discard(state['course_id'])
        if course['status'] == 'waiting' and (course.get('activity_ref') or course['phase'] in ('await_prepare', 'await_framework')):
            await ResourceBudget(archive, course).boundary()
        await (await self.services.monitor(archive, course)).boundary()
        self.services.observer.span(state.get('observation', {}), '节点：等待用户',
                                   {'phase': course['phase']}, {'status': course['status']})
        self.services.observer.finish(state.get('observation', {}), {'public': await self.view(archive, course)})
        # 错误后的新运行携带显式命令，避免重用失败节点已消费的旧resume值。
        entry = state.get('command') or {}
        if entry.get('_explicit_entry') is True:
            command = {key: value for key, value in entry.items() if key != '_explicit_entry'}
        else:
            command = interrupt({'kind': 'learning_wait', 'public': await self.view(archive, course)})
        if isinstance(command, dict) and command.get('kind') == 'apply_learning_tools' and self.applied_tools(course, command):
            return {'course': course, 'public': await self.view(archive, course), 'command': None}
        from .contracts import validate_command
        validate_command(command)
        if command.get('expected_revision') != course['revision']:
            raise AgentError('stale_revision')
        request_id = text(command.get('request_id'), 'invalid_input')
        await self.notes_gate(archive, command)
        if command.get('kind') == 'review_notes':
            return await self.review_notes(archive, course, command)
        if command.get('kind') == 'decide_note_dispute':
            return await self.decide_note_dispute(archive, course, command)
        if command.get('kind') in ('organize_notes', 'defer_note_task'):
            return await self.note_command(archive, course, command)
        saved = (await analysis_requests.saved_result(archive, course, self.services.model, state)
                 if command.get('kind') == 'continue' and not course.get('activity_ref') else None)
        if command.get('kind') in ('continue', 'confirm_retry', 'confirm_resource') and command.get('snapshot_ref'):
            snapshot = await archive.get('monitoring-snapshots', text(command['snapshot_ref']))
            if not snapshot:
                raise AgentError('snapshot_unavailable')
            course['continuation_snapshot'] = command['snapshot_ref']
        if command.get('kind') != 'pause':
            await to_thread(self.services.catalogue.ensure, course['sources'])
            if command.get('kind') != 'apply_model_plan' and saved is None:
                if course['model_revision'] != await to_thread(self.fingerprint, course):
                    raise AgentError('model_changed')
        event = 'user_input_saved'
        if saved is not None:
            course.update(status='running', failure=None)
            await archive.put('control', 'pause', {'requested': False})
            event = 'saved_result_recovery_requested'
        elif command.get('kind') == 'apply_model_plan':
            applied = await request_switch(archive, course, self.services.settings, command)
            event = 'model_plan_applied' if applied else 'model_plan_requested'
        elif command.get('kind') == 'pause':
            course['status'] = 'paused'
        elif command.get('kind') == 'rename':
            course['name'] = text(command.get('name'), 'invalid_input')
        elif command.get('kind') == 'apply_learning_tools':
            await self.apply_tools(archive, course, command)
            event = 'learning_tools_applied'
        elif command.get('kind') == 'start_review':
            if (course['status'] not in ('paused', 'waiting') or course.get('pending_result_ref')
                    or not await charge_settled(archive, course)):
                raise AgentError('review_unavailable')
            await ReviewRound(archive, self.services.memory).start(course, command.get('review_id'), command.get('memory_id'))
            event = 'review_started'
        elif command.get('kind') == 'revise':
            if course['phase'] not in ('guide', 'await_prepare') or course.get('body_authorized'):
                raise AgentError('guide_readonly')
            references = course.get('guide_activity_refs', [])
            target = command.get('activity_id')
            if target not in references:
                raise AgentError('stale_activity')
            index = references.index(target)
            activity = await archive.get('activities', target)
            answer = validate_answer(activity, command.get('answer'))
            attempt_ref = await archive.artifact('attempts', {'activity_id': target, 'answer': answer,
                'at': utc(), 'evidence_kind': 'goal_revision', 'execution_verified': False, 'mastery_claimed': False})
            course['attempt_refs'].append(attempt_ref)
            course['guide_answers'] = course['guide_answers'][:index] + [attempt_ref]
            course['guide_activity_refs'] = references[:index + 1]
            protocol = await archive.get('protocols', activity['protocol_ref'])
            if getattr(self.services.settings, 'registry', None) is not None and course.get('model_plan'):
                if protocol.get('model_binding') != self.model_config(course, 'guide').get('binding'):
                    raise AgentError('model_changed')
            messages = protocol['messages'] + [{'role': 'tool', 'tool_call_id': activity['tool_call_id'],
                                               'content': canonical({'answer': answer, 'saved': True, 'revised': True})}]
            course['protocol_ref'] = await archive.artifact('protocols', {'messages': messages,
                'model_binding': protocol.get('model_binding'), 'input_context': protocol.get('input_context')})
            course.update(phase='guide', status='running', activity_ref=None, goal={})
        elif command.get('kind') in ('recover_resource', 'confirm_resource'):
            if course['status'] not in ('paused', 'failed', 'uncertain', 'waiting'):
                raise AgentError('activity_running')
            budget = ResourceBudget(archive, course)
            if not budget.enabled:
                raise AgentError('resource_authorization_required')
            await budget.release_unsent()
            if command['kind'] == 'confirm_resource':
                if command.get('confirm_possible_charge') is not True:
                    raise AgentError('charge_confirmation_required')
                await budget.retry(command.get('operation_id'), command.get('expected_receipt'), request_id,
                                   resume_confirmation=command.get('confirmation_id'))
            course.update(status='waiting' if course.get('activity_ref') else 'running', failure=None, resource_uncertain=False,
                          resource_recover_only=command['kind'] == 'recover_resource' and not course.get('activity_ref'))
            await archive.put('control', 'pause', {'requested': False})
            event = 'resource_recovery_requested'
        elif course['status'] == 'uncertain':
            if course.get('resource_uncertain'):
                raise AgentError('resource_confirmation_required')
            if command.get('kind') != 'confirm_retry' or command.get('confirm_possible_charge') is not True:
                raise AgentError('charge_confirmation_required')
            receipt = await archive.get('calls', course['uncertain_call'])
            await ResourceBudget(archive, course).confirm(receipt.get('attempt_id'))
            receipt['status'] = 'retry_confirmed'
            await archive.put('calls', course['uncertain_call'], receipt)
            course['status'], course['failure'] = 'running', None
        elif course['status'] in ('paused', 'failed'):
            if command.get('kind') != 'continue':
                raise AgentError('explicit_continue_required')
            course['status'], course['failure'] = (
                'waiting' if course.get('activity_ref') and not course.get('active_note_task') else 'running'), None
            await archive.put('control', 'pause', {'requested': False})
            if course.get('uncertain_call'):
                receipt = await archive.get('calls', course['uncertain_call'])
                if receipt and receipt['status'] == 'failed':
                    await ResourceBudget(archive, course).confirm(receipt.get('attempt_id'))
                    receipt['status'] = 'retry_confirmed'
                    await archive.put('calls', course['uncertain_call'], receipt)
        elif course['phase'] == 'await_prepare':
            if command.get('kind') != 'prepare' or command.get('consent_body') is not True:
                raise AgentError('consent_required')
            capabilities = validate_profile(self.model_config(course).get('runtime_profile'))['runtime']
            available = capabilities['context_tokens'] - capabilities['request_output_tokens']
            course.update(phase='index', status='running', body_authorized=True,
                          analysis_chunk_chars=max(1, (available - estimate_tokens(SYSTEM) - 4096) // 3))
            course['knowledge_environment'] = environment(command.get('knowledge_environment', {}))
            if command.get('learning_tools') is not None:
                policy = await to_thread(self.services.settings.freeze_tools, command['learning_tools'])
                if (course.get('guidance_tools_revision') and course['guidance_tools_revision']
                        != command['learning_tools']['configuration_revision']):
                    raise AgentError('resource_authorization_required')
                course['learning_tools'] = policy
        elif course['phase'] == 'await_framework':
            if command.get('framework_revision') != course.get('framework_revision'):
                raise AgentError('stale_revision')
            if not await charge_settled(archive, course):
                raise AgentError('charge_confirmation_required')
            if command.get('kind') == 'confirm_framework':
                course.update(phase='learn' if course['unit_refs'] else 'review', status='running',
                              activity_ref=None, protocol_ref=None,
                              confirmed_framework_revision=course['framework_revision'])
                event = 'framework_confirmed'
            elif command.get('kind') == 'revise_framework':
                instruction = text(command.get('instruction'), 'invalid_input')
                previous = {'revision': course['framework_revision'], 'unit_refs': list(course['unit_refs'])}
                course['framework_history'].append(previous)
                course.update(phase='route', status='running', route_round=course.get('route_round', 0) + 1,
                              route_instruction=instruction, previous_unit_refs=list(course['unit_refs']),
                              unit_refs=[], covered_concepts=[], activity_ref=None, protocol_ref=None)
                event = 'framework_revision_requested'
            else:
                raise AgentError('explicit_framework_confirmation_required')
        elif course.get('unit_boundary') and not course.get('review_round') and command.get('kind') == 'answer':
            activity = await archive.get('activities', course['activity_ref'])
            if command.get('activity_id') != course['activity_ref']:
                raise AgentError('stale_activity')
            answer = validate_answer(activity, command.get('answer'))
            if answer.get('action') == 'next_unit' and course['unit_index'] + 1 >= len(course['unit_refs']):
                raise AgentError('invalid_input')
            if answer.get('action') == 'complete_course' and course['unit_index'] + 1 < len(course['unit_refs']):
                raise AgentError('invalid_input')
            if answer.get('action') in ('help', 'difficulty', 'dispute'):
                if course.get('protocol_ref'):
                    protocol = await archive.get('protocols', course['protocol_ref'])
                    protocol['messages'].append({'role': 'user', 'content': canonical(answer)})
                    course['protocol_ref'] = await archive.artifact('protocols', protocol)
            else:
                course['unit_index'] += 1
                course.update(unit_activity_count=0, unit_attempt_refs=[], protocol_ref=None)
                if course['unit_index'] >= len(course['unit_refs']):
                    course['phase'] = 'review'
            course.pop('unit_boundary', None)
            course.update(activity_ref=None, status='running')
        elif course.get('review_round'):
            await ReviewRound(archive, self.services.memory).accept(course, command)
            event = 'review_response_saved'
        else:
            if command.get('activity_id') != course.get('activity_ref'):
                raise AgentError('stale_activity')
            activity = await archive.get('activities', course['activity_ref'])
            answer = validate_answer(activity, command.get('answer'))
            if activity['kind'] in ('summary', 'unit_complete') and answer.get('action') == 'decide_dispute':
                return await self.decide_note_dispute(archive, course, {**command, **answer})
            if activity['kind'] in ('summary', 'unit_complete') and answer.get('action') in ('confirm_notes', 'defer_notes'):
                unit = await archive.get('units', course['unit_refs'][course['unit_index']])
                summary = KnowledgeSummary(archive, self.services.memory)
                confirmed = answer['action'] == 'confirm_notes'
                if confirmed:
                    await summary.confirm(course, unit, await self.concepts(archive, course), {**answer, 'request_id': request_id})
                else:
                    preview = await summary.preview(course)
                    if not preview['documents'] or answer.get('proposal_revision') != preview['revision']:
                        raise AgentError('stale_summary')
                    for edit in answer.get('documents', []):
                        prior = next((row for row in preview['documents'] if row['module_id'] == edit.get('module_id')), None)
                        if prior is None:
                            raise AgentError('source_denied')
                        await summary.save_reading_draft(course, prior['module_id'], {
                            'operation_id': identity([request_id, prior['module_id']]),
                            'expected_revision': prior['revision'], 'markdown': edit['markdown']})
                await self.finish_unit_notes(archive, course, activity, confirmed)
                course = await archive.publish(course, request_id, 'unit_notes_confirmed' if confirmed else 'unit_notes_deferred')
                intent = await archive.get('knowledge-review-intents', request_id)
                if intent:
                    await archive.put('knowledge-review-intents', request_id, {**intent, 'status': 'complete'})
                return {'course': course, 'public': await self.view(archive, course), 'command': None,
                        'observation': self.begin_observation(course), 'response': {}, 'job': state.get('job', {})}
            attempt = {'activity_id': course['activity_ref'], 'answer': answer, 'at': utc(),
                       'activity_kind': activity['kind'],
                       'evidence_kind': 'skipped' if answer.get('action') == 'skip' else
                       'help_requested' if answer.get('action') in ('help', 'difficulty', 'dispute') else
                       'recognition' if activity['kind'] == 'choice' else
                       'reading' if activity['kind'] in ('lesson', 'example', 'feedback', 'unit_complete') else 'application',
                       'execution_verified': False, 'mastery_claimed': False}
            attempt_ref = await archive.artifact('attempts', attempt)
            if (course.get('learning_tools', {}).get('memory') is True
                    and attempt['evidence_kind'] == 'application' and activity['kind'] == 'practice'):
                await self.services.memory.change(archive.store, 'attempt-' + attempt_ref, record={
                    'kind': 'experience',
                    'body': answer['text'], 'origin_course_id': course['id'],
                    'scope': {'kind': 'versions', 'versions': course['knowledge_environment']}
                        if course.get('knowledge_environment') else {'kind': 'general', 'versions': {}},
                    'evidence': [{'attempt_id': attempt_ref, 'activity_id': course['activity_ref'], 'text': answer['text']}],
                    'sources': deepcopy(course['sources'])})
            course['attempt_refs'].append(attempt_ref)
            if course['phase'] == 'guide':
                course['guide_answers'].append(attempt_ref)
            else:
                course['unit_attempt_refs'].append(attempt_ref)
            if activity.get('protocol_ref'):
                protocol = await archive.get('protocols', activity['protocol_ref'])
                messages = protocol['messages'] + [{'role': 'tool', 'tool_call_id': activity['tool_call_id'],
                                                   'content': canonical({'answer': answer, 'saved': True, 'attempt_id': attempt_ref})}]
            else:
                protocol = {'model_binding': self.model_config(course, 'teach').get('binding'), 'input_context': None}
                messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user',
                    'content': canonical({'knowledge_notes_question': answer, 'attempt_id': attempt_ref})}]
            course['protocol_ref'] = await archive.artifact('protocols', {'messages': messages,
                'model_binding': protocol.get('model_binding'), 'input_context': protocol.get('input_context')})
            if course['phase'] == 'learn':
                course['unit_activity_count'] += 1
                blocked = answer.get('action') in ('help', 'difficulty', 'dispute') or (
                    answer.get('action') != 'skip' and answer.get('selected') is not None
                    and activity.get('correct_option_id') is not None and answer.get('selected') != activity['correct_option_id'])
                course['consecutive_obstacles'] = course.get('consecutive_obstacles', 0) + 1 if blocked else 0
            course['activity_ref'] = None
            course['status'] = 'running'
            if course.get('pending_model_plan'):
                await activate_pending(archive, course, self.services.settings)
                event = 'model_plan_applied'
        if course['status'] == 'running':
            course['run_id'] = str(uuid.uuid4())
        course = await archive.publish(course, request_id, event)
        if course['status'] == 'running':
            self.services.busy_courses.add(state['course_id'])
        return {'course': course, 'public': await self.view(archive, course), 'command': None,
                'observation': self.begin_observation(course), 'response': {}, 'job': state.get('job', {})}

    async def plan(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        correction = course.get('correction_request')
        context, recovery_state, recovery_course = None, state, course
        if correction:
            context = await archive.get('correction-requests', correction['context_ref'])
            operation = operation_for(course['phase'])
            if (not context or context['source_receipt'] != correction['source_receipt']
                    or context['model_revision'] != course['model_revision']
                    or context['job']['operation'] != operation
                    or context['job']['model_binding'] != course['model_plan']['roles'][operation]['binding']
                    or analysis_requests.call_key(context['job'], context['messages']) != correction['receipt']):
                raise AgentError('request_context_changed')
            recovery_state = {**state, 'job': context['job'], 'messages': context['messages']}
            recovery_course = {**course, 'uncertain_call': correction['receipt']}
        saved = await analysis_requests.saved_result(archive, recovery_course, self.services.model, recovery_state)
        if saved and correction and saved['response']['receipt'] != correction['receipt']:
            saved = None
        if saved is not None:
            try:
                valid = course['model_revision'] == await to_thread(self.fingerprint, course)
            except (AgentError, RuntimePolicyError):
                valid = False
            if not valid:
                saved['job']['recovery_only'] = True
            recovered = await self.call({**state, **saved}, runtime)
            return {**saved, **recovered, 'course': course}
        if course.get('pending_result_ref'):
            raise AgentError('request_context_changed')
        await to_thread(self.services.catalogue.ensure, course['sources'])
        if context:
            return {'course': course, 'job': context['job'], 'messages': context['messages'], 'route': 'model'}
        if course['phase'] in ('analyse', 'route', 'guide', 'learn'):
            keys = [course.get('uncertain_call')]
            previous_job, previous_messages = state.get('job', {}), state.get('messages')
            if previous_job.get('base_key') and previous_messages and previous_job.get('operation') == operation_for(course['phase']):
                keys.append(analysis_requests.call_key(previous_job, previous_messages))
            for key in dict.fromkeys(key for key in keys if key):
                receipt = await archive.get('calls', key)
                if not receipt:
                    continue
                dismissed = course.get('dismissed_calls', {}).get(key)
                if dismissed:
                    if receipt.get('status') != 'failed' or identity(receipt) != dismissed:
                        raise AgentError('request_context_changed')
                    continue
                status = receipt.get('status')
                pending = status in ('started', 'uncertain', 'retry_confirmed', 'failed')
                unapplied = status == 'complete' and key not in course.get('applied_receipts', [])
                if not pending and not unapplied:
                    continue
                context = await analysis_requests.recovery_context(archive, course, receipt, key)
                binding = ((course.get('model_plan') or {}).get('roles', {})
                           .get(operation_for(course['phase']), {}).get('binding'))
                if context and context['job'].get('model_binding') == binding:
                    if unapplied:
                        await self.settle_model_budget(archive, course, receipt['response'])
                        return {**context, 'course': course, 'response': {**receipt['response'], 'receipt': key}, 'route': 'apply'}
                    if status == 'retry_confirmed':
                        if course.get('continuation_snapshot'):
                            reference = await archive.get('monitoring-snapshots', course['continuation_snapshot'])
                            if not reference:
                                raise AgentError('snapshot_unavailable')
                            context['messages'].append({'role': 'user', 'content': canonical({
                                'unfinished_reference': reference, 'instruction': '本人选用的未完成片段，仅作续接参考。'})})
                        self.freeze_request(context['job'], context['messages'], course)
                        replacement = analysis_requests.call_key(context['job'], context['messages'])
                        if replacement != key:
                            course.setdefault('retry_replacements', {})[key] = replacement
                            if course.get('uncertain_call') == key:
                                course['uncertain_call'] = replacement
                            course = await archive.publish(course, identity([key, replacement]), 'retry_request_frozen')
                    return {**context, 'course': course, 'route': 'model'}
                if status in ('started', 'uncertain', 'retry_confirmed', 'failed') or unapplied:
                    return {'course': course, 'job': {'base_key': key},
                            'response': {'error': 'request_uncertain', 'receipt': key}, 'route': 'notice'}
        if course.get('active_note_task'):
            return await self.plan_notes(archive, course)
        config = self.model_config(course)
        runtime_values = validate_profile(config.get('runtime_profile'))['runtime']
        available = runtime_values['context_tokens'] - runtime_values['request_output_tokens']
        budget = available - estimate_tokens(SYSTEM) - estimate_tokens(tools_for('teach')) - 2048
        if budget <= 0:
            raise AgentError('capacity_configuration_required')
        phase = course['phase']
        payload = {'goal': course['goal'], 'unit_activity_count': course['unit_activity_count']}
        targets = []
        if phase == 'guide':
            payload['catalogue'] = course['sources']
            payload['guide_answers'] = [await archive.get('attempts', key) for key in course['guide_answers']]
            operation = 'guide'
            targets = ['guide-' + str(len(course['guide_answers']))]
        elif phase == 'analyse':
            operation = 'analyse'
            sections = await to_thread(self.services.catalogue.analysis_sections,
                                       course['sources'], course['analysis_chunk_chars'])
            remaining = [item for item in sections if item['section_id'] not in course['analysis_done']]
            course['preparation'] = {'analysed': len(course['analysis_done']), 'total': len(sections)}
            if not remaining:
                course['phase'] = 'route'
                await ResourceBudget(archive, course).boundary()
                course = await archive.publish(course, identity([course['id'], 'analysis_complete']), 'analysis_complete')
                return {'course': course, 'route': 'phase_complete'}
            selected = []
            for item in remaining[:1]:
                candidate = {**item, 'remaining_cursor': course['analysis_cursors'].get(item['section_id'], '')}
                if selected and estimate_tokens([*selected, candidate]) > budget:
                    break
                if estimate_tokens(candidate) > budget:
                    raise AgentError('capacity_configuration_required')
                selected.append(candidate)
            payload['sections'] = selected
            payload['source_title_prefix'] = input_projection.title_prefix(course['sources'])
            targets = [item['section_id'] + '|' + item['remaining_cursor'] for item in selected]
        elif phase == 'route':
            operation = 'route'
            concepts = await self.concepts(archive, course)
            remaining = [item for item in concepts if item['id'] not in course['covered_concepts']]
            if not remaining:
                course['unit_refs'] = await self.ordered_units(archive, course['unit_refs'])
                course.update(phase='await_framework', status='waiting',
                              framework_revision=course.get('route_round', 0) + 1)
                course['activity_ref'] = await archive.artifact('activities', {
                    'kind': 'framework', 'title': '确认完整课程框架',
                    'body': '可调整顺序、单元拆合与深浅；确认后才开始授课。',
                    'framework_revision': course['framework_revision']})
                if course['activity_ref'] not in course['activity_refs']:
                    course['activity_refs'].append(course['activity_ref'])
                course = await archive.publish(course, identity([course['id'], 'route_complete']), 'route_complete')
                return {'course': course, 'route': 'phase_complete'}
            selected = []
            for item in remaining:
                if selected and estimate_tokens([*selected, item]) > budget:
                    break
                if estimate_tokens(item) > budget:
                    raise AgentError('capacity_configuration_required')
                selected.append(item)
            payload['concepts'] = selected
            payload['knowledge_index'] = [{key: item[key] for key in ('id', 'title', 'prerequisites')} for item in concepts]
            payload['known_concepts'] = [{'id': item['id'], 'title': item['title']} for item in concepts]
            payload['covered_concept_ids'] = list(course['covered_concepts'])
            if course.get('route_instruction'):
                payload['framework_adjustment'] = course['route_instruction']
                payload['previous_framework'] = [await archive.get('units', key)
                                                 for key in course.get('previous_unit_refs', [])]
            targets = [item['id'] for item in selected]
        else:
            operation = 'teach'
            unit_id = course['review_round']['unit_id'] if course.get('review_round') else course['unit_refs'][course['unit_index']]
            unit = await archive.get('units', unit_id)
            payload['unit'] = unit
            payload['concepts'] = [row for row in await self.concepts(archive, course) if row['id'] in unit['concept_ids']]
            payload['recent_attempts'] = [await archive.get('attempts', key) for key in course['attempt_refs'][-4:]]
            payload['last_attempt_id'] = course['attempt_refs'][-1] if course.get('attempt_refs') else None
            payload['consecutive_obstacles'] = course.get('consecutive_obstacles', 0)
            if course.get('knowledge_verification'):
                payload['knowledge_verification'] = course['knowledge_verification']['issue']
            if not course.get('review_round'):
                payload['knowledge_notes'] = await KnowledgeSummary(archive, self.services.memory).context(course)
                payload['knowledge_notes']['unit_knowledge'] = deepcopy(payload['concepts'])
            targets = [str(course['unit_index']), str(course['unit_activity_count'])]
            if course.get('knowledge_verification'):
                targets.append(course['knowledge_verification']['request_id'])
            if course.get('review_round'):
                try:
                    payload.update(await ReviewRound(archive, self.services.memory).payload(course))
                except AgentError as error:
                    if error.category != 'memory_context_changed':
                        raise
                    await ReviewRound(archive, self.services.memory).withdraw(course)
                    course = await archive.publish(course,
                        identity([course['id'], course['revision'], 'review_withdrawn']), 'paused')
                    return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
                targets.append(course['review_round']['review_id'])
                targets.append(course['review_round']['attempt_ref'])
            if course.get('learning_tools', {}).get('enabled'):
                payload['teaching_evidence'] = await Evidence(archive, self.services).context(
                    course, unit, await self.concepts(archive, course))
                course = await archive.publish(course, identity(['evidence_ready', course['id'], payload]), 'evidence_ready')
        base_key = identity([course['id'], operation, targets, course['model_revision']])
        if operation == 'route' and course.get('route_round'):
            base_key = identity([base_key, 'framework_revision', course['route_round']])
        protocol = await archive.get('protocols', course['protocol_ref']) if course.get('protocol_ref') and operation in ('guide', 'teach') else None
        system = SYSTEM
        if operation == 'teach' and course.get('learning_tools', {}).get('enabled'):
            system = SYSTEM.replace('不开放代码、Shell、联网、任意文件工具。', '仅使用本次提供的教学及已授权补课工具。')
            system += '\n教学证据按笔记、转录、网页和个人记忆区分出处。先核原课转录，再按授权联网补充，引用使用已登记标识。'
        messages = protocol['messages'] if protocol else [{'role': 'system', 'content': system}]
        messages = [*messages, {'role': 'user', 'content': canonical({'operation': operation, 'payload': payload,
                    'capacity_is_estimated': True, 'remaining_input_tokens_estimate': budget})}]
        context = None
        if operation in ('analyse', 'route', 'teach'):
            messages, context = input_projection.messages(system, operation, payload, budget,
                protocol['messages'] if protocol else None, (protocol or {}).get('input_context'))
        if course.get('continuation_snapshot'):
            snapshot = await archive.get('monitoring-snapshots', course['continuation_snapshot'])
            if snapshot is None:
                raise AgentError('snapshot_unavailable')
            messages.append({'role': 'user', 'content': canonical({'unfinished_reference': snapshot,
                'instruction': '本人选用的未完成片段，仅作续接参考，核对已有成果后继续。'})})
        job = {'operation': operation, 'payload': payload,
                'base_key': base_key, 'targets': targets, 'correction': 0,
                'request_format': input_projection.FORMAT, 'input_context': context,
                'model_binding': config.get('binding')}
        if operation == 'teach':
            job['teaching_contract'] = 1
            if context is not None:
                context['memory_policy_allowed'] = bool(course.get('learning_tools', {}).get('memory'))
                context['knowledge_environment'] = deepcopy(course.get('knowledge_environment', {}))
        job['tool_definitions'] = tools_for(operation, course['learning_tools'], bool(course.get('review_round')))
        if course.get('knowledge_verification'):
            job['tool_definitions'] = [tool for tool in job['tool_definitions'] if tool['function']['name'] in
                ('search_notes', 'read_source', 'search_web', 'fetch_web', 'collect_summary')]
        self.freeze_request(job, messages, course)
        return {'course': course, 'job': job, 'messages': messages, 'route': 'model'}

    def freeze_request(self, job, messages, course):
        if job.get('request_format') != input_projection.FORMAT:
            raise AgentError('learning_state_invalid')
        if hasattr(self.services.model, 'prepare'):
            prepared = self.services.model.prepare(messages, self.job_tools(job), job['operation'], course)
        else:
            configuration = self.model_config(course, job['operation'])
            if configuration['mode'] != 'mock':
                raise AgentError('request_context_missing')
            prepared = {'mode': 'mock', 'operation': job['operation'], 'options': {},
                'evidence': request_evidence(messages, self.job_tools(job), configuration.get('binding'), {},
                                            configuration.get('base_url'), configuration.get('model'))}
        job['prepared_request'] = prepared

    async def plan_notes(self, archive, course):
        task, payload = await NoteTasks(archive, self.services).payload(course)
        source_ids = {key for chapter in task['context']['outline'] for unit in chapter['chapters']
                      if unit['unit_id'] == task['unit_id'] for key in unit['source_ids']}
        payload['source_bodies'] = [{'source_role': 'selected_course_material', 'source': source,
                                    'markdown': await to_thread(self.services.catalogue.read, source)}
            for source in course['sources'] if source['id'] in source_ids]
        messages = [{'role': 'system', 'content': NOTES_SYSTEM},
                    {'role': 'user', 'content': canonical({'note_task': payload})}]
        memory_bindings = [{'id': row['memory_id'], 'revision': row['memory_revision']}
                           for row in payload['source_evidence'] if row.get('kind') == 'memory']
        job = {'operation': 'teach', 'payload': {'note_task': payload},
               'base_key': identity([task['id'], task['generation'], course['model_revision']]),
               'targets': [task['id']], 'correction': 0, 'request_format': input_projection.FORMAT,
               'input_context': {'format': input_projection.FORMAT, 'resources': {}, 'literal_markers': [],
                   'review_memory_bindings': memory_bindings,
                   'knowledge_environment': deepcopy(course.get('knowledge_environment', {})),
                   'memory_policy_allowed': bool(course.get('learning_tools', {}).get('enabled')
                       and course.get('learning_tools', {}).get('memory'))},
               'teaching_contract': 1, 'note_task': task['id'],
               'model_binding': self.model_config(course, 'teach').get('binding'),
               'tool_definitions': [*task['tool_definitions'], note_finish_tool(),
                   *[tool for tool in tools_for('teach', course.get('learning_tools'))
                     if tool['function']['name'] in ('read_source', 'search_notes', 'search_web', 'fetch_web')]]}
        self.freeze_request(job, messages, course)
        return {'course': course, 'job': job, 'messages': messages, 'route': 'model'}

    async def note_command(self, archive, course, command):
        operation = text(command.get('request_id'), 'invalid_input')
        decision = await archive.get('note-task-decisions', operation)
        if decision and decision['command'] != command:
            raise AgentError('operation_conflict')
        committed = decision and course and (decision['status'] == 'complete' or course.get('last_commit') == operation)
        if committed or decision and decision['status'] == 'prepared':
            if not committed:
                course = await archive.publish(decision['course'], operation, 'note_task_decided')
            await archive.put('note-task-decisions', operation, {**decision, 'status': 'complete'})
            intent = await archive.get('knowledge-review-intents', operation)
            if intent:
                await archive.put('knowledge-review-intents', operation, {**intent, 'status': 'complete'})
            return {'course_id': course['id'], 'course': course, 'route': 'note_command', 'command': None,
                    'response': {}, 'job': {}, 'public': await self.view(archive, course), 'observation': self.begin_observation(course)}
        if (not course or course['revision'] != command.get('expected_revision')
                or course['status'] not in ('waiting', 'paused', 'failed', 'complete')
                or course.get('review_round') or course.get('pending_result_ref')
                or self.services.pending_saves() or not await charge_settled(archive, course)):
            raise AgentError('activity_running')
        await archive.put('note-task-decisions', operation, {'command': deepcopy(command), 'status': 'pending'})
        tasks = NoteTasks(archive, self.services)
        if command['kind'] == 'defer_note_task':
            task = await tasks.defer(course)
            task['suspended_run'] = {key: course.pop(key) for key in ('correction_request', 'uncertain_call') if key in course}
            await archive.put('note-tasks', task['id'], task)
            await (await self.services.monitor(archive, course)).pause_correction()
            if task.get('return'):
                course.update(task['return'])
            else:
                await self.finish_unit_notes(archive, course, {}, False)
        else:
            if course.get('active_note_task'):
                raise AgentError('activity_running')
            task = await tasks.get(text(command.get('task_id'), 'invalid_input'))
            feedback = None
            if 'feedback' in command:
                feedback = {'text': text(command['feedback'], 'invalid_input'),
                            'proposal_revision': text(command.get('proposal_revision'), 'invalid_input'),
                            'operation_id': operation, 'origin': 'user'}
                if feedback['proposal_revision'] != (await tasks.summary.preview(course))['revision']:
                    raise AgentError('stale_summary')
            if task['status'] == 'proposed':
                view = await tasks.summary.preview(course)
                if command.get('proposal_revision') != view['revision']:
                    raise AgentError('stale_summary')
                if not any(row['id'] == task['id'] and row['repairable'] for row in view['tasks']):
                    raise AgentError('activity_running')
            elif task['status'] not in ('queued', 'deferred'):
                raise AgentError('activity_running')
            await tasks.restart(course, task, command['request_id'], review_feedback=feedback)
            saved_feedback = await archive.get('knowledge-feedback-drafts', 'current')
            if feedback and saved_feedback and saved_feedback['text'] == feedback['text']:
                await archive.put('knowledge-feedback-drafts', 'current', {**saved_feedback, 'status': 'submitted'})
            course.update(active_note_task=task['id'], status='running', failure=None)
        await archive.put('control', 'pause', {'requested': False})
        await archive.put('note-task-decisions', operation, {'command': deepcopy(command), 'status': 'prepared', 'course': deepcopy(course)})
        course = await archive.publish(course, text(command.get('request_id'), 'invalid_input'), 'note_task_decided')
        await archive.put('note-task-decisions', operation, {'command': deepcopy(command), 'status': 'complete'})
        intent = await archive.get('knowledge-review-intents', command['request_id'])
        if intent:
            await archive.put('knowledge-review-intents', command['request_id'], {**intent, 'status': 'complete'})
        return {'course_id': course['id'], 'course': course, 'route': 'note_command', 'command': None,
                'response': {}, 'job': {}, 'public': await self.view(archive, course), 'observation': self.begin_observation(course)}

    @staticmethod
    def job_tools(job):
        if not isinstance(job.get('tool_definitions'), list):
            raise AgentError('request_context_missing')
        return job['tool_definitions']

    async def review_notes(self, archive, course, command):
        if course.get('revision') != command.get('expected_revision') or course.get('status') not in ('waiting', 'paused', 'complete'):
            raise AgentError('stale_revision')
        references, index = course.get('unit_refs', []), course.get('unit_index', 0)
        unit = await archive.get('units', references[index]) if 0 <= index < len(references) else {}
        await KnowledgeSummary(archive, self.services.memory).confirm(course, unit,
            await self.concepts(archive, course), command, independent=True)
        activity = await archive.get('activities', course['activity_ref']) if course.get('activity_ref') else None
        pending = await KnowledgeSummary(archive, self.services.memory).pending(course)
        if (activity and 0 <= index < len(references) and activity['kind'] in ('summary', 'unit_complete') and not course.get('review_round')
                and not any(references[index] in row['unit_ids'] for row in pending)):
            await self.finish_unit_notes(archive, course, activity, True)
        course = await archive.publish(course, command['request_id'], 'knowledge_notes_confirmed')
        intent = await archive.get('knowledge-review-intents', command['request_id'])
        if intent:
            await archive.put('knowledge-review-intents', command['request_id'], {**intent, 'status': 'complete'})
        return {'course_id': course['id'], 'course': course, 'command': None, 'route': 'summary_saved',
                'public': await self.view(archive, course), 'observation': self.begin_observation(course)}

    async def finish_unit_notes(self, archive, course, activity, confirmed):
        if activity.get('protocol_ref') and activity.get('tool_call_id'):
            protocol = await archive.get('protocols', activity['protocol_ref'])
            protocol['messages'].append({'role': 'tool', 'tool_call_id': activity['tool_call_id'],
                'content': canonical({'knowledge_notes_confirmed': confirmed, 'proposal_saved': True})})
            course['protocol_ref'] = await archive.artifact('protocols', protocol)
        unit_id = course['unit_refs'][course['unit_index']]
        if unit_id not in course['completed_units']:
            course['completed_units'].append(unit_id)
        projection = await KnowledgeSummary(archive, self.services.memory).projection(course)
        boundary = {'kind': 'unit_boundary', 'title': '本单元知识笔记已保存' if confirmed else '本单元整理草稿已保存',
                    'body': '可以阅读知识笔记或继续下一单元。' if confirmed else '可继续学习，稍后集中审阅知识笔记。',
                    'summary_confirmed': confirmed, 'next_unit_title': projection['next_unit_title'], 'references': []}
        course.update(unit_boundary=True, status='waiting', activity_ref=await archive.artifact('activities', boundary))
        course['activity_refs'].append(course['activity_ref'])

    async def decide_note_dispute(self, archive, course, command):
        if (course.get('revision') != command.get('expected_revision')
                or course.get('status') not in ('waiting', 'paused', 'complete') or course.get('pending_result_ref')
                or course.get('review_round') or course.get('knowledge_verification')
                or not await charge_settled(archive, course)):
            raise AgentError('activity_running')
        issue = await KnowledgeSummary(archive, self.services.memory).decide_dispute(course, command)
        if command['decision'] == 'verify':
            if issue.get('unit_id') not in course['unit_refs']:
                raise AgentError('source_denied')
            returning = {key: deepcopy(course[key]) for key in ('phase', 'status', 'protocol_ref', 'activity_ref',
                'unit_index', 'unit_activity_count', 'unit_attempt_refs', 'unit_boundary') if key in course}
            course['knowledge_verification'] = {'issue': issue, 'return': returning, 'request_id': command['request_id']}
            tasks = NoteTasks(archive, self.services)
            held = [task for task in [await tasks.get(key) for key in course.get('note_task_refs', [])]
                    if issue['id'] in task.get('dispute_ids', []) and (task['status'] == 'deferred'
                        or task['status'] == 'queued'
                        and task['generation'] == identity([task['id'], command['request_id']]))]
            if len(held) > 1:
                raise AgentError('operation_conflict')
            if held:
                await tasks.restart(course, held[0], command['request_id'])
            course.update(phase='learn', status='running', activity_ref=None, protocol_ref=None,
                unit_index=course['unit_refs'].index(issue['unit_id']))
        course = await archive.publish(course, command['request_id'], 'knowledge_dispute_decided')
        intent = await archive.get('knowledge-review-intents', command['request_id'])
        if intent:
            await archive.put('knowledge-review-intents', command['request_id'], {**intent, 'status': 'complete'})
        return {'course': course, 'public': await self.view(archive, course), 'command': None,
            'response': {}, 'job': {}, 'observation': self.begin_observation(course)}

    @staticmethod
    async def notes_gate(archive, command=None):
        if (command or {}).get('kind') != 'pause':
            offset = 0
            while True:
                edits = await archive.store.asearch(archive.namespace('knowledge-proposal-edits'), limit=100, offset=offset)
                if any(row.value['status'] == 'pending' for row in edits):
                    raise AgentError('summary_save_pending')
                if len(edits) < 100:
                    break
                offset += len(edits)
        offset = 0
        while True:
            rows = await archive.store.asearch(archive.namespace('knowledge-review-intents'), limit=100, offset=offset)
            for row in rows:
                if (row.value['status'] == 'pending' and (command or {}).get('kind') != 'pause'
                        and row.key != (command or {}).get('request_id')):
                    raise AgentError('summary_save_pending')
            if len(rows) < 100:
                return
            offset += len(rows)

    async def concepts(self, archive, course):
        result = []
        for references in course['analysis_refs'].values():
            for key in references:
                record = await archive.get('analyses', key)
                result.extend(record['concepts'])
        return result

    async def call(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        await self.notes_gate(archive)
        job = state['job']
        await ResourceBudget(archive, course).release_unsent()
        binding = job.get('model_binding')
        key = analysis_requests.call_key(job, state['messages'])
        receipt = await archive.get('calls', key)
        if receipt and receipt.get('status') != 'complete' and receipt.get('attempt_id'):
            saved = await archive.get('model-attempt-results', receipt['attempt_id'])
            attempt = await archive.get('model-attempts', receipt['attempt_id'])
            cached = getattr(self.services.model, 'cached', lambda *_: None)(receipt['attempt_id'],
                (job.get('prepared_request') or {}).get('evidence', {}).get('fingerprint'))
            if cached is not None and attempt and attempt.get('receipt') == key:
                recovered = {**cached, 'receipt': key, 'attempt_id': receipt['attempt_id']}
                saved = {'attempt_id': receipt['attempt_id'], 'status': 'complete', 'response': recovered,
                         'usage': normalize_usage(recovered.get('usage'))}
                await archive.put('model-attempt-results', receipt['attempt_id'], saved)
            if (saved and saved.get('status') == 'complete' and attempt and attempt.get('receipt') == key
                    and receipt.get('model_binding') == binding):
                receipt = {**receipt, 'status': 'complete', 'response': saved['response']}
                await archive.put('calls', key, receipt)
        if receipt and receipt['status'] == 'complete':
            await self.settle_model_budget(archive, course, receipt['response'])
            await self.saved_model(archive, course, receipt['response'])
            return {'response': {**receipt['response'], 'receipt': key}, 'route': 'apply'}
        if receipt and receipt['status'] not in ('retry_confirmed',):
            ledger = await archive.get('resource_budget', 'current', {})
            if ledger.get('operations', {}).get(receipt.get('attempt_id'), {}).get('not_sent'):
                receipt = {**receipt, 'status': 'retry_confirmed'}
                await archive.put('calls', key, receipt)
            else:
                return {'response': {'error': 'request_uncertain', 'receipt': key,
                                     'attempt_id': receipt.get('attempt_id')}, 'route': 'notice'}
        await to_thread(self.services.catalogue.ensure, course['sources'])
        if course['model_revision'] != await to_thread(self.fingerprint, course):
            raise AgentError('model_changed')
        if binding != self.model_config(course, job['operation']).get('binding'):
            raise AgentError('model_changed')
        if job.get('note_task'):
            task = await NoteTasks(archive, self.services).get(job['note_task'])
            await NoteTasks(archive, self.services).validate(course, task)
            _, current = await self.services.mcp.definitions(self.services.mcp.workspace(task))
            if current != task['binding']:
                raise AgentError('mcp_changed')
            context = job.get('input_context') or {}
            if context.get('review_memory_bindings') and (
                    not (course.get('learning_tools', {}).get('enabled') and course.get('learning_tools', {}).get('memory'))
                    or course.get('knowledge_environment', {}) != context.get('knowledge_environment', {})):
                return {'response': {'error': 'memory_context_changed'}, 'route': 'notice'}
        monitor = await self.services.monitor(archive, course)
        if monitor.status().get('unsaved'):
            await monitor.flush()
        control = await archive.get('control', 'pause', {})
        if control.get('requested') or monitor.status().get('waiting'):
            return {'response': {'error': 'monitoring_waiting' if monitor.status().get('waiting') else 'paused'}, 'route': 'notice'}
        if course.get('learning_tools', {}).get('enabled'):
            try:
                if course.get('review_round'):
                    await ReviewRound(archive, self.services.memory).payload(course)
                refreshed = await Evidence(archive, self.services).refresh_messages(state['messages'], job.get('input_context'))
            except AgentError as error:
                if error.category == 'memory_context_changed' and course.get('review_round'):
                    await ReviewRound(archive, self.services.memory).withdraw(course)
                    await archive.publish(course, identity([job['base_key'], 'review_withdrawn']), 'paused')
                    return {'response': {'error': 'paused'}, 'route': 'notice'}
                return {'response': {'error': error.category}, 'route': 'notice'}
            if refreshed != state['messages']:
                if receipt:
                    return {'response': {'error': 'memory_context_changed'}, 'route': 'notice'}
                correction = course.get('correction_request')
                previous_key = key
                job = deepcopy(job)
                self.freeze_request(job, refreshed, course)
                state = {**state, 'job': job, 'messages': refreshed}
                key = analysis_requests.call_key(job, refreshed)
                if correction and correction['receipt'] == previous_key:
                    context = await archive.get('correction-requests', correction['context_ref'])
                    if not context or context['source_receipt'] != correction['source_receipt']:
                        raise AgentError('request_context_changed')
                    course = await self.prepare_correction(archive, course, context['source_receipt'],
                                                           job, refreshed, context['category'],
                                                           continuation=context.get('continuation', False))
                receipt = await archive.get('calls', key)
                if receipt:
                    if receipt['status'] == 'complete':
                        await self.settle_model_budget(archive, course, receipt['response'])
                        return {'response': {**receipt['response'], 'receipt': key}, 'route': 'apply',
                                'job': job, 'messages': refreshed}
                    return {'response': {'error': 'request_uncertain', 'receipt': key}, 'route': 'notice'}
        if course.get('resource_recover_only'):
            return {'response': {'error': 'paused'}, 'route': 'notice'}
        try:
            if self.model_config(course, job['operation'])['mode'] != 'mock':
                ensure_request_budget(state['messages'], validate_profile(self.model_config(course, job['operation']).get('runtime_profile')),
                                      self.job_tools(job))
        except (RuntimePolicyError, RequestBudgetError):
            return {'response': {'error': 'capacity_configuration_required'}, 'route': 'notice'}
        context = analysis_requests.receipt_context(job, course['model_revision'])
        configuration = self.model_config(course, job['operation'])
        if configuration.get('runtime_profile'):
            context['runtime_profile'] = validate_profile(configuration.get('runtime_profile'))
        attempt_id = str(uuid.uuid4())
        attempt_refs = [*(receipt or {}).get('attempt_refs', []), attempt_id]
        evidence = (job.get('prepared_request') or {}).get('evidence')
        if evidence is None:
            evidence = request_evidence(state['messages'], self.job_tools(job), binding, {},
                                        configuration.get('base_url'), configuration.get('model'))
        budget = ResourceBudget(archive, course)
        amounts = {'model_requests': 1}
        try:
            await budget.reserve(attempt_id, amounts, evidence)
        except AgentError as error:
            return {'response': {'error': error.category}, 'route': 'notice', 'job': job, 'messages': state['messages']}
        await archive.put('model-attempts', attempt_id, {'attempt_id': attempt_id, 'receipt': key,
            'at': utc(), 'status': 'started', 'request': evidence})
        context.update(attempt_refs=attempt_refs, attempt_id=attempt_id)
        await archive.put('calls', key, {'status': 'started', 'operation': job['operation'],
                                       'model_binding': binding, 'input': state['messages'], 'at': utc(), **context})
        started = datetime.now(timezone.utc)
        try:
            parameters = {'course': course} if getattr(self.services.settings, 'registry', None) is not None else {}
            if hasattr(self.services.model, 'prepare') and job.get('prepared_request'):
                parameters['prepared'] = job['prepared_request']
                parameters.update(monitor=monitor, attempt_id=attempt_id, on_send=lambda: self.sending(archive, course, budget, attempt_id))
            else:
                await self.sending(archive, course, budget, attempt_id)
            response = await self.services.model.complete(state['messages'], self.job_tools(job),
                                                          job['operation'], job['payload'], **parameters)
        except AgentError as error:
            uncertain = error.category in ('request_uncertain', 'request_interrupted')
            ledger = await archive.get('resource_budget', 'current', {})
            sent = ledger['operations'][attempt_id].get('sent') is True
            category = 'request_uncertain' if uncertain and sent else error.category
            response = {'error': category, 'receipt': key, 'attempt_id': attempt_id}
            await archive.put('model-attempt-results', attempt_id, {'attempt_id': attempt_id,
                'status': 'uncertain' if uncertain and sent else 'failed', 'category': category})
            await archive.put('calls', key, {'status': 'uncertain' if uncertain and sent else 'failed',
                                           'operation': job['operation'], 'category': category,
                                           'model_binding': binding,
                                           'input': state['messages'], 'at': utc(), **context})
            if sent:
                await budget.settle(attempt_id, {'model_requests': 1, 'model_input_tokens': None, 'model_output_tokens': None},
                                    uncertain=uncertain, failure=category)
            else:
                await budget.release_unsent()
            monitor.finish(attempt_id, failed=not uncertain, incomplete=uncertain and sent)
            await monitor.flush()
            return {'response': response, 'route': 'notice', 'job': job, 'messages': state['messages']}
        response['receipt'] = key
        response['attempt_id'] = attempt_id
        await archive.put('model-attempt-results', attempt_id, {'attempt_id': attempt_id,
            'status': 'complete', 'response': deepcopy(response), 'usage': normalize_usage(response.get('usage'))})
        await archive.put('calls', key, {'status': 'complete', 'response': response,
                                       'operation': job['operation'], 'model_binding': binding,
                                       'input': state['messages'], 'at': utc(), **context})
        await self.settle_model_budget(archive, course, response)
        await self.saved_model(archive, course, response)
        self.services.observer.span(state['observation'], job['operation'],
                                   evidence,
                                   response, parent=state['observation']['root_id'], run_type='llm', started=started)
        return {'response': response, 'route': 'apply', 'job': job, 'messages': state['messages']}

    async def sending(self, archive, course, budget, attempt_id):
        monitor = await self.services.monitor(archive, course)
        control = await archive.get('control', 'pause', {})
        if control.get('requested') or monitor.status().get('waiting') or monitor.status().get('unsaved'):
            raise AgentError('monitoring_waiting')
        await budget.sent(attempt_id)

    async def saved_model(self, archive, course, response):
        monitor = await self.services.monitor(archive, course)
        monitor.finish(response.get('attempt_id'))
        await monitor.flush()
        getattr(self.services.model, 'acknowledge', lambda *_: None)(response.get('attempt_id'))

    async def settle_model_budget(self, archive, course, response):
        budget = ResourceBudget(archive, course)
        ledger = await archive.get('resource_budget', 'current', {})
        attempt_id = response.get('attempt_id')
        row = ledger.get('operations', {}).get(attempt_id)
        if row is None:
            return
        normalized = normalize_usage(response.get('usage'))
        actual = {'model_requests': 1}
        for resource, field in (('model_input_tokens', 'input_tokens'), ('model_output_tokens', 'output_tokens')):
            actual[resource] = normalized[field] if normalized['valid'] else None
        await budget.settle(attempt_id, actual, usage=response.get('usage'))

    async def record_usage(self, archive, course, response):
        """按不可变调用收据记账，未知用量保持未知，不伪造零token。"""
        receipt = response.get('receipt')
        if not receipt:
            return
        attempt_id = response.get('attempt_id')
        existing = next((item for item in course['usage'] if (
            item.get('attempt_id') == attempt_id if attempt_id else item.get('receipt') == receipt)), None)
        if existing is not None and existing.get('usage'):
            return
        if 'usage' in response:
            usage = response['usage']
        else:
            stored = await archive.get('calls', receipt, {})
            usage = stored.get('response', response).get('usage', {})
        if existing is None:
            stored = await archive.get('calls', receipt, {})
            course['usage'].append({'receipt': receipt, 'usage': deepcopy(usage),
                **({'attempt_id': attempt_id} if attempt_id else {}),
                **{name: deepcopy(stored[name]) for name in ('operation', 'model_binding') if name in stored}})
        elif usage:
            existing['usage'] = deepcopy(usage)

    async def notice(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        await (await self.services.monitor(archive, course)).pause_correction()
        error = state['response']['error']
        course.pop('resource_recover_only', None)
        if error in ('resource_request_uncertain', 'transcript_request_uncertain', 'resource_confirmation_required'):
            course['resource_uncertain'] = True
        course['status'] = 'paused' if error in ('paused', 'money_budget_waiting', 'monitoring_waiting') else 'uncertain' if error == 'request_uncertain' or course.get('resource_uncertain') else 'failed'
        course['failure'] = None if error == 'paused' else error
        await self.record_usage(archive, course, state['response'])
        if state['response'].get('receipt') and not course.get('resource_uncertain'):
            course['uncertain_call'] = state['response']['receipt']
        course = await archive.publish(course, identity([state['job'].get('base_key'), error]), course['status'])
        return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}

    async def index(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        if course['phase'] != 'index':
            return {'route': 'model'}
        import asyncio
        loop = asyncio.get_running_loop()
        def progress(completed, total):
            loop.call_soon_threadsafe(runtime.stream_writer, {
                'kind': 'index_progress', 'phase': 'index', 'completed': completed, 'total': total})
        indexed = await asyncio.to_thread(self.services.retrieval.prepare, course['sources'], progress=progress)
        course['phase'] = 'analyse'
        course['index'] = indexed
        course = await archive.publish(course, identity([course['id'], 'index']), 'index_ready')
        return {'course': course, 'public': await self.view(archive, course), 'route': 'model'}

    async def apply(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        if state['job'].get('recovery_only'):
            course['resource_recover_only'] = True
        await self.settle_model_budget(archive, course, state['response'])
        control = await archive.get('control', 'pause', {})
        if control.get('requested'):
            await (await self.services.monitor(archive, course)).pause_correction()
            pending_ref = await archive.artifact('pending-results', {
                'job': state['job'], 'messages': state['messages'], 'response': state['response']})
            course.update(status='paused', pending_result_ref=pending_ref)
            course = await archive.publish(course, identity([pending_ref, 'paused']), 'paused_after_save')
            return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
        course.pop('pending_result_ref', None)
        course.pop('continuation_snapshot', None)
        response = state['response']
        tools = {item['function']['name']: item['function']['parameters'] for item in self.job_tools(state['job'])}
        failure_call, failure_schema, violations, executed = None, None, [], []
        try:
            await self.record_usage(archive, course, response)
            if response.get('receipt') in course.get('applied_receipts', []):
                link = course.get('correction_request')
                if link and link.get('continuation') and link['source_receipt'] == response['receipt']:
                    context = await archive.get('correction-requests', link['context_ref'])
                    if (not context or context['model_revision'] != course['model_revision']
                            or context['job']['operation'] != state['job']['operation']
                            or analysis_requests.call_key(context['job'], context['messages']) != link['receipt']):
                        return {'response': {'error': 'request_context_changed'}, 'route': 'notice'}
                    return {'course': course, 'job': deepcopy(context['job']),
                            'messages': deepcopy(context['messages']), 'route': 'model'}
                await self.complete_correction(archive, course, state['job'], published=course['status'] == 'waiting')
                return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
            if state['job']['operation'] == 'analyse':
                await to_thread(self.services.catalogue.ensure, course['sources'])
            if response.get('finish_reason') == 'length':
                raise AgentError('output_truncated')
            message = response['message']
            calls = message.get('tool_calls')
            if not isinstance(calls, list) or not calls:
                raise AgentError('tool_required')
            parsed = []
            for call in calls:
                failure_call, failure_schema, violations = call, None, []
                name = call['function']['name']
                if name not in tools:
                    raise AgentError('tool_denied' if name in KNOWN_TOOL_NAMES else 'unknown_tool')
                failure_schema = tools[name]
                arguments = json.loads(call['function']['arguments'])
                if state['job'].get('input_context'):
                    arguments = input_projection.restore(arguments, state['job']['input_context'])
                failure_schema = tools[name]
                # 分析和路线逐项验收，合法部分先存；不因同批一项错误丢掉其他成果。
                if name not in ('analyse_sections', 'publish_route'):
                    violations = list(Draft202012Validator(tools[name]).iter_errors(arguments))
                if violations:
                    raise AgentError('invalid_output')
                parsed.append((call['id'], name, arguments))
            if len({item[0] for item in parsed}) != len(parsed):
                raise AgentError('invalid_output')
            if sum(name in PUBLISH or name == 'finish_guidance' for _, name, _ in parsed) > 1:
                raise AgentError('multiple_waits')
            if any(name in PUBLISH or name == 'finish_guidance' for _, name, _ in parsed[:-1]):
                raise AgentError('wait_must_be_last')
            messages = [*state['messages'], message]
            job = deepcopy(state['job'])
            job['response_receipt'] = response.get('receipt')
            analysis_errors = []
            for call_id, name, arguments in parsed:
                failure_call = {'id': call_id, 'function': {'name': name, 'arguments': canonical(arguments)}}
                failure_schema, violations = tools[name], []
                started = datetime.now(timezone.utc)
                if name in ('read_transcript', 'search_web', 'fetch_web'):
                    runtime.stream_writer({'kind': 'resource_progress',
                        'phase': 'transcript' if name == 'read_transcript' else 'web'})
                try:
                    result, waiting = await self.apply_tool(archive, course, name, arguments, call_id, messages, job,
                                                            runtime.stream_writer)
                except AnalysisOutputError as error:
                    analysis_errors.append(error)
                    continue
                executed.append({'tool': name, 'result': result, 'waiting': waiting})
                self.services.observer.span(state.get('observation', {}), name, arguments,
                                           {'result': result, 'waiting': waiting}, run_type='tool', started=started)
                if name in ('read_transcript', 'search_web', 'fetch_web'):
                    runtime.stream_writer({'kind': 'resource_progress', 'phase': 'learn'})
                if waiting:
                    course.pop('resource_recover_only', None)
                    await ResourceBudget(archive, course).boundary()
                    monitor = await self.services.monitor(archive, course)
                    monitor.observe_result(name, arguments, result, progress=True)
                    await monitor.boundary()
                    applied_receipt(course, response.get('receipt'))
                    course = await archive.publish(course, identity([response.get('receipt'), name]), 'activity_saved')
                    await self.complete_correction(archive, course, job, published=True)
                    return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
                if job.get('input_context'):
                    result = input_projection.tool_result(result, job['input_context'])
                messages.append({'role': 'tool', 'tool_call_id': call_id, 'content': canonical(result)})
            if analysis_errors:
                category = next((name for name in ('source_denied', 'no_progress')
                                 if any(error.category == name for error in analysis_errors)), 'invalid_output')
                raise AnalysisOutputError(category, set().union(*(error.section_ids for error in analysis_errors)))
            if course.get('learning_tools', {}).get('enabled'):
                course['resource_uncertain'] = bool((await ResourceBudget(archive, course).status())['pending'])
            if course.pop('resource_recover_only', False) or state['job'].get('recovery_only'):
                course.update(status='paused', resource_uncertain=bool((await ResourceBudget(archive, course).status())['pending']))
                if state['job'].get('recovery_only'):
                    course['failure'] = None
                applied_receipt(course, response.get('receipt'))
                course = await archive.publish(course, identity([response.get('receipt'), 'resource_recovered']), 'resource_recovered')
                return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
            continues = state['job']['operation'] not in ('analyse', 'route') and course['phase'] != 'await_prepare'
            if continues:
                self.freeze_request(job, messages, course)
                link = course.get('correction_request')
                context = await archive.get('correction-requests', link['context_ref']) if link else None
                if link and not context:
                    return {'response': {'error': 'request_context_changed'}, 'route': 'notice'}
                course = await self.prepare_correction(archive, course, response['receipt'], job, messages,
                    context['category'] if context else 'continuation', continuation=True)
            applied_receipt(course, response.get('receipt'))
            course = await archive.publish(course, identity([response.get('receipt'), 'applied']), 'progress_saved')
            if not continues:
                await self.complete_correction(archive, course, job, published=course['phase'] == 'await_prepare')
                return {'course': course, 'public': await self.view(archive, course), 'route': 'phase_complete'}
            return {'course': course, 'job': job, 'messages': messages, 'public': await self.view(archive, course), 'route': 'model'}
        except (AgentError, KeyError, TypeError, ValueError) as error:
            category = error.category if isinstance(error, AgentError) else 'invalid_output'
            if category in ('paused', 'money_budget_waiting', 'monitoring_waiting', 'monitoring_save_failed'):
                pending = await archive.artifact('pending-results', {
                    'job': state['job'], 'messages': state['messages'], 'response': response})
                course.update(pending_result_ref=pending)
            if category != 'save_failed' and course != await archive.course():
                try:
                    course = await archive.publish(course, identity([response.get('receipt'), 'partial']), 'partial_progress_saved')
                except AgentError as save_error:
                    if save_error.category != 'save_failed':
                        raise
                    category = 'save_failed'
            if category in ('paused', 'source_changed', 'source_denied', 'save_failed', 'tool_denied', 'no_progress',
                    'money_budget_waiting', 'monitoring_waiting', 'monitoring_save_failed',
                    'resource_request_uncertain', 'resource_confirmation_required',
                    'transcript_request_uncertain', 'memory_context_changed', 'memory_changed', 'memory_index_failed',
                    'knowledge_repository_unavailable', 'knowledge_reference_changed', 'stale_summary', 'summary_save_pending',
                    'mcp_not_ready', 'mcp_changed', 'mcp_operation_uncertain', 'mcp_workspace_conflict', 'mcp_close_failed', 'mcp_io_failed',
                    'web_request_rejected', 'web_request_failed', 'web_response_invalid', 'search_provider_changed', 'transcriber_not_ready',
                    'transcript_fetch_failed', 'audio_authorization_required', 'source_media_missing'):
                return {'course': course, 'response': {'error': category, 'receipt': response.get('receipt')}, 'route': 'notice'}
            job = deepcopy(state['job'])
            if job['operation'] == 'analyse':
                rejected = error.section_ids if isinstance(error, AnalysisOutputError) else None
                job['payload']['sections'] = [item for item in job['payload']['sections']
                                              if item['section_id'] not in course['analysis_done']
                                              and (rejected is None or item['section_id'] in rejected)][:1]
                job['targets'] = [item['section_id'] + '|' + item.get('remaining_cursor', '')
                                  for item in job['payload']['sections']]
            elif job['operation'] == 'route':
                job['payload']['concepts'] = [item for item in job['payload']['concepts']
                                              if item['id'] not in course['covered_concepts']]
                job['targets'] = [item['id'] for item in job['payload']['concepts']]
            messages = state['messages']
            if job['operation'] in ('analyse', 'route'):
                if job['targets']:
                    messages, job['input_context'] = input_projection.messages(SYSTEM, job['operation'], job['payload'])
                job['request_format'] = input_projection.FORMAT
            detail = self.output_failure(
                category, failure_call, failure_schema, violations, executed, course)
            if isinstance(error, AgentError) and error.details:
                detail['details'] = error.details
                detail['signature']['errors'] = sorted({canonical({'path': ['*' if isinstance(part, int) else part
                    for part in row.get('path', [])], 'type': row.get('type', category)}) for row in error.details})
            if getattr(error, 'model_feedback', None):
                detail['tool_error'] = error.model_feedback
            if job['operation'] == 'analyse' and detail['failed_call'].get('name') == 'analyse_sections':
                try:
                    parameters = json.loads(detail['failed_call']['arguments'])
                except (ValueError, TypeError):
                    parameters = None
                excluded = ({item['section_id'] for item in state['job']['payload']['sections']}
                            - {item['section_id'] for item in job['payload']['sections']})
                if isinstance(parameters, dict) and isinstance(parameters.get('analyses'), list):
                    # 其他片段的失败原文留在已存响应，当前纠正只带当前冻结目标。
                    parameters['analyses'] = [item for item in parameters['analyses']
                        if not isinstance(item, dict) or not isinstance(item.get('section_id'), str)
                        or item['section_id'] not in excluded]
                    detail['failed_call']['arguments'] = canonical(parameters)
            return {'course': course, 'job': job, 'messages': messages, 'failed': category,
                    'failure_detail': detail, 'route': 'correct'}

    async def apply_tool(self, archive, course, name, arguments, call_id, messages, job, progress):
        key = identity([job.get('response_receipt'), call_id])
        signature = identity([name, arguments])
        saved = await archive.get('tool-applications', key)
        if saved and saved['signature'] != signature:
            raise AgentError('operation_conflict')
        if saved and name in PUBLISH:
            if course.get('review_round'):
                await ReviewRound(archive, self.services.memory).current(course, course['review_round']['review_id'])
            await Evidence(archive, self.services).references(course, arguments.get('references', []))
        if not saved:
            before = deepcopy(course)
            result, waiting = await self.execute(archive, course, name, arguments, call_id, messages, job, progress)
            saved = {'signature': signature, 'base_revision': before['revision'], 'result': result, 'waiting': waiting,
                'patch': {key: deepcopy(value) for key, value in course.items() if before.get(key) != value},
                'removed': sorted(set(before) - set(course)), 'job': deepcopy(job)}
            saved['base'] = {key: deepcopy(before.get(key)) for key in set(saved['patch']) | set(saved['removed'])}
            await archive.put('tool-applications', key, saved)
        if key not in course.get('tool_commits', []):
            administrative = {'status', 'failure', 'resource_uncertain', 'resource_recover_only', 'pending_result_ref',
                              'uncertain_call', 'run_id'}
            if saved['base_revision'] != course['revision'] and any(
                    key not in administrative and course.get(key) not in (saved['base'][key], saved['patch'].get(key))
                    for key in saved['base']):
                raise AgentError('stale_tool_application')
            course.update(deepcopy(saved['patch']))
            for field in saved['removed']:
                course.pop(field, None)
            course.setdefault('tool_commits', []).append(key)
            published = await archive.publish(course, key, 'tool_result_saved')
            course.clear()
            course.update(published)
        job.update(deepcopy(saved['job']))
        if name not in PUBLISH and name not in ('finish_guidance', 'analyse_sections', 'publish_route'):
            monitor = await self.services.monitor(archive, course)
            result = deepcopy(saved['result'])
            for field in ('evidence', 'memories'):
                if isinstance(result.get(field), list):
                    result[field] = [{key: value for key, value in row.items()
                        if key not in ('id', 'operation_id', 'unit_id')} for row in result[field]]
            monitor.observe_result(name, arguments, result)
            await monitor.flush()
        return deepcopy(saved['result']), saved['waiting']

    async def prepare_correction(self, archive, course, source, job, messages, category, continuation=False):
        context = {'source_receipt': source, 'category': category,
                   'model_revision': course['model_revision'], 'job': job, 'messages': messages}
        if continuation:
            context['continuation'] = True
        context_ref = await archive.artifact('correction-requests', context)
        for target in job['targets']:
            await archive.put('corrections', identity([job['operation'], target]),
                              {'used': job.get('correction', 0) > 0, 'category': category, 'context_ref': context_ref})
        previous = course.get('correction_request', {})
        parents = [*previous.get('parent_receipts', []), previous.get('source_receipt'), source]
        link = {'source_receipt': source, 'receipt': analysis_requests.call_key(job, messages), 'context_ref': context_ref,
                'parent_receipts': list(dict.fromkeys(item for item in parents if item))}
        if continuation:
            link['continuation'] = True
        if course.get('correction_request') != link or (continuation and source not in course.get('applied_receipts', [])):
            course['correction_request'] = link
            if continuation:
                applied_receipt(course, source)
            course = await archive.publish(course, identity([source, context_ref, 'correction']), 'correction_prepared')
        return course

    async def correct(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        job = deepcopy(state['job'])
        if job.get('recovery_only'):
            return {'response': {'error': state['failed']}, 'route': 'notice'}
        markers = [identity([job['operation'], target]) for target in job['targets']]
        if not markers:
            return {'response': {'error': state['failed']}, 'route': 'notice'}
        previous = [await archive.get('corrections', marker) for marker in markers]
        course = await archive.course()
        source = state.get('response', {}).get('receipt')
        refs = {row.get('context_ref') for row in previous if row}
        context = await archive.get('correction-requests', next(iter(refs))) if len(refs) == 1 and None not in refs else None
        current = course.get('correction_request', {})
        if source and source in current.get('parent_receipts', [current.get('source_receipt')]):
            context = await archive.get('correction-requests', current['context_ref'])
        reused = bool(source and context and
                      (context['source_receipt'] == source or source in current.get('parent_receipts', [])))
        monitor = await self.services.monitor(archive, course)
        detail = state.get('failure_detail') or self.output_failure(state['failed'], None, None, [], [], course)
        monitor_source = source or identity([job['base_key'], job.get('correction', 0), state.get('response')])
        status = await monitor.correction_error(self.correction_target(job), job['operation'], monitor_source, detail)
        if status['waiting'] or status['unsaved']:
            await monitor.pause_correction()
            return {'response': {'error': 'monitoring_waiting', 'receipt': source}, 'route': 'notice'}
        if reused:
            if (context['model_revision'] != course['model_revision']
                    or context['job']['operation'] != job['operation']):
                raise AgentError('request_context_changed')
            job, messages = deepcopy(context['job']), deepcopy(context['messages'])
            category = context['category']
            source = context['source_receipt']
        else:
            category = state['failed']
            job['correction'] = job.get('correction', 0) + 1
            retained = []
            for message in state['messages']:
                try:
                    old_error = message.get('role') == 'user' and 'correction_observation' in json.loads(message.get('content') or '{}')
                except (ValueError, TypeError):
                    old_error = False
                if not old_error:
                    retained.append(message)
            messages = [*retained, {'role': 'user',
                    'content': canonical({'correction_observation': detail,
                        'instruction': '根据具体校验错误和当前工具契约纠正，沿用已保存成果；不要重做成功步骤或裁减知识，可显式续页。'})}]
            self.freeze_request(job, messages, course)
        if source:
            await self.prepare_correction(archive, course, source, job, messages, category,
                                          continuation=bool(reused and context.get('continuation')))
        else:
            for marker in markers:
                await archive.put('corrections', marker, {'used': True, 'category': category})
        return {'job': job, 'messages': messages, 'route': 'model'}

    async def execute(self, archive, course, name, arguments, call_id, messages, job, progress=None):
        if job.get('note_task'):
            if name in FILE_TOOLS:
                monitor = await self.services.monitor(archive, course)
                operation = identity([job['response_receipt'], call_id])
                stored = await archive.get('mcp-operations', operation)
                if stored and stored['status'] == 'complete':
                    result = await NoteTasks(archive, self.services).invoke(course, job, name, arguments, operation)
                    check_result(result)
                    return result, False
                await monitor.before_send(operation, 'mcp:' + name, arguments, run_id=course.get('run_id'))
                from asyncio import current_task
                monitor.begin(operation, cancel=current_task().cancel)
                try:
                    result = await NoteTasks(archive, self.services).invoke(course, job, name, arguments, operation)
                except BaseException:
                    monitor.finish(operation, failed=True)
                    await monitor.flush()
                    raise
                monitor.finish(operation, failed=result.get('status') == 'error')
                await monitor.flush()
                check_result(result)
                return result, False
            if name == 'collect_summary':
                tasks = NoteTasks(archive, self.services)
                task = await tasks.get(job['note_task'])
                reference = identity([job['response_receipt'], call_id, 'note_proposal'])
                await tasks.finish(course, job, arguments, reference)
                finish = await archive.get('knowledge-proposal-operations', reference)
                if task.get('return'):
                    course.update(task['return'])
                    course.pop('knowledge_verification', None)
                else:
                    review = {'kind': 'summary', 'title': '审阅知识笔记更新', 'body': arguments['body'], 'references': arguments['references']}
                    course.update(activity_ref=await archive.artifact('activities', review), status='waiting')
                    course['activity_refs'].append(course['activity_ref'])
                return {'saved': True, 'proposal_saved': bool(finish['documents']),
                        'disputes_saved': bool(finish['disputes'])}, True
        if name in PUBLISH:
            if course.get('review_round'):
                try:
                    await ReviewRound(archive, self.services.memory).current(course, course['review_round']['review_id'])
                except AgentError as error:
                    if error.category != 'memory_context_changed':
                        raise
                    await ReviewRound(archive, self.services.memory).withdraw(course)
                    return {'saved': True, 'review_source_changed': True}, True
            activity = validate_activity({'kind': PUBLISH[name], **arguments})
            if course['phase'] == 'learn' and not course.get('review_round') and not course.get('knowledge_verification') and course['unit_activity_count'] == 0 and activity['kind'] not in ('lesson', 'example'):
                raise AgentError('explain_before_practice')
            if name == 'complete_unit':
                recent = [await archive.get('attempts', key) for key in course['unit_attempt_refs']]
                if course['goal'].get('purpose') != 'interest' and not any(
                    item['evidence_kind'] == 'application' and item.get('activity_kind') == 'practice' for item in recent):
                    raise AgentError('practice_evidence_required')
                activity['review_available'] = any(item.get('activity_kind') == 'summary' and
                    item['evidence_kind'] == 'application' for item in recent)
            if name == 'collect_summary' and not course.get('knowledge_verification'):
                recent = [await archive.get('attempts', key) for key in course['unit_attempt_refs']]
                if not any(item['evidence_kind'] == 'application' and item.get('activity_kind') == 'practice' for item in recent):
                    raise AgentError('practice_evidence_required')
            await Evidence(archive, self.services).references(course, activity.get('references', []),
                (job.get('input_context') or {}).get('memory_evidence_refs', []))
            if course['phase'] == 'learn' and job.get('teaching_contract') == 1:
                unit_id = course['review_round']['unit_id'] if course.get('review_round') else course['unit_refs'][course['unit_index']]
                unit = await archive.get('units', unit_id)
                invalid = set(activity.get('knowledge_ids', [])) - set(unit.get('concept_ids', []))
                if invalid:
                    error = AgentError('invalid_output', details=[{'path': ['knowledge_ids'],
                        'type': 'unit_knowledge_scope', 'expected': '当前单元的知识ID',
                        'actual': f'{len(invalid)}个ID不属于当前单元',
                        'instruction': '只标注本次payload.unit.concept_ids中的教学目标；其他知识可在正文说明并按授权引用。'}])
                    error.model_feedback = {'field': 'knowledge_ids', 'allowed_knowledge_ids': unit.get('concept_ids', []),
                        'invalid_knowledge_ids': sorted(invalid), 'executed': False, 'activity_saved': False}
                    raise error
            last_ref = course.get('last_published_signature')
            signature = identity(activity)
            if last_ref == signature and name != 'complete_unit':
                raise AgentError('repeated_activity')
            if job.get('teaching_contract') == 1:
                if activity['kind'] == 'choice':
                    activity = prepare_activity(activity, [job['base_key'], call_id])
                if activity['kind'] == 'feedback' and not course.get('review_round') and course.get('attempt_refs'):
                    last = await archive.get('attempts', course['attempt_refs'][-1])
                    source = await archive.get('activities', last['activity_id'])
                    if (last.get('evidence_kind') == 'recognition' and source.get('correct_option_id') is not None
                            and last.get('answer', {}).get('selected')):
                        require_content_reference(activity['body'])
                        options = {row['id']: row for row in source.get('display_options', source['options'])}
                        selected = last['answer']['selected']
                        activity['selection_feedback'] = {'selected': options[selected]['label'],
                            'correct': options[source['correct_option_id']]['label'],
                            'is_correct': selected == source['correct_option_id']}
            protocol_ref = await archive.artifact('protocols', {'messages': messages,
                'model_binding': job.get('model_binding'), 'input_context': job.get('input_context')})
            activity.update(protocol_ref=protocol_ref, tool_call_id=call_id, status='waiting')
            reference = await archive.artifact('activities', activity)
            if course['phase'] == 'learn' and job.get('teaching_contract') == 1:
                summary = KnowledgeSummary(archive, getattr(self.services, 'memory', None))
                if (activity['kind'] == 'choice' and activity.get('correct_option_id') is not None
                        and not activity.get('knowledge_ids')):
                    raise AgentError('assessment_required')
                if name in ('collect_summary', 'complete_unit'):
                    await NoteTasks(archive, self.services).create(course, activity, reference)
                if activity['kind'] == 'feedback':
                    review = course.get('review_round')
                    attempt_id = (review.get('attempt_ref') if review else
                                  course['attempt_refs'][-1] if course.get('attempt_refs') else None)
                    attempt = await archive.get('review_attempts' if review else 'attempts', attempt_id) if attempt_id else None
                    if attempt and attempt.get('evidence_kind') in ('application', 'recognition'):
                        assessments = activity.get('assessments')
                        review_record = await archive.get('reviews', review['review_id']) if review else None
                        if not assessments and (not review or review_record.get('knowledge_keys')):
                            raise AgentError('assessment_required')
                        if attempt.get('evidence_kind') == 'recognition':
                            question = await archive.get('activities', attempt['activity_id'])
                            if question.get('correct_option_id') is not None:
                                targets = question.get('knowledge_ids') or activity.get('knowledge_ids') or (
                                    unit.get('concept_ids', []) if len(unit.get('concept_ids', [])) == 1 else [])
                                expected = ('correct' if attempt['answer']['selected'] == question['correct_option_id']
                                            else 'incorrect')
                                grades = {row.get('knowledge_id'): row.get('outcome') for row in assessments or []
                                          if isinstance(row, dict)}
                                if (not targets or not any(grades.get(key) == expected for key in targets)
                                        or expected == 'correct' and any(grades.get(key) == 'incorrect' for key in targets)):
                                    raise AgentError('assessment_required')
                        memories = []
                        for key in (job.get('input_context') or {}).get('memory_evidence_refs', []):
                            evidence = await archive.get('evidence', key)
                            if evidence and evidence.get('kind') == 'memory':
                                record = await self.services.memory.get(archive.store, evidence['memory_id'])
                                if record and record['revision'] == evidence['memory_revision']:
                                    memories.append(record)
                        await summary.feedback(course, unit, attempt, attempt_id, assessments or [], reference,
                                               memories=memories, save=not bool(review))
                        if review:
                            review.update(assessments=assessments, memories=memories, feedback_ref=reference)
            course.update(activity_ref=reference, status='waiting', last_published_signature=signature)
            if name in ('collect_summary', 'complete_unit') and not course.get('review_round'):
                course['status'] = 'running'
            course['activity_refs'].append(reference)
            if course.get('knowledge_verification'):
                if name != 'collect_summary':
                    raise AgentError('tool_denied')
            if course['phase'] == 'guide':
                course.setdefault('guide_activity_refs', []).append(reference)
            return {'saved': True}, True
        if name == 'finish_guidance':
            if not course['guide_answers']:
                raise AgentError('goal_answer_required')
            course.update(goal=arguments, phase='await_prepare', status='waiting', protocol_ref=None,
                          unit_activity_count=0)
            return {'goal_saved': True, 'body_requires_confirmation': True}, False
        if name == 'analyse_sections':
            return await self.save_analyses(archive, course, arguments, job['payload']['sections']), False
        if name == 'publish_route':
            return await self.save_route(archive, course, arguments), False
        if name == 'search_notes':
            import asyncio
            unit_id = course['review_round']['unit_id'] if course.get('review_round') else course['unit_refs'][course['unit_index']]
            unit = await archive.get('units', unit_id)
            scope = [item['id'] for item in course['sources']] if arguments['scope'] == 'group' else unit['source_ids']
            result = await asyncio.to_thread(self.services.retrieval.search, course['sources'],
                                            arguments['query'], scope, arguments.get('count', 6))
            return {'hits': result, 'scope': arguments['scope']}, False
        if name == 'read_source':
            source = next((item for item in course['sources'] if item['id'] == arguments['source_id']), None)
            if source is None:
                return await Evidence(archive, self.services).read(course, arguments['source_id'],
                    arguments.get('offset', 0), arguments.get('length', 12000)), False
            body = await to_thread(self.services.catalogue.read, source)
            offset, length = arguments.get('offset', 0), arguments.get('length', max(1, course['analysis_chunk_chars']))
            if offset > len(body):
                raise AgentError('invalid_input')
            end = min(len(body), offset + length)
            return {'source': source, 'text': body[offset:end], 'start': offset, 'end': end,
                    'next_offset': end if end < len(body) else None, 'complete': offset == 0 and end == len(body)}, False
        if name == 'search_memory':
            if course.get('learning_tools', {}).get('memory') is not True:
                raise AgentError('source_denied')
            rows = await self.services.memory.search(archive.store, arguments['query'],
                version=course.get('knowledge_environment'), count=arguments.get('count', 6))
            references = await Evidence(archive, self.services).register(course, [
                {'kind': 'memory', 'content': row['body'], 'title': MEMORY_TITLES[row['kind']],
                 'memory_id': row['id'], 'memory_revision': row['revision'], 'version': row.get('version'),
                 'scope': row.get('scope'),
                 'sources': row.get('sources', []), 'saved_evidence': row['evidence']} for row in rows],
                identity([job['base_key'], call_id]))
            context = job.setdefault('input_context', {})
            for key in ('memory_evidence_refs', 'memory_history_refs'):
                context[key] = list(dict.fromkeys(context.get(key, []) + [row['id'] for row in references]))
            return {'memories': references}, False
        if name == 'read_transcript':
            return await self.read_transcript(archive, course, arguments['source_id'], job, call_id, progress), False
        if name in ('search_web', 'fetch_web'):
            unit = job['payload']['note_task']['unit'] if job.get('note_task') else job['payload']['unit']
            discovered = []
            for source_id in unit.get('source_ids', []):
                check = await archive.get('transcript_checks', source_id)
                if course.get('learning_tools', {}).get('transcript'):
                    check = await self.read_transcript(archive, course, source_id, job, 'before-web-' + source_id, progress)
                if check and check.get('discovered_in') == job.get('response_receipt') and check.get('evidence'):
                    discovered.extend(check['evidence'])
            if discovered:
                return {'status': 'original_transcript_available', 'evidence': discovered,
                        'instruction': '先核对此原课转录，仍需补充时再检索网页。'}, False
            operation_id = identity([job['base_key'], call_id, name, arguments])
            if progress:
                progress({'kind': 'resource_progress', 'phase': 'web'})
            result = await self.services.external_tools.execute(archive, course, name, arguments, operation_id)
            rows = await Evidence(archive, self.services).register(course,
                [{**row, 'unit_id': identity(unit)} for row in result['items']], operation_id)
            if course.get('learning_tools', {}).get('memory'):
                for row in rows:
                    if row['representation'] == 'body':
                        await self.services.memory.change(archive.store, 'web-' + row['id'], record={
                            'kind': 'knowledge', 'body': row['content'], 'origin_course_id': course['id'],
                            'evidence': [{'source_id': row['id'], 'text': row['content']}],
                            'sources': [{'url': row['url'], 'version': row.get('version')}], 'version': row.get('version')})
            return {'evidence': rows}, False
        raise AgentError('tool_denied')

    async def read_transcript(self, archive, course, source_id, job, call_id, progress=None):
        operation_id = identity([course['id'], source_id, 'transcript'])
        selected_attempt = await ResourceBudget(archive, course).attempt_id(operation_id)
        check = await archive.get('transcript_checks', source_id)
        if check is not None and (check['status'] == 'ready' or check['status'] == 'failed'
                                  and check.get('attempt_id', operation_id) == selected_attempt):
            return check
        await archive.put('transcript_checks', source_id, {'source_id': source_id, 'status': 'running'})
        if progress:
            progress({'kind': 'resource_progress', 'phase': 'transcript'})
        try:
            result = await self.services.transcripts.read(archive, course, source_id, operation_id)
        except AgentError as error:
            if error.category == 'paused':
                await archive.put('transcript_checks', source_id, {'source_id': source_id, 'status': 'pending'})
                raise
            if error.category not in ('transcript_fetch_failed', 'source_media_missing', 'transcriber_not_ready',
                                      'audio_authorization_required', 'transcript_duration_unknown'):
                await archive.put('transcript_checks', source_id,
                    {'source_id': source_id, 'status': 'uncertain', 'reason': error.category})
                raise
            check = {'source_id': source_id, 'status': 'failed', 'reason': error.category,
                     'attempt_id': selected_attempt}
        else:
            rows = await Evidence(archive, self.services).register(course, [{'kind': 'transcript',
                'source_id': source_id, 'content': result['transcript']['text'], 'title': '原课转录',
                'method': result['method'], 'segments': result['transcript']['segments']}], operation_id)
            check = {'source_id': source_id, 'status': 'ready', 'evidence': rows,
                     'discovered_in': job.get('response_receipt')}
        await archive.put('transcript_checks', source_id, check)
        return check

    async def save_analyses(self, archive, course, arguments, requested_sections):
        all_sections = {item['section_id']: item for item in await to_thread(self.services.catalogue.analysis_sections,
            course['sources'], course['analysis_chunk_chars'])}
        requested = {item['section_id'] for item in requested_sections}
        if requested - all_sections.keys():
            raise AgentError('source_changed')
        sections = {key: all_sections[key] for key in requested}
        source_sections = {}
        for key, section in sections.items():
            source_sections.setdefault(section['id'], set()).add(key)
        changed = False
        accepted = set()
        rejected = set()
        denied = False
        stalled = False
        analyses = arguments.get('analyses') if isinstance(arguments, dict) else None
        schema = tools_for('analyse')[0]['function']['parameters']['properties']['analyses']['items']
        if not isinstance(analyses, list) or not analyses:
            raise AnalysisOutputError('invalid_output', requested)
        if set(arguments) - {'analyses'}:
            rejected.update(requested)
        for record in analyses:
            identifier = record.get('section_id') if isinstance(record, dict) else None
            if isinstance(identifier, str) and identifier not in sections:
                if identifier in source_sections:
                    # 仅定位需要模型纠正的候选范围，不把笔记编号转换成合法成果。
                    rejected.update(source_sections[identifier])
                else:
                    denied = True
                continue
            if list(Draft202012Validator(schema).iter_errors(record)):
                rejected.update({identifier} if isinstance(identifier, str) and identifier in sections else requested)
                continue
            section = sections[identifier]
            if identifier in course['analysis_done']:
                continue
            cursor = record.get('remaining_cursor')
            if not record['complete'] and (not cursor or cursor == course['analysis_cursors'].get(identifier)):
                stalled = True
                continue
            concepts = []
            for concept in record['concepts']:
                key = identity([section['section_id'], concept['title'], concept['explanation']])
                concepts.append({**concept, 'id': key, 'source_id': section['id'], 'section_id': section['section_id']})
            value = {**record, 'concepts': concepts, 'source_id': section['id'], 'revision': section['revision']}
            reference = await archive.artifact('analyses', value)
            refs = course['analysis_refs'].setdefault(section['section_id'], [])
            if reference not in refs:
                refs.append(reference)
                changed = True
            if record['complete']:
                course['analysis_done'].append(section['section_id'])
                changed = True
            else:
                course['analysis_cursors'][section['section_id']] = cursor
            accepted.add(identifier)
        course['preparation'] = {'analysed': len(course['analysis_done']), 'total': len(all_sections)}
        if denied or stalled or rejected:
            raise AnalysisOutputError('source_denied' if denied else 'no_progress' if stalled else 'invalid_output', rejected)
        if not changed:
            raise AnalysisOutputError('no_progress', set())
        return {'saved_sections': len(accepted), **course['preparation']}

    async def save_route(self, archive, course, arguments):
        concepts = {item['id']: item for item in await self.concepts(archive, course)}
        changed = False
        failures = False
        units = arguments.get('units') if isinstance(arguments, dict) else None
        schema = tools_for('route')[0]['function']['parameters']['properties']['units']['items']
        if not isinstance(units, list) or not units:
            raise AgentError('invalid_output')
        for unit in units:
            if list(Draft202012Validator(schema).iter_errors(unit)):
                failures = True
                continue
            ids = unit['concept_ids']
            prerequisites = unit['prerequisite_concept_ids']
            if not ids or set(ids + prerequisites) - concepts.keys() or set(ids) & set(prerequisites):
                raise AgentError('source_denied')
            if set(ids) <= set(course['covered_concepts']):
                raise AgentError('no_progress')
            unit = {**unit, 'source_ids': sorted({concepts[key]['source_id'] for key in ids + prerequisites}),
                    'concept_titles': [{'knowledge_id': key, 'title': concepts[key]['title']} for key in ids]}
            key = await archive.artifact('units', unit)
            try:
                await self.ordered_units(archive, [*course['unit_refs'], key])
            except AgentError:
                failures = True
                continue
            course['unit_refs'].append(key)
            course['covered_concepts'] = sorted(set(course['covered_concepts']) | set(ids))
            changed = True
        if failures:
            raise AgentError('invalid_output')
        if not changed:
            raise AgentError('no_progress')
        return {'saved_units': len(arguments['units']), 'covered_concepts': len(course['covered_concepts'])}

    async def ordered_units(self, archive, references):
        units = {key: await archive.get('units', key) for key in references}
        owners = {concept: key for key, unit in units.items() for concept in unit['concept_ids']}
        prerequisites = {key: {owners[concept] for concept in unit['prerequisite_concept_ids']
                               if concept in owners and owners[concept] != key} for key, unit in units.items()}
        result = []
        remaining = list(references)
        while remaining:
            ready = [key for key in remaining if prerequisites[key] <= set(result)]
            if not ready:
                raise AgentError('route_cycle')
            result.extend(ready)
            remaining = [key for key in remaining if key not in ready]
        return result

    async def review(self, state: AgentState, runtime: Runtime):
        archive = self.archive(state, runtime)
        course = await archive.course()
        course.update(status='complete', phase='complete', activity_ref=None)
        course = await archive.publish(course, identity([course['id'], 'course_complete']), 'course_complete',
                                       {'mastery_claimed': False, 'execution_verified': False})
        self.services.busy_courses.discard(state['course_id'])
        self.services.observer.span(state.get('observation', {}), '节点：课程归纳复习',
                                   {'course_id': course['id']}, {'public': await self.view(archive, course)})
        self.services.observer.finish(state.get('observation', {}), {'public': await self.view(archive, course)})
        return {'course': course, 'public': await self.view(archive, course)}

    def cycle(self, preparation=False):
        graph = StateGraph(AgentState)
        if preparation:
            graph.add_node('index', self.observed(self.index, '准备学习索引'))
            graph.add_edge(START, 'index')
            graph.add_edge('index', 'plan')
        else:
            graph.add_edge(START, 'plan')
        for name, function in [('plan', self.plan), ('model', self.call), ('apply', self.apply),
                               ('correct', self.correct), ('notice', self.notice)]:
            graph.add_node(name, self.observed(function, name))
        graph.add_conditional_edges('plan', lambda state: state['route'], {'model': 'model', 'apply': 'apply', 'notice': 'notice', 'phase_complete': END})
        graph.add_conditional_edges('model', lambda state: state['route'], {'apply': 'apply', 'notice': 'notice'})
        graph.add_conditional_edges('apply', lambda state: state['route'],
                                    {'model': 'model', 'correct': 'correct', 'notice': 'notice', 'phase_complete': END})
        graph.add_conditional_edges('correct', lambda state: state['route'], {'model': 'model', 'notice': 'notice'})
        graph.add_edge('notice', END)
        return graph.compile()


def build_graph(services: Services, checkpointer=None, store=None):
    program = Program(services)
    graph = StateGraph(AgentState)
    graph.add_node('initialize', program.observed(program.initialize, '初始化', configuration=True))
    graph.add_node('dispatch', program.observed(program.dispatch, '业务路由'))
    graph.add_node('guidance', program.cycle())
    graph.add_node('preparation', program.cycle(preparation=True))
    graph.add_node('teaching', program.cycle())
    graph.add_node('organizing', program.cycle())
    graph.add_node('wait', program.wait)
    graph.add_node('review', program.review)
    graph.add_edge(START, 'initialize')
    graph.add_edge('initialize', 'dispatch')
    graph.add_conditional_edges('dispatch', lambda state: state['route'],
        {name: name for name in ('guidance', 'preparation', 'teaching', 'organizing', 'wait', 'review')} | {'finish': END})
    for name in ('guidance', 'preparation', 'teaching', 'organizing', 'wait'):
        graph.add_edge(name, 'dispatch')
    graph.add_edge('review', END)
    return graph.compile(checkpointer=checkpointer, store=store)
