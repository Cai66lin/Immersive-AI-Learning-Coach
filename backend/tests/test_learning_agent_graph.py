"""真实LangGraph主图／子图的合成工作流，不启动服务或调用供应商。"""

from pathlib import Path
from copy import deepcopy
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import uuid

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.graph import Program, build_graph
from agent.model import Model, tool_response
from agent.archive import Archive
from agent.contracts import AgentError, canonical, identity
from agent.observation import Observer
from agent.runtime import Services
from agent.sources import Catalogue
from agent.tools import tools_for
from jsonschema import Draft202012Validator


class SyntheticSettings:
    def model_config(self, course=None, operation=None):
        from model_runtime_test_support import frozen_config
        value = {'mode': 'mock', 'model': '合成模型', 'base_url': 'https://synthetic.invalid',
                 'provider_id': 'synthetic', 'binding': {'model_id': 1, 'revision': 'synthetic-model-only'},
                 'capabilities': {'context_tokens': 262144, 'request_output_tokens': 8192}}
        return frozen_config(value)

    def learning_plan(self):
        from bilinote_runtime.learning_model_plan import ROLES
        return {'version': 1, 'roles': {role: {**self.model_config(), 'inherited': True} for role in ROLES}}

    def fingerprint(self, course=None):
        return identity(self.learning_plan())

    def status(self):
        return {'tracing_enabled': False, 'trace_project': 'synthetic-only'}


class SyntheticRetrieval:
    def prepare(self, snapshot, progress=None):
        if progress:
            progress(len(snapshot), len(snapshot))
        return {'chunks': len(snapshot)}


class GraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_review_feedback_reaches_new_frozen_notes_request_without_changing_old_one(self):
        from agent.note_tasks import NoteTasks
        program, _, archive, state, _, key = await self.notes_memory_fixture()
        frozen = deepcopy(state)
        course = await archive.course()
        tasks = NoteTasks(archive, self.services)
        feedback = {'text': '请补齐适用条件的实际依据。', 'proposal_revision': 'seen-proposal',
                    'operation_id': 'review-feedback', 'origin': 'user'}
        await tasks.restart(course, await tasks.get(key), 'review-feedback', review_feedback=feedback)
        fresh = await program.plan_notes(archive, course)
        self.assertEqual(__import__('json').loads(fresh['messages'][1]['content'])['note_task']['review_feedback'], feedback)
        self.assertIn('review_feedback', fresh['messages'][0]['content'])
        self.assertEqual(state, frozen)

    async def notes_memory_fixture(self):
        from agent.note_tasks import NoteTasks
        from agent.evidence import Evidence
        from learning_teaching_test_support import Index, memory_record
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course.update(learning_tools={'enabled': True, 'memory': True}, knowledge_environment={'python': '3.12'})
        self.services.memory.retrieval = Index()
        memory = await self.services.memory.change(self.store, 'memory-' + course['id'], record=memory_record(
            body='合成已确认的方法：' + course['id'], scope={'kind': 'versions', 'versions': {'python': '3.12'}}))
        evidence = await Evidence(archive, self.services).register(course, [{'kind': 'memory',
            'memory_id': memory['id'], 'memory_revision': memory['revision'], 'content': memory['body']}], 'classroom-source')
        await archive.put('activities', 'memory-example', {'kind': 'example', 'body': '课堂补充，保持适用前提。',
            'references': [evidence[0]['id']]})
        await archive.put('attempts', 'memory-reading', {'activity_id': 'memory-example',
            'evidence_kind': 'reading', 'answer': {'action': 'continue'}})
        course['unit_attempt_refs'] = ['memory-reading']
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理已学内容', 'body': '核对实际依据。'}, 'memory-completion')
        program = Program(self.services)
        course['model_revision'] = program.fingerprint(course)
        course = await archive.publish(course, 'memory-task-setup', 'synthetic')
        state = {'course_id': course['id'], 'observation': program.begin_observation(course),
                 **await program.plan_notes(archive, course)}
        return program, SimpleNamespace(store=self.store), archive, state, memory, key

    async def test_notes_memory_changes_before_send_preserve_frozen_request_and_draft(self):
        from agent.note_tasks import NoteTasks
        for action in ('delete', 'edit', 'scope', 'policy', 'environment'):
            with self.subTest(action=action):
                fixture = GraphTests('test_notes_memory_changes_before_send_preserve_frozen_request_and_draft')
                await fixture.asyncSetUp()
                self.addCleanup(fixture.doCleanups)
                self.addAsyncCleanup(fixture.asyncTearDown)
                program, runtime, archive, state, memory, key = await fixture.notes_memory_fixture()
                services = fixture.services
                frozen = deepcopy(state)
                task = await NoteTasks(archive, services).get(key)
                before = await archive.course()
                if action in ('delete', 'edit', 'scope'):
                    await services.memory.change(fixture.store, 'changed-' + before['id'], memory_id=memory['id'],
                        expected_revision=memory['revision'], body=memory['body'] + '（更新）',
                        delete=action == 'delete',
                        scope={'kind': 'versions', 'versions': {'python': '3.11'}} if action == 'scope' else None)
                else:
                    course = await archive.course()
                    if action == 'policy':
                        course['learning_tools'] = {'enabled': False, 'memory': False}
                    else:
                        course['knowledge_environment'] = {'python': '3.13'}
                    await archive.publish(course, 'changed-' + before['id'], 'synthetic')
                with patch.object(services.model, 'complete', wraps=services.model.complete) as complete:
                    result = await program.call(state, runtime)
                self.assertEqual((result['route'], result['response'].get('error')), ('notice', 'memory_context_changed'))
                complete.assert_not_awaited()
                self.assertEqual(state, frozen)
                self.assertEqual((await archive.course())['usage'], before['usage'])
                self.assertEqual(await NoteTasks(archive, services).get(key), task)

    async def test_notes_prompt_separates_evidence_and_reviewable_proposal(self):
        from agent.note_tasks import NoteTasks
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理当前单元', 'body': '教学模型尚未核实的推论'}, 'quality-task')
        plan = (await tasks.summary.outline(course))[0]
        unit = await archive.get('units', course['unit_refs'][course['unit_index']])
        body = '# 主题\n\n## 1 条件\n\n<a id="k-old"></a>\n### 1.1 概念\n本人保留的原文。\n'
        row = {'module_id': plan['module_id'], 'note_id': plan['note_id'], 'expected_head': None,
            'expected_proposal': None, 'markdown': body,
            'bindings': [{'knowledge_id': unit['concept_ids'][0], 'anchor': 'k-old'}],
            'source_refs': [unit['source_ids'][0]], 'changes': ['本次原稿'], 'examples': [], 'personal_errors': []}
        await tasks.summary.draft(course, unit, [], [row], 'quality-proposal')
        task = await tasks.get(key)
        task.update(status='proposed', proposal_reference='quality-proposal')
        await archive.put('note-tasks', key, task)
        course.pop('active_note_task')
        course = await archive.publish(course, 'quality-setup', 'synthetic')
        pending = await tasks.summary.preview(course)
        self.assertTrue(next(item for item in pending['tasks'] if item['id'] == key)['repairable'])
        self.assertEqual(pending['reference_issues'], [])
        command = {'kind': 'organize_note_task', 'request_id': 'quality-organize', 'task_id': key,
                   'expected_revision': course['revision'], 'proposal_revision': pending['revision']}
        decision = await Program(self.services).note_command(archive, course, command)
        repeated = await Program(self.services).note_command(archive, await archive.course(), command)
        self.assertEqual(decision['course']['revision'], repeated['course']['revision'])
        self.assertEqual(len((await tasks.get(key))['generations']), 1)
        planned = await Program(self.services).plan_notes(archive, await archive.course())
        from agent.model import NOTES_SYSTEM, SYSTEM
        self.assertEqual(planned['messages'][0]['content'], NOTES_SYSTEM)
        self.assertNotEqual(planned['messages'][0]['content'], SYSTEM)
        payload = planned['job']['payload']['note_task']
        self.assertEqual(payload['teaching_suggestion']['origin'], 'teaching_model')
        self.assertTrue(all(item['source_role'] == 'selected_course_material' for item in payload['source_bodies']))
        self.assertTrue(any('本人保留的原文。' in value for value in payload['drafts'].values()))
        names = {item['function']['name'] for item in planned['job']['tool_definitions']}
        self.assertIn('collect_summary', names)
        self.assertFalse(names & {'explain', 'offer_practice', 'give_feedback'})
        frozen = deepcopy(planned['messages'])
        task = await tasks.get(key)
        task['instruction'] = '迟到的修改不能改变已经冻结的请求'
        await archive.put('note-tasks', key, task)
        self.assertEqual(planned['messages'], frozen)

    async def test_dispute_verification_resumes_held_workspace_with_new_operation(self):
        from agent.note_tasks import NoteTasks
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        course['learning_tools'] = {**course['learning_tools'], 'enabled': True, 'web': True}
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理范围', 'body': '课堂记录'}, 'held-task')
        task = await tasks.begin(course)
        filename, module = next(iter(task['paths'].items()))
        unit = await archive.get('units', task['unit_id'])
        knowledge = unit['concept_ids'][0]
        body = '# 主题\n\n## 1 范围\n\n<a id="' + task['bindings'][module][knowledge] + '"></a>\n### 1.1 条件\n已经保存但待核对的工作内容。\n'
        await tasks.invoke(course, {'note_task': key}, 'write_file',
            {'path': str(self.services.mcp.workspace(task) / filename), 'content': body}, 'held-write')
        issue = {'id': 'scope-issue', 'question': '适用条件是否完整？', 'basis': '先取得原始依据。',
            'knowledge_ids': [knowledge], 'source_refs': unit['source_ids']}
        await tasks.finish(course, {'note_task': key}, {'title': '等待本人决定', 'body': '待核对',
            'file_sources': [{'file': filename, 'references': unit['source_ids']}], 'disputes': [issue]}, 'held-response')
        course = await archive.publish(course, 'held-setup', 'synthetic')
        before = deepcopy(course['usage'])
        command = {'kind': 'decide_note_dispute', 'request_id': 'verify-held', 'expected_revision': course['revision'],
                   'dispute_id': 'scope-issue', 'decision': 'verify'}
        with patch.object(archive, 'publish', side_effect=OSError('合成课程提交中断')):
            with self.assertRaises(OSError):
                await Program(self.services).decide_note_dispute(archive, deepcopy(course), command)
        decision = await Program(self.services).decide_note_dispute(archive, await archive.course(), command)
        self.assertEqual(decision['course']['active_note_task'], key)
        planned = await Program(self.services).plan_notes(archive, decision['course'])
        payload = planned['job']['payload']['note_task']
        self.assertIn(body, payload['drafts'].values())
        self.assertEqual(payload['knowledge_notes']['disputes'][0]['status'], 'verification_requested')
        self.assertEqual(payload['knowledge_verification'], decision['course']['knowledge_verification']['issue'])
        self.assertIn('fetch_web', {row['function']['name'] for row in planned['job']['tool_definitions']})
        self.assertIn(canonical(payload['knowledge_verification']), planned['messages'][1]['content'])
        self.assertEqual(decision['course']['usage'], before)
        self.assertNotEqual((await tasks.get(key))['generation'], task['generation'])
        self.assertEqual(len((await tasks.get(key))['generations']), 1)

    async def test_feedback_content_error_has_actionable_observation_without_publishing_wrong_letter(self):
        import json
        view = await self.prepare()
        view = await self.resume(view, answer={'action': 'continue'})
        def shuffle(owner, options):
            options[:] = [options[1], options[0], *options[2:]]
        with patch('agent.contracts.random.Random.shuffle', new=shuffle):
            view = await self.resume(view, answer={'action': 'continue'})
        selected = next(row for row in view['activity']['options'] if row['id'] == 'apply')
        self.assertTrue(selected['label'].startswith('B.'))
        archive = Archive(self.store, view['id'])
        before = await archive.course()
        original, original_artifact = self.services.model.complete, Archive.artifact
        sent, artifacts = [], []
        async def complete(*args, **kwargs):
            sent.append(deepcopy(args[0]))
            response = await original(*args, **kwargs)
            call = response['message']['tool_calls'][0]['function']
            arguments = json.loads(call['arguments'])
            arguments.update(title='错误字母反馈' if len(sent) == 1 else '按选项内容反馈',
                body='你选了 A，思路正确。' if len(sent) == 1 else
                     '你选择的“把输入、步骤与结果对应起来”符合题目条件。')
            call['arguments'] = canonical(arguments)
            return response
        async def artifact(owner, kind, value):
            artifacts.append((kind, deepcopy(value)))
            return await original_artifact(owner, kind, value)
        with patch.object(self.services.model, 'complete', side_effect=complete), \
                patch.object(Archive, 'artifact', new=artifact):
            result = await self.resume(view, answer={'selected': 'apply'})
        self.assertEqual((result['status'], result['activity']['kind'], len(sent)), ('waiting', 'feedback', 2))
        observation = json.loads(sent[1][-1]['content'])['correction_observation']
        self.assertEqual(observation['category'], 'option_content_required')
        self.assertIn('tool_error', observation)
        error = observation['tool_error']
        self.assertEqual((error['path'], error['actual']), (['body'], '选了 A'))
        self.assertIn('选项文字', error['instruction'])
        self.assertFalse(error['executed'])
        self.assertFalse(error['activity_saved'])
        self.assertEqual(observation['signature']['errors'], [canonical({'path': [], 'type': 'option_content_required'})])
        self.assertFalse(any(kind == 'activities' and row.get('title') == '错误字母反馈' for kind, row in artifacts))
        self.assertTrue(result['activity']['selection_feedback']['is_correct'])
        self.assertTrue(result['activity']['selection_feedback']['selected'].startswith('B.'))
        saved = await archive.course()
        self.assertEqual(len(saved['activity_refs']), len(before['activity_refs']) + 1)
        receipts = [row['receipt'] for row in saved['usage'][len(before['usage']):]]
        rejected = await archive.get('calls', receipts[0])
        self.assertIn('你选了 A', rejected['response']['message']['tool_calls'][0]['function']['arguments'])
        self.assertNotIn(receipts[0], saved['applied_receipts'])

    async def test_unit_knowledge_scope_is_corrected_before_publication(self):
        import json
        original = self.services.model.complete
        async def prepare_model(*args, **kwargs):
            response = await original(*args, **kwargs)
            call = response['message']['tool_calls'][0]['function']
            arguments = json.loads(call['arguments'])
            if args[2] == 'analyse':
                concepts = arguments['analyses'][0]['concepts']
                arguments['analyses'][0]['concepts'] = [
                    {**concepts[0], 'title': f'合成知识{index}'} for index in range(6)]
            elif args[2] == 'route':
                units = arguments['units']
                units[0]['concept_ids'] += units[1]['concept_ids']
                arguments['units'] = [units[0], *units[2:]]
            call['arguments'] = canonical(arguments)
            return response
        with patch.object(self.services.model, 'complete', side_effect=prepare_model):
            view = await self.prepare()
        archive = Archive(self.store, view['id'])
        before = await archive.course()
        unit = await archive.get('units', before['unit_refs'][0])
        fifth = await archive.get('units', before['unit_refs'][4])
        self.assertEqual(len(unit['concept_ids']), 2)
        invalid = {'title': '跨单元无效示例', 'body': '只读走读，尚未执行。',
                   'knowledge_ids': [*unit['concept_ids'], fifth['concept_ids'][0]],
                   'references': unit['source_ids']}
        sent, artifacts = [], []
        original_artifact = Archive.artifact
        async def complete(*args, **kwargs):
            sent.append(deepcopy(args[0]))
            if len(sent) == 1:
                return tool_response('show_example', invalid)
            return tool_response('show_example', {**invalid, 'title': '合法示例',
                                                  'knowledge_ids': unit['concept_ids']})
        async def artifact(owner, kind, value):
            artifacts.append((kind, deepcopy(value)))
            return await original_artifact(owner, kind, value)
        with patch.object(self.services.model, 'complete', side_effect=complete), \
                patch.object(Archive, 'artifact', new=artifact):
            result = await self.resume(view, answer={'action': 'continue'})
        self.assertEqual((result['status'], result.get('failure'), len(sent)), ('waiting', None, 2))
        self.assertEqual(result['activity']['kind'], 'example')
        observation = json.loads(sent[1][-1]['content'])['correction_observation']
        self.assertEqual(observation['failed_call']['name'], 'show_example')
        self.assertEqual(observation['details'][0]['path'], ['knowledge_ids'])
        self.assertEqual(observation['details'][0]['type'], 'unit_knowledge_scope')
        self.assertEqual(observation['executed_tools'], [])
        self.assertEqual(observation['tool_error']['allowed_knowledge_ids'], unit['concept_ids'])
        self.assertFalse(any(kind == 'activities' and row.get('title') == invalid['title']
                             for kind, row in artifacts))
        saved = await archive.course()
        self.assertEqual(len(saved['activity_refs']), len(before['activity_refs']) + 1)
        receipts = [row['receipt'] for row in saved['usage'][len(before['usage']):]]
        self.assertEqual(len(receipts), 2)
        first = await archive.get('calls', receipts[0])
        self.assertEqual(json.loads(first['response']['message']['tool_calls'][0]['function']['arguments']), invalid)
        self.assertNotIn(receipts[0], saved['applied_receipts'])
        self.assertNotIn('correction_request', saved)

    async def test_unauthorized_source_still_stops_before_knowledge_parameter_correction(self):
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        before = await archive.course()
        invalid = tool_response('show_example', {'title': '来源未授权', 'body': '合成示例',
            'knowledge_ids': ['其他单元知识'], 'references': ['未授权来源']})
        with patch.object(self.services.model, 'complete', return_value=invalid) as complete:
            result = await self.resume(view, answer={'action': 'continue'})
        self.assertEqual((result['status'], result['failure']), ('failed', 'source_denied'))
        self.assertEqual(complete.await_count, 1)
        self.assertEqual((await archive.course())['activity_refs'], before['activity_refs'])

    async def test_invalid_proposed_task_freezes_version_and_recovers_one_new_generation(self):
        from agent.note_tasks import NoteTasks
        from bilinote_runtime.note_repository.knowledge_markdown import structure
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '保留原稿', 'body': '补齐引用'}, 'historical-task')
        plan = (await tasks.summary.outline(course))[0]
        unit = await archive.get('units', course['unit_refs'][course['unit_index']])
        body = '# 原知识\n\n## 1 原理\n\n<a id="k-old"></a>\n### 1.1 条件\n本人已审阅的原文。\n'
        row = {'module_id': plan['module_id'], 'note_id': plan['note_id'], 'expected_head': None, 'expected_proposal': None,
            'markdown': body, 'bindings': [{'knowledge_id': unit['concept_ids'][0], 'anchor': 'k-old'}],
            'source_refs': [unit['source_ids'][0]], 'changes': ['原已存成果'], 'examples': [], 'personal_errors': []}
        await tasks.summary.draft(course, unit, [], [row], 'historical-finish')
        proposal = await archive.get('knowledge-proposals', plan['module_id'])
        proposal['markdown'] += '\n[后续](bilinote://note/not-created#k-later)\n'
        proposal['structure'] = structure(proposal['markdown'])
        proposal['revision'] = identity(proposal)
        await archive.put('knowledge-proposals', plan['module_id'], proposal)
        task = await tasks.get(key)
        task.update(status='proposed', proposal_reference='historical-finish', drafts={'old.md': proposal['markdown']})
        await archive.put('note-tasks', key, task)
        course.pop('active_note_task')
        course = await archive.publish(course, 'historical-saved', 'synthetic')
        preview = await tasks.summary.preview(course)
        command = {'kind': 'organize_notes', 'task_id': key, 'expected_revision': course['revision'],
                   'request_id': 'repair-request', 'proposal_revision': preview['revision']}
        with self.assertRaisesRegex(AgentError, 'stale_summary'):
            await Program(self.services).note_command(archive, course, {**command, 'request_id': 'stale-request', 'proposal_revision': 'older'})
        original = self.store.aput
        stops = {'control', 'course'}
        async def failing(store, namespace, item_key, value, **kwargs):
            if namespace[-1] in stops and (namespace[-1] == 'control' and item_key == 'pause'
                    or namespace[-1] == 'course' and value.get('last_commit') == command['request_id']):
                stops.remove(namespace[-1])
                raise OSError('合成课程提交失败')
            return await original(namespace, item_key, value, **kwargs)
        with patch.object(type(self.store), 'aput', new=failing):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await Program(self.services).note_command(archive, course, command)
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await Program(self.services).note_command(archive, await archive.course(), command)
        await Program(self.services).note_command(archive, await archive.course(), command)
        current = await archive.course()
        await Program(self.services).note_command(archive, current, command)
        saved = await tasks.get(key)
        self.assertEqual(len(saved['generations']), 1)
        self.assertEqual(saved['generations'][0]['drafts'], task['drafts'])
        self.assertEqual(saved['generations'][0]['proposal_reference'], 'historical-finish')
        self.assertEqual((await archive.get('knowledge-proposals', plan['module_id']))['markdown'], proposal['markdown'])
        self.assertEqual((await archive.course())['revision'], current['revision'])

    async def test_note_decision_before_course_commit_resumes_frozen_decision_once(self):
        from agent.note_tasks import NoteTasks
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理', 'body': '保存课堂证据'}, 'prepared-task')
        await tasks.defer(course)
        course = await archive.publish(course, 'before-prepared', 'synthetic')
        command = {'kind': 'organize_notes', 'request_id': 'prepared-decision',
                   'expected_revision': course['revision'], 'task_id': key}
        original = self.store.aput
        async def failing(store, namespace, key, value, **kwargs):
            if namespace[-1] == 'course' and value.get('last_commit') == command['request_id']:
                raise OSError('合成课程提交失败')
            return await original(namespace, key, value, **kwargs)
        with patch.object(type(self.store), 'aput', new=failing):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await Program(self.services).note_command(archive, course, command)
        prepared = await tasks.get(key)
        self.assertEqual((await archive.get('note-task-decisions', command['request_id']))['status'], 'prepared')
        await Program(self.services).note_command(archive, await archive.course(), command)
        self.assertEqual((await tasks.get(key))['generations'], prepared['generations'])
        self.assertEqual((await archive.course())['last_commit'], command['request_id'])

    async def test_note_decision_retries_only_failed_intent_cleanup(self):
        from agent.note_tasks import NoteTasks
        view = await self.prepare()
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        tasks = NoteTasks(archive, self.services)
        key = await tasks.create(course, {'title': '整理', 'body': '保留课堂证据'}, 'synthetic-note-task')
        await tasks.defer(course)
        course = await archive.publish(course, 'synthetic-before-decision', 'synthetic')
        command = {'kind': 'organize_notes', 'request_id': 'synthetic-decision',
                   'expected_revision': course['revision'], 'task_id': key}
        await archive.put('knowledge-review-intents', command['request_id'], {'command': command, 'status': 'pending'})
        original = self.store.aput
        async def failing(store, namespace, key, value, **kwargs):
            if namespace[-1] == 'knowledge-review-intents' and value['status'] == 'complete':
                raise OSError('合成意图收尾失败')
            return await original(namespace, key, value, **kwargs)
        with patch.object(type(self.store), 'aput', new=failing):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await Program(self.services).note_command(archive, course, command)
        task = await tasks.get(key)
        committed = await archive.course()
        await Program(self.services).note_command(archive, committed, command)
        self.assertEqual((await tasks.get(key))['generation'], task['generation'])
        self.assertEqual((await archive.course())['revision'], committed['revision'])
        self.assertEqual((await archive.get('knowledge-review-intents', command['request_id']))['status'], 'complete')
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await Program(self.services).note_command(archive, committed, {**command, 'task_id': 'another-task'})

    async def test_unknown_tool_reuses_the_same_unsent_correction_without_executing_any_tool(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
        response = tool_response('assessments', {})
        valid = tool_response('analyse_sections', {'analyses': []})
        response['message']['tool_calls'].insert(0, valid['message']['tool_calls'][0])
        original = deepcopy(response)
        with patch.object(program, 'apply_tool', new_callable=AsyncMock) as execute:
            failed = await program.apply({**state, 'response': response}, runtime)
        execute.assert_not_awaited()
        self.assertEqual((failed['route'], failed['failed']), ('correct', 'unknown_tool'))
        corrected = await program.correct({**state, **failed}, runtime)
        self.assertEqual((corrected['route'], corrected['job']['correction']), ('model', 1))
        self.assertIn('unknown_tool', corrected['messages'][-1]['content'])
        again = await program.correct({**state, **failed}, runtime)
        self.assertEqual(again['route'], 'model')
        self.assertEqual((again['job'], again['messages']), (corrected['job'], corrected['messages']))
        self.assertEqual(response, original)

    async def test_known_but_unoffered_tools_remain_denied(self):
        for name in ('give_feedback', 'read_transcript', 'search_web', 'search_memory', 'publish_route'):
            with self.subTest(tool=name):
                program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
                with patch.object(program, 'apply_tool', new_callable=AsyncMock) as execute:
                    result = await program.apply({**state, 'response': tool_response(name, {})}, runtime)
                self.assertEqual((result['route'], result['response']['error']), ('notice', 'tool_denied'))
                execute.assert_not_awaited()
                for target in state['job']['targets']:
                    self.assertIsNone(await archive.get('corrections', identity(['analyse', target])))

    async def test_old_correction_marker_is_evidence_instead_of_a_retry_limit(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
        await archive.put('corrections', identity(['analyse', state['job']['targets'][0]]), {'used': True})
        failed = await program.apply({**state, 'response': tool_response('assessments', {})}, runtime)
        corrected = await program.correct({**state, **failed}, runtime)
        self.assertEqual((corrected['route'], corrected['job']['correction']), ('model', 1))

    async def test_failed_correction_marker_save_cannot_start_a_request(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
        failed = await program.apply({**state, 'response': tool_response('assessments', {})}, runtime)
        with patch.object(type(archive.store), 'aput', side_effect=OSError('合成保存失败')), \
                patch.object(self.services.model, 'complete', new_callable=AsyncMock) as complete:
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await program.correct({**state, **failed}, runtime)
        complete.assert_not_awaited()

    def test_known_tool_names_cover_each_role_and_all_optional_capabilities(self):
        from agent.tools import KNOWN_TOOL_NAMES
        enabled = {'enabled': True, 'web': True, 'transcript': True, 'memory': True}
        expected = {tool['function']['name'] for operation in ('guide', 'analyse', 'route', 'teach')
                    for tool in tools_for(operation, enabled)}
        self.assertEqual(KNOWN_TOOL_NAMES, expected)
        self.assertNotIn('assessments', KNOWN_TOOL_NAMES)

    async def test_multi_section_failure_corrects_only_the_actual_single_section(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        response = tool_response('analyse_sections', {'analyses': [self.analysis_record(item, summary='') for item in sections]})
        failed = await program.apply({**state, 'response': response}, runtime)
        self.assertEqual(failed['route'], 'correct')
        self.assertEqual(len(failed['job']['payload']['sections']), 1)
        self.assertEqual(failed['job']['targets'], [sections[0]['section_id'] + '|'])
        corrected = await program.correct({**state, **failed}, runtime)
        self.assertEqual(corrected['route'], 'model')
        first = identity(['analyse', sections[0]['section_id'] + '|'])
        second = identity(['analyse', sections[1]['section_id'] + '|'])
        self.assertIsNotNone(await archive.get('corrections', first))
        self.assertIsNone(await archive.get('corrections', second))
        self.assertIn(sections[0]['section_id'], canonical(corrected['messages']))
        self.assertNotIn(sections[1]['section_id'], canonical(corrected['messages']))

    async def test_full_analysis_completion_ends_money_override(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        course = await archive.course()
        course['analysis_done'] = [sections[0]['section_id']]
        await archive.publish(course, 'synthetic-scope-end', 'synthetic')
        await archive.put('resource_budget', 'current', {'version': 2, 'revision': 0, 'operations': {},
            'used': {}, 'money_override': True})
        result = await program.plan(state, runtime)
        self.assertEqual(result['course']['phase'], 'route')
        self.assertFalse((await archive.get('resource_budget', 'current')).get('money_override'))

    def test_summary_and_unit_completion_require_actual_summary_confirmation(self):
        from agent.contracts import validate_answer
        for kind in ('summary', 'unit_complete'):
            for answer in ({'text': '旧手写小结'}, {'action': 'continue', 'confirm_review': True}):
                with self.subTest(kind=kind, answer=answer), self.assertRaises(AgentError):
                    validate_answer({'kind': kind}, answer)
            self.assertTrue(validate_answer({'kind': kind},
                {'action': 'confirm_notes', 'confirm_notes': True})['confirm_notes'])

    async def test_saved_result_recovery_rejects_modified_pending_response(self):
        from agent.analysis_requests import saved_result
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        produced = await program.call(state, runtime)
        state.update(produced)
        course = await archive.course()
        pending = {key: deepcopy(state[key]) for key in ('job', 'messages', 'response')}
        course['pending_result_ref'] = await archive.artifact('pending-results', pending)
        self.assertIsNotNone(await saved_result(archive, course, self.services.model, state))
        pending['job']['recovery_only'] = True
        course['pending_result_ref'] = await archive.artifact('pending-results', pending)
        self.assertIsNotNone(await saved_result(archive, course, self.services.model, state))
        pending['job']['payload']['unexpected'] = '不能作为控制字段忽略'
        course['pending_result_ref'] = await archive.artifact('pending-results', pending)
        self.assertIsNone(await saved_result(archive, course, self.services.model, state))
        pending['job']['payload'].pop('unexpected')
        pending['response']['usage'] = {'total_tokens': 999999}
        course['pending_result_ref'] = await archive.artifact('pending-results', pending)
        self.assertIsNone(await saved_result(archive, course, self.services.model, state))

    async def test_saved_model_recovery_cannot_start_a_new_paid_tool(self):
        program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
        course = await archive.course()
        course['learning_tools'] = {'enabled': True, 'web': True, 'version': 2}
        await archive.publish(course, 'synthetic-tool-recovery', 'synthetic')
        state['job'].update(operation='teach', recovery_only=True, payload={'unit': {'source_ids': []}},
                            tool_definitions=tools_for('teach', course['learning_tools']))
        self.settings.search_key = lambda _: self.fail('仅恢复完整结果读取了新工具凭据')
        state['response'] = tool_response('search_web', {'query': '合成查询'})
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'paused')
        self.assertIsNotNone((await archive.course()).get('pending_result_ref'))

    async def test_full_sdk_result_survives_failed_first_save_without_second_request(self):
        from test_learning_model_stream import AdapterTests, SyntheticStream, chunk, tool
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        self.settings.model_config = AdapterTests().settings().model_config
        self.settings.model_key = lambda *args, **kwargs: 'synthetic-secret-only'
        stream = SyntheticStream([chunk({'tool_calls': [tool(0, 'one', 'analyse_sections',
            canonical({'analyses': [self.analysis_record(sections[0])]}))]}), chunk({}, 'tool_calls')])
        sdk, requests = AdapterTests().sdk(stream)
        self.services.model = Model(self.settings, sdk)
        await self.bind_test_configuration(archive, state)
        program.freeze_request(state['job'], state['messages'], await archive.course())
        original = Archive.put
        async def fail_first_result(owner, kind, key, value):
            if kind == 'model-attempt-results' and value.get('status') == 'complete':
                raise AgentError('save_failed')
            return await original(owner, kind, key, value)
        with patch.object(Archive, 'put', new=fail_first_result):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await program.call(state, runtime)
        self.assertEqual(self.services.model.pending_count, 1)
        self.assertEqual(self.services.pending_saves(), 1)
        recovered = await program.call(state, runtime)
        self.assertEqual(recovered['route'], 'apply')
        self.assertEqual(len(requests), 2)
        self.assertEqual(self.services.model.pending_count, 0)
        await program.apply({**state, **recovered}, runtime)
        self.assertEqual((await archive.course())['analysis_done'], [sections[0]['section_id']])

    async def test_actual_async_stream_interrupt_saves_partial_and_never_retries_implicitly(self):
        import asyncio
        from test_learning_model_stream import AdapterTests, chunk
        program, runtime, archive, state, _ = await self.analysis_fixture(count=1)
        self.settings.model_config = AdapterTests().settings().model_config
        self.settings.model_key = lambda *args, **kwargs: 'synthetic-secret-only'
        ready, forever, closed = asyncio.Event(), asyncio.Event(), []
        requests = []
        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): closed.append(True)
            async def __aiter__(self):
                yield chunk({'reasoning_content': 'synthetic-'})
                yield chunk({'reasoning_content': 'secret-only半段'})
                ready.set()
                await forever.wait()
        class SDK:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def create(self, **kwargs):
                requests.append(kwargs)
                return Stream()
        self.services.model = Model(self.settings, SDK)
        await self.bind_test_configuration(archive, state)
        program.freeze_request(state['job'], state['messages'], await archive.course())
        monitor = await self.services.monitor(archive, await archive.course())
        now = [0]
        monitor.clock = lambda: now[0]
        running = asyncio.create_task(program.call(state, runtime))
        await asyncio.wait_for(ready.wait(), 2)
        now[0] = 120
        monitor.check()
        event = monitor.status()['event']
        await monitor.decision(event['id'], event['revision'], 'interrupt_now', 'interrupt-stream')
        result = await asyncio.wait_for(running, 2)
        self.assertEqual(result['response']['error'], 'request_uncertain')
        self.assertEqual(monitor.status()['status'], 'incomplete')
        self.assertEqual(monitor.status(True)['partial']['reasoning'], '[已遮蔽]半段')
        self.assertTrue(closed)
        self.assertEqual(self.services.model.pending_count, 0)
        repeated = await program.call(state, runtime)
        self.assertEqual(repeated['response']['error'], 'request_uncertain')
        self.assertEqual(len(requests), 1)

    async def test_wrong_choice_is_emphasized_and_conflicting_grade_uses_only_existing_correction(self):
        from agent.knowledge_summary import KnowledgeSummary
        view = await self.prepare()
        view = await self.resume(view, answer={'action': 'continue'})
        view = await self.resume(view, answer={'action': 'continue'})
        original = self.services.model.complete
        feedback = []
        async def conflicting(*args, **kwargs):
            response = await original(*args, **kwargs)
            if args[2] == 'teach':
                feedback.append(deepcopy(response))
                if len(feedback) == 1:
                    import json
                    call = response['message']['tool_calls'][0]
                    arguments = json.loads(call['function']['arguments'])
                    arguments['assessments'][0]['outcome'] = 'correct'
                    call['function']['arguments'] = json.dumps(arguments)
            return response
        self.services.model.complete = conflicting
        view = await self.resume(view, answer={'selected': 'memorize'})
        self.assertEqual(view['activity']['kind'], 'feedback')
        self.assertFalse(view['activity']['selection_feedback']['is_correct'])
        self.assertEqual(len(feedback), 2)
        archive = Archive(self.store, view['id'])
        course = await archive.course()
        unit = await archive.get('units', course['unit_refs'][0])
        progress = await KnowledgeSummary(archive).progress(KnowledgeSummary.key(course, unit['concept_ids'][0]))
        self.assertTrue(progress['emphasized'])
        self.assertTrue(progress['draft']['misconception'])
        self.assertTrue(progress['draft']['correct_rule'])
        self.assertEqual(len(course['usage']), len({row['receipt'] for row in course['usage']}))

    async def test_prepare_versions_are_saved_independently_from_optional_tools(self):
        view = await self.create()
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        view = await self.resume(view, kind='prepare', consent_body=True,
                                 knowledge_environment={'Python': '3.12'})
        self.assertEqual(view['knowledge_environment'], {'python': '3.12'})
        course = await Archive(self.store, self.config['configurable']['thread_id']).course()
        self.assertEqual(course['knowledge_environment'], {'python': '3.12'})

    async def test_summary_confirmation_saves_boundary_without_another_model_call(self):
        view = await self.prepare()
        for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                       {'action': 'continue'}, {'text': '按合成输入调整步骤，再检查预期结果。'}, {'action': 'continue'}):
            view = await self.resume(view, answer=answer)
        self.assertEqual(view['activity']['kind'], 'summary')
        draft = view['knowledge_summary']
        self.assertTrue(draft['documents'])
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        before = await archive.course()
        view = await self.confirm_notes(view)
        saved = await archive.course()
        self.assertEqual(view['activity']['kind'], 'unit_boundary')
        self.assertEqual(view['unit_index'], before['unit_index'])
        self.assertEqual(saved['usage'], before['usage'])
        self.assertEqual(len(saved['completed_units']), 1)
        self.assertEqual(len(saved['review_refs']), 1)
        view = await self.resume(view, answer={'action': 'complete_course'})
        self.assertEqual(view['status'], 'complete')
        self.assertEqual((await archive.course())['usage'], before['usage'])

    async def test_shuffled_options_keep_ids_and_feedback_uses_saved_display_order(self):
        view = await self.prepare()
        view = await self.resume(view, answer={'action': 'continue'})
        view = await self.resume(view, answer={'action': 'continue'})
        options = view['activity']['options']
        self.assertEqual({row['id'] for row in options}, {'apply', 'memorize', 'skip', 'guess'})
        self.assertEqual([row['label'][:2] for row in options], ['A.', 'B.', 'C.', 'D.'])
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        again = await Program(self.services).view(archive, await archive.course())
        self.assertEqual(again['activity']['options'], options)
        correct = next(row['label'] for row in options if row['id'] == 'apply')
        view = await self.resume(view, answer={'selected': 'apply'})
        self.assertEqual(view['activity']['selection_feedback'],
                         {'selected': correct, 'correct': correct, 'is_correct': True})

    async def test_independent_reader_confirmation_finishes_current_summary_without_model_request(self):
        view = await self.prepare()
        for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                       {'action': 'continue'}, {'text': '本人归纳'}, {'action': 'continue'}):
            view = await self.resume(view, answer=answer)
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        operation = str(uuid.uuid4())
        self.notes.publish_proposal(course, view['knowledge_summary'], operation)
        before = deepcopy(course['usage'])
        result = await self.resume(view, kind='review_notes', request_id=operation, receipt_id=operation,
            proposal_revision=view['knowledge_summary']['revision'])
        self.assertEqual(result['activity']['kind'], 'unit_boundary')
        self.assertEqual((await archive.course())['usage'], before)

    async def test_dispute_verification_requires_choice_and_returns_to_original_activity(self):
        from agent.knowledge_summary import KnowledgeSummary
        view = await self.prepare()
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        unit = await archive.get('units', course['unit_refs'][0])
        concepts = await Program(self.services).concepts(archive, course)
        concept = next(row for row in concepts if row['id'] in unit['concept_ids'])
        course['learning_tools'] = {'enabled': True, 'web': True}
        self.services.retrieval.search = lambda *args: []
        body_id = 'evidence-official'
        course['evidence_refs'] = [body_id]
        await archive.put('evidence', body_id, {'kind': 'web', 'representation': 'body', 'content': '官方原始完整正文',
            'url': 'https://example.com/official'})
        course = await archive.publish(course, 'verification-fixture', 'fixture')
        summary = KnowledgeSummary(archive, self.services.memory)
        await summary.draft(course, unit, concepts, [], 'dispute-only', [{'id': 'issue', 'question': '版本是否一致',
            'basis': '原文缺少限定', 'knowledge_ids': [concept['id']], 'source_refs': [course['sources'][0]['id']]}])
        saved_activity = course['activity_ref']
        original_index = course['unit_index']
        before = deepcopy(course['usage'])
        module = (await summary.outline(course))[0]
        arguments = {'title': '核对后修订摘编', 'body': '请审阅修订与来源。', 'references': [course['sources'][0]['id'], body_id],
            'documents': [{'module_id': module['module_id'], 'note_id': module['note_id'], 'expected_head': None,
                'expected_proposal': None, 'markdown': '# 核对\n\n## 1 概念\n\n<a id="k-verified"></a>\n### 1.1 概念\n官方原文完整表述。\n',
                'bindings': [{'knowledge_id': concept['id'], 'anchor': 'k-verified'}],
                'source_refs': [course['sources'][0]['id'], body_id], 'changes': ['补齐限定'], 'examples': [], 'personal_errors': []}], 'disputes': []}
        self.assertEqual((await archive.course())['usage'], before)
        async def verified(messages, tools, operation, payload, **kwargs):
            if payload.get('note_task'):
                task = payload['note_task']
                written = any(call.get('function', {}).get('name') == 'write_file'
                    for message in messages for call in message.get('tool_calls', []))
                if not written:
                    document = next(row for row in task['documents'] if concept['id'] in row['bindings'])
                    body = arguments['documents'][0]['markdown'].replace('k-verified', document['bindings'][concept['id']])
                    return tool_response('write_file', {'path': document['path'], 'content': body})
            return tool_response('collect_summary', {**{key: value for key, value in arguments.items() if key != 'documents'},
                **({'file_sources': [{'file': next(row for row in payload['note_task']['documents'] if concept['id'] in row['bindings'])['path'].replace('\\', '/').rsplit('/', 1)[-1],
                                  'references': arguments['references']}]} if payload.get('note_task') else {})})
        with patch.object(self.services.model, 'complete', new_callable=AsyncMock, side_effect=verified) as model:
            result = await self.resume({**view, 'revision': course['revision']}, kind='decide_note_dispute',
                dispute_id='issue', decision='verify')
        self.assertEqual(model.await_count, 3)
        self.assertEqual(result['activity']['id'], saved_activity)
        self.assertEqual(result['unit_index'], original_index)
        self.assertNotIn('knowledge_verification', await archive.course())
        self.assertEqual((await summary.preview(await archive.course()))['disputes'][0]['status'], 'awaiting_confirmation')
        self.assertEqual(self.notes.knowledge_notes(course['id']), [])

    async def test_skipping_choice_is_unanswered_without_difficulty_count(self):
        view = await self.prepare()
        view = await self.resume(view, answer={'action': 'continue'})
        view = await self.resume(view, answer={'action': 'continue'})
        view = await self.resume(view, answer={'action': 'skip'})
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        last = await archive.get('attempts', course['attempt_refs'][-1])
        self.assertEqual(last['evidence_kind'], 'skipped')
        self.assertEqual(course['consecutive_obstacles'], 0)
        self.assertEqual(view['unit_index'], 0)

    async def test_help_on_completion_keeps_the_current_unit(self):
        view = await self.prepare()
        for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                       {'action': 'continue'}, {'text': '合成应用'}, {'action': 'continue'}):
            view = await self.resume(view, answer=answer)
        self.assertEqual(view['activity']['kind'], 'summary')
        view = await self.resume(view, answer={'action': 'help', 'help_direction': '再解释适用条件'})
        self.assertEqual(view['unit_index'], 0)
        saved = await Archive(self.store, self.config['configurable']['thread_id']).course()
        self.assertEqual(saved['completed_units'], [saved['unit_refs'][0]])

    async def test_safe_policy_application_keeps_usage_and_duplicate_command_is_read_only(self):
        consent, policy = self.guidance_budget()
        view = await self.create(learning_tools=consent)
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        old = await archive.get('resource_budget', 'current')
        count = self.services.model.complete.await_count
        changed = {**policy, 'monitoring': {**policy['monitoring'], 'repeat_limit': 4}}
        self.settings.freeze_tools = lambda value: deepcopy(changed)
        original = deepcopy(view)
        command = {'learning_tools': {'confirmed': True, 'configuration_revision': 'new-config'},
                   'knowledge_environment': {'Python': '3.12'}, 'request_id': 'same-policy-command'}
        view = await self.resume(original, kind='apply_learning_tools', **command)
        self.assertEqual(view['phase'], 'await_prepare')
        self.assertEqual(await archive.get('resource_budget', 'current'), old)
        self.assertEqual(self.services.model.complete.await_count, count)
        revision = view['revision']
        repeated = await self.resume(original, kind='apply_learning_tools', **command)
        self.assertEqual(repeated['revision'], revision)
        self.assertEqual(len((await archive.course())['tool_authorizations']), 1)
        monitor = await self.services.monitor(archive, await archive.course())
        self.assertEqual(monitor.rules['repeat_limit'], 4)

    def guidance_budget(self):
        from agent.resource_budget import validate_policy
        policy = validate_policy({'enabled': True, 'web': True, 'memory': True, 'transcript': True,
                                  'download': True, 'audio': True})
        consent = {'confirmed': True, 'configuration_revision': 'synthetic-tools'}
        def freeze(value):
            if value != consent:
                raise AgentError('resource_authorization_required')
            return deepcopy(policy)
        self.settings.freeze_tools = freeze
        original = self.services.model.complete
        async def complete(*args, **kwargs):
            response = await original(*args, **kwargs)
            response['usage'] = {'prompt_tokens': 100, 'completion_tokens': 10}
            return response
        self.services.model.complete = AsyncMock(side_effect=complete)
        return consent, policy

    async def test_guidance_budget_starts_before_first_send_and_prepare_preserves_receipts(self):
        consent, policy = self.guidance_budget()
        view = await self.create(learning_tools=consent)
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        self.assertEqual(course['learning_tools']['money_budget'], policy['money_budget'])
        self.assertFalse(course.get('body_authorized', False))
        for flag in ('web', 'memory', 'transcript', 'download', 'audio'):
            self.assertFalse(course['learning_tools'][flag])
        ledger = await archive.get('resource_budget', 'current')
        self.assertEqual(ledger['used'], {'model_requests': 1, 'model_input_tokens': 100,
                                        'model_output_tokens': 10})
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        self.assertEqual(view['phase'], 'await_prepare')
        before = deepcopy(await archive.get('resource_budget', 'current'))
        self.assertEqual(before['used']['model_requests'], 3)
        view = await self.resume(view, kind='prepare', consent_body=True, learning_tools=consent)
        after = await archive.get('resource_budget', 'current')
        self.assertGreater(after['used']['model_requests'], 3)
        for identifier, row in before['operations'].items():
            self.assertEqual(after['operations'][identifier], row)
        self.assertEqual((await archive.course())['learning_tools'], policy)

    async def test_guidance_is_continuous_without_count_limit(self):
        consent, _ = self.guidance_budget()
        view = await self.create(learning_tools=consent)
        await self.resume(view, answer={'selected': 'practice'})
        self.assertEqual(self.services.model.complete.await_count, 2)
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        self.assertEqual((await archive.get('resource_budget', 'current'))['used']['model_requests'], 2)

    async def test_prepare_changed_policy_stops_without_replacing_frozen_guidance_budget(self):
        consent, policy = self.guidance_budget()
        view = await self.create(learning_tools=consent)
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        before = deepcopy(await archive.get('resource_budget', 'current'))
        self.settings.freeze_tools = lambda _: {**policy, 'monitoring': {**policy['monitoring'], 'repeat_limit': 5}}
        with self.assertRaisesRegex(AgentError, 'resource_authorization_required'):
            await self.resume(view, kind='prepare', consent_body=True,
                              learning_tools={**consent, 'configuration_revision': 'synthetic-new'})
        self.assertEqual(await archive.get('resource_budget', 'current'), before)
        self.assertEqual((await archive.course())['learning_tools']['monitoring']['repeat_limit'], 3)
        self.assertEqual(self.services.model.complete.await_count, 3)

    async def test_stale_guidance_policy_and_failed_initial_save_do_not_send(self):
        consent, _ = self.guidance_budget()
        with self.assertRaisesRegex(AgentError, 'resource_authorization_required'):
            await self.create(learning_tools={**consent, 'configuration_revision': 'expired'})
        self.services.model.complete.assert_not_awaited()
        with patch.object(Archive, 'publish', side_effect=AgentError('save_failed')):
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await self.create(learning_tools=consent)
        self.services.model.complete.assert_not_awaited()

    async def test_unknown_guidance_usage_is_retained_without_an_enabled_money_budget(self):
        consent, _ = self.guidance_budget()
        original = self.services.model.complete.side_effect
        async def unknown(*args, **kwargs):
            response = await original(*args, **kwargs)
            response['usage'] = {}
            return response
        self.services.model.complete.side_effect = unknown
        view = await self.create(learning_tools=consent)
        await self.resume(view, answer={'selected': 'practice'})
        self.assertEqual(self.services.model.complete.await_count, 2)
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        from agent.resource_budget import ResourceBudget
        status = await ResourceBudget(archive, await archive.course()).status()
        self.assertFalse(status['uncertain'])
        self.assertTrue(status['unknown_usage'])
        self.assertEqual(status['used']['model_requests'], 2)

    async def test_guidance_correction_counts_each_send_and_legacy_creation_keeps_policy_absent(self):
        consent, _ = self.guidance_budget()
        original = self.services.model.complete.side_effect
        async def corrected(*args, **kwargs):
            if self.services.model.complete.await_count == 1:
                return {**tool_response('ask_choice', {}),
                        'usage': {'prompt_tokens': 80, 'completion_tokens': 8}}
            return await original(*args, **kwargs)
        self.services.model.complete.side_effect = corrected
        await self.create(learning_tools=consent)
        self.assertEqual(self.services.model.complete.await_count, 2)
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        self.assertEqual((await archive.get('resource_budget', 'current'))['used']['model_requests'], 2)
        self.config['configurable']['thread_id'] = str(uuid.uuid4())
        await self.create()
        legacy = Archive(self.store, self.config['configurable']['thread_id'])
        self.assertEqual((await legacy.course())['learning_tools']['version'], 2)
        self.assertEqual((await legacy.get('resource_budget', 'current'))['used']['model_requests'], 1)

    async def test_model_configuration_failure_cannot_block_pause_of_saved_course(self):
        view = await self.create()
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        before = await archive.course()
        self.settings.fingerprint = lambda: 'synthetic-changed-model'
        self.services.observer.begin = lambda _: (_ for _ in ()).throw(AgentError('model_changed'))
        self.services.model.complete = AsyncMock(side_effect=AssertionError('暂停不能调用模型'))
        result = await self.resume(view, kind='pause')
        self.assertEqual(result['status'], 'paused')
        saved = await archive.course()
        self.assertEqual(saved['model_revision'], before['model_revision'])
        self.assertEqual(saved['analysis_refs'], before['analysis_refs'])
        self.services.model.complete.assert_not_awaited()

    async def test_qwen_complete_stream_is_saved_before_apply_and_cached_without_second_request(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        requests = []
        settings = self.settings
        settings.model_config = lambda: {'mode': 'real', 'model': 'qwen3.8-27b',
            'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'capabilities': {'thinking': True, 'context_tokens': 1000000,
                'request_output_tokens': 65536, 'read_timeout_seconds': 300}}
        settings.model_key = lambda *args, **kwargs: 'synthetic-stream-key'
        arguments = canonical({'analyses': [self.analysis_record(sections[0])]})
        class SDK:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                requests.append(kwargs)
                class Stream:
                    async def __aenter__(self):
                        return self
                    async def __aexit__(self, *args):
                        pass
                    async def __aiter__(self):
                        yield {'model': 'qwen3.8-27b', 'choices': [{'index': 0, 'delta': {
                            'tool_calls': [{'index': 0, 'id': 'synthetic-call', 'type': 'function',
                                'function': {'name': 'analyse_sections', 'arguments': arguments}}]}}]}
                        yield {'model': 'qwen3.8-27b', 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]}
                return Stream()
        self.services.model = Model(settings, SDK)
        await self.bind_test_configuration(archive, state)
        program.freeze_request(state['job'], state['messages'], await archive.course())
        result = await program.call(state, runtime)
        receipt = await archive.get('calls', result['response']['receipt'])
        self.assertEqual(receipt['status'], 'complete')
        self.assertEqual((await archive.course())['analysis_done'], [])
        await program.apply({**state, **result}, runtime)
        self.assertEqual((await archive.course())['analysis_done'], [sections[0]['section_id']])
        again = await program.call(state, runtime)
        self.assertEqual(again['response'], result['response'])
        self.assertEqual(len(requests), 1)

    async def test_partial_qwen_stream_keeps_saved_analysis_and_uncertain_receipt_blocks_replay(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        await self.analysis_response(archive, state, [self.analysis_record(sections[0])])
        await program.apply(state, runtime)
        saved = deepcopy((await archive.course())['analysis_refs'])
        requests = []
        settings = self.settings
        settings.model_config = lambda: {'mode': 'real', 'model': 'qwen3.8-27b',
            'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
            'capabilities': {'thinking': True, 'context_tokens': 1000000,
                'request_output_tokens': 65536, 'read_timeout_seconds': 300}}
        settings.model_key = lambda *args, **kwargs: 'synthetic-stream-key'
        class SDK:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def create(self, **kwargs):
                requests.append(kwargs)
                class Stream:
                    async def __aenter__(self):
                        return self
                    async def __aexit__(self, *args):
                        pass
                    async def __aiter__(self):
                        yield {'model': 'qwen3.8-27b', 'choices': [{'index': 0, 'delta': {'reasoning_content': '合成未完成思考'}}]}
                return Stream()
        self.services.model = Model(settings, SDK)
        await self.bind_test_configuration(archive, state)
        planned = await program.plan(state, runtime)
        pending = {**state, **planned}
        result = await program.call(pending, runtime)
        self.assertEqual(result['response']['error'], 'request_uncertain')
        await program.notice({**pending, **result}, runtime)
        course = await archive.course()
        self.assertEqual(course['analysis_refs'], saved)
        self.assertEqual(course['status'], 'uncertain')
        self.assertEqual((await archive.get('calls', course['uncertain_call']))['status'], 'uncertain')
        repeated = await program.call(pending, runtime)
        self.assertEqual(repeated['response']['error'], 'request_uncertain')
        self.assertEqual(len(requests), 1)

    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        (self.root / '合成主题.md').write_text('# 合成主题\n先理解输入与输出，再练习应用。', encoding='utf-8')
        self.catalogue = Catalogue(self.root, self.root)
        self.settings = SyntheticSettings()
        from learning_teaching_test_support import SyntheticNotes, SyntheticMCP
        self.notes = SyntheticNotes(self.root / 'knowledge-repository', lambda: self.catalogue)
        self.services = Services(self.catalogue, self.settings, SyntheticRetrieval(),
                                 Model(self.settings), Observer(self.settings), notes=self.notes,
                                 mcp=SyntheticMCP(self.root / 'mcp-drafts'))
        self.store = InMemoryStore()
        self.graph = build_graph(self.services, InMemorySaver(), self.store)
        self.config = {'configurable': {'thread_id': str(uuid.uuid4())}, 'recursion_limit': 10000}

    async def asyncTearDown(self):
        await self.services.observer.close()
        self.temporary.cleanup()

    async def create(self, **extra):
        result = await self.graph.ainvoke({'command': {'kind': 'create', 'request_id': str(uuid.uuid4()),
            'consent_catalogue': True, 'source_ids': [item['id'] for item in self.catalogue.catalogue()],
            **extra}}, self.config)
        return result['public']

    async def resume(self, current, kind='answer', answer=None, **extra):
        result = await self.graph.ainvoke(Command(resume={
            'kind': kind, 'request_id': str(uuid.uuid4()), 'expected_revision': current['revision'],
            'activity_id': (current.get('activity') or {}).get('id'), 'answer': answer, **extra,
        }), self.config)
        return result['public']

    async def confirm_notes(self, view, edits=None):
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        operation = str(uuid.uuid4())
        draft = view['knowledge_summary']
        self.notes.publish_proposal(course, draft, operation, edits)
        return await self.resume(view, request_id=operation,
            answer={'action': 'confirm_notes', 'confirm_notes': True, 'receipt_id': operation,
                    'proposal_revision': draft['revision']})

    async def prepare(self):
        view = await self.create()
        self.assertEqual(view['activity']['kind'], 'choice')
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        self.assertEqual(view['phase'], 'await_prepare')
        self.assertIsNone(view['activity'])
        view = await self.resume(view, kind='prepare', consent_body=True)
        if view['phase'] == 'await_framework':
            view = await self.resume(view, kind='confirm_framework',
                                     framework_revision=view['framework']['revision'])
        return view

    async def test_summary_reader_edit_reuses_durable_wait_and_completed_course_without_model(self):
        from agent.knowledge_summary import KnowledgeSummary
        view = await self.prepare()
        for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                       {'action': 'continue'}, {'text': '本人应用'}, {'action': 'continue'}):
            view = await self.resume(view, answer=answer)
        view = await self.confirm_notes(view)
        archive = Archive(self.store, view['id'])
        before = await archive.course()
        summary = KnowledgeSummary(archive, self.services.memory)
        document = (await self.notes_read(summary, before))[0]
        self.services.model.complete = AsyncMock(wraps=self.services.model.complete)
        saved = self.notes.repository.revise(document['note_id'], document['markdown'] + '\n本人补充的适用条件。\n',
            expected_head=document['revision_id'], operation_id='manual-knowledge-edit')
        current = await summary.reading(before, document['module_id'])
        self.assertEqual(current['revision_id'], saved['revision_id'])
        self.assertIn('本人补充', current['markdown'])
        self.assertEqual(await archive.course(), before)
        self.services.model.complete.assert_not_awaited()
        view = await self.resume(view, answer={'action': 'complete_course'})
        self.assertEqual(view['status'], 'complete')
        self.assertEqual((await summary.listing(await archive.course()))['items'][0]['revision_id'], saved['revision_id'])
        self.services.model.complete.assert_not_awaited()

    async def notes_read(self, summary, course):
        return (await summary.listing(course))['items']

    async def bind_test_configuration(self, archive, state):
        from model_runtime_test_support import frozen_config
        from bilinote_runtime.learning_model_plan import ROLES
        original = self.settings.model_config
        value = deepcopy(original())
        value.setdefault('binding', {'model_id': 1, 'revision': 'synthetic-model-only'})
        value = frozen_config(value)
        self.settings.model_config = lambda *args, **kwargs: deepcopy(value)
        course = await archive.course()
        course['model_plan'] = {'version': 1, 'roles': {role: {**deepcopy(value), 'inherited': True} for role in ROLES}}
        course['model_revision'] = identity(course['model_plan'])
        course['model_mode'] = value['mode']
        await archive.publish(course, str(uuid.uuid4()), '合成请求配置冻结')
        state['course'] = course
        state['job']['model_binding'] = value['binding']

    async def analysis_fixture(self, count=3, width=0):
        for index in range(1, count):
            (self.root / f'合成主题{index}.md').write_text(
                f'# 合成主题{index}\n先识别来源，再检查结果。', encoding='utf-8')
        self.catalogue = Catalogue(self.root, self.root)
        self.services.catalogue = self.catalogue
        self.config['configurable']['thread_id'] = str(uuid.uuid4())
        await self.create()
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        course.update(phase='analyse', status='running', body_authorized=True,
                      analysis_chunk_chars=width, usage=[])
        course = await archive.publish(course, str(uuid.uuid4()), '合成分析入口')
        sections = self.catalogue.analysis_sections(course['sources'], width)
        state = {'course_id': course['id'], 'course': course, 'observation': self.services.observer.begin(),
                 'job': {'operation': 'analyse', 'payload': {'sections': sections},
                         'base_key': identity([course['id'], '合成分析']), 'correction': 0,
                         'request_format': 'learning-input-v2', 'input_context': {},
                         'tool_definitions': tools_for('analyse'),
                         'targets': [item['section_id'] + '|' for item in sections]},
                 'messages': [{'role': 'system', 'content': '仅合成测试'},
                              {'role': 'user', 'content': canonical({'sections': sections})}]}
        runtime = SimpleNamespace(store=self.store, stream_writer=lambda _: None)
        state['job']['model_binding'] = course['model_plan']['roles']['analyse']['binding']
        Program(self.services).freeze_request(state['job'], state['messages'], course)
        return Program(self.services), runtime, archive, state, sections

    def analysis_record(self, section, identifier=None, **changes):
        return {'section_id': identifier if identifier is not None else section['section_id'],
                'summary': '合成分析说明', 'complete': True,
                'concepts': [{'title': '合成知识', 'explanation': '仅用于验证来源与保存',
                              'prerequisites': []}], **changes}

    async def analysis_response(self, archive, state, records):
        response = tool_response('analyse_sections', {'analyses': records})
        response['message']['reasoning_content'] = '合成私有推理，不进入公开投影'
        response['usage'] = {'prompt_tokens': 100, 'completion_tokens': 10}
        from agent.analysis_requests import call_key
        response['receipt'] = call_key(state['job'], state['messages'])
        state['response'] = response
        await archive.put('calls', response['receipt'], {
            'status': 'complete', 'response': response, 'input': state['messages']})
        return deepcopy(response)

    def test_analysis_schema_requires_exact_section_identifier(self):
        tool = tools_for('analyse')[0]['function']
        schema = tool['parameters']['properties']['analyses']['items']
        validator = Draft202012Validator(schema)
        record = self.analysis_record({'section_id': 'a' * 64})
        self.assertFalse(list(validator.iter_errors(record)))
        for identifier in ('a' * 24, 'A' * 64, 'a' * 63, ' a' * 32, 'a' * 64 + '\n'):
            self.assertTrue(list(validator.iter_errors({**record, 'section_id': identifier})))
        self.assertIn('payload.sections', tool['description'])

    async def test_wrong_note_ids_never_convert_and_valid_items_survive_either_order(self):
        for order in ((0, 1, 2), (1, 0, 2), (0, 2, 1)):
            with self.subTest(order=order):
                program, runtime, archive, state, sections = await self.analysis_fixture()
                records = [self.analysis_record(sections[0], sections[0]['id']),
                           self.analysis_record(sections[1]),
                           self.analysis_record(sections[2], sections[2]['id'])]
                original = await self.analysis_response(archive, state, [records[index] for index in order])
                result = await program.apply(state, runtime)
                saved = await archive.course()
                self.assertEqual(result['route'], 'correct')
                self.assertEqual(result['failed'], 'invalid_output')
                self.assertEqual(saved['analysis_done'], [sections[1]['section_id']])
                self.assertEqual(set(saved['analysis_refs']), {sections[1]['section_id']})
                self.assertEqual(saved['preparation'], {'analysed': 1, 'total': 3})
                self.assertEqual({item['section_id'] for item in result['job']['payload']['sections']},
                                 {sections[0]['section_id']})
                self.assertNotIn(sections[2]['section_id'], canonical(result['messages']))
                self.assertIsNone(await archive.get('corrections', identity(['analyse', sections[2]['section_id'] + '|'])))
                self.assertEqual(saved['usage'], [{'receipt': original['receipt'], 'usage': original['usage']}])
                self.assertEqual(state['response'], original)
                self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_ambiguous_note_id_does_not_complete_any_fragment(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1, width=10)
        self.assertGreater(len(sections), 1)
        await self.analysis_response(archive, state, [self.analysis_record(sections[0], sections[0]['id'])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        self.assertFalse((await archive.course())['analysis_refs'])
        self.assertFalse((await archive.course())['analysis_done'])

    async def test_eighty_eight_source_six_record_case_keeps_exact_item_and_targets_only_five_errors(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=88)
        records = []
        for index, size in enumerate((8, 8, 7, 7, 7, 7)):
            record = self.analysis_record(sections[index],
                sections[index]['section_id'] if index == 3 else sections[index]['id'])
            record['concepts'] = [{'title': f'合成知识{offset}', 'explanation': f'合成解释{offset}',
                                   'prerequisites': []} for offset in range(size)]
            records.append(record)
        self.assertEqual(sum(len(record['concepts']) for record in records), 44)
        original = await self.analysis_response(archive, state, records)
        result = await program.apply(state, runtime)
        saved = await archive.course()
        self.assertEqual(result['route'], 'correct')
        self.assertEqual(saved['analysis_done'], [sections[3]['section_id']])
        self.assertEqual(saved['preparation'], {'analysed': 1, 'total': 88})
        self.assertEqual({item['section_id'] for item in result['job']['payload']['sections']},
                          {sections[0]['section_id']})
        for index in (1, 2, 4, 5):
            self.assertNotIn(sections[index]['section_id'], canonical(result['messages']))
            self.assertIsNone(await archive.get('corrections', identity(['analyse', sections[index]['section_id'] + '|'])))
        accepted = await archive.get('analyses', saved['analysis_refs'][sections[3]['section_id']][0])
        self.assertEqual(len(accepted['concepts']), 7)
        self.assertEqual(state['response'], original)
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_unknown_identifier_does_not_hide_valid_later_items(self):
        for invalid_first in (True, False):
            with self.subTest(invalid_first=invalid_first):
                program, runtime, archive, state, sections = await self.analysis_fixture()
                valid = self.analysis_record(sections[0])
                denied = self.analysis_record(sections[1], 'f' * 64)
                original = await self.analysis_response(
                    archive, state, [denied, valid] if invalid_first else [valid, denied])
                result = await program.apply(state, runtime)
                self.assertEqual(result['route'], 'notice')
                self.assertEqual(result['response']['error'], 'source_denied')
                saved = await archive.course()
                self.assertEqual(saved['analysis_done'], [sections[0]['section_id']])
                self.assertEqual(len(saved['usage']), 1)
                self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_exact_but_unrequested_or_unselected_section_is_denied(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        state['job']['payload']['sections'] = [sections[0]]
        state['job']['targets'] = [sections[0]['section_id'] + '|']
        (self.root / '未授权.md').write_text('仅合成未选来源', encoding='utf-8')
        outside_catalogue = Catalogue(self.root, self.root)
        extra = next(item for item in outside_catalogue.catalogue() if item['title'] == '未授权')
        outside = outside_catalogue.analysis_sections(outside_catalogue.snapshot([extra['id']]), 0)[0]
        original = await self.analysis_response(archive, state, [
            self.analysis_record(sections[1]), self.analysis_record(sections[1], sections[1]['id']),
            self.analysis_record(outside), self.analysis_record(outside, outside['id']),
            self.analysis_record(sections[0])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'source_denied')
        saved = await archive.course()
        self.assertEqual(set(saved['analysis_refs']), {sections[0]['section_id']})
        self.assertEqual(saved['analysis_done'], [sections[0]['section_id']])
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_invalid_schema_keeps_valid_items_and_targets_only_rejected_sections(self):
        program, runtime, archive, state, sections = await self.analysis_fixture()
        await self.analysis_response(archive, state, [
            self.analysis_record(sections[0], summary=''), self.analysis_record(sections[1])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        self.assertEqual((await archive.course())['analysis_done'], [sections[1]['section_id']])
        self.assertEqual([item['section_id'] for item in result['job']['payload']['sections']],
                         [sections[0]['section_id']])

    async def test_invalid_partial_cursor_is_not_published_but_other_valid_item_is(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        await self.analysis_response(archive, state, [
            self.analysis_record(sections[0], complete=False, remaining_cursor=''),
            self.analysis_record(sections[1])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'no_progress')
        self.assertEqual(set((await archive.course())['analysis_refs']), {sections[1]['section_id']})

    async def test_completed_receipt_replays_without_model_or_duplicate_application(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        original = await self.analysis_response(archive, state, [self.analysis_record(sections[0])])
        self.services.model.complete = AsyncMock(side_effect=AssertionError('禁止新增模型调用'))
        called = await program.call(state, runtime)
        self.assertEqual(called['response'], original)
        result = await program.apply({**state, **called}, runtime)
        self.assertEqual(result['route'], 'phase_complete')
        saved = await archive.course()
        again = await program.apply(state, runtime)
        self.assertEqual(again['route'], 'phase_complete')
        self.assertEqual(await archive.course(), saved)
        self.assertEqual(len(saved['usage']), 1)
        self.services.model.complete.assert_not_awaited()
        self.assertEqual(state['response'], original)
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_duplicate_items_do_not_inflate_saved_section_count(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        record = self.analysis_record(sections[0])
        await self.analysis_response(archive, state, [record, deepcopy(record)])
        with patch.object(self.services.observer, 'span') as spans:
            result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'phase_complete')
        self.assertEqual(spans.call_args.args[3]['result']['saved_sections'], 1)
        self.assertEqual((await archive.course())['analysis_done'], [sections[0]['section_id']])
        self.assertEqual(len((await archive.course())['usage']), 1)

    async def test_usage_unknown_entry_is_upgraded_from_saved_receipt_without_duplication(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        original = await self.analysis_response(archive, state, [self.analysis_record(sections[0])])
        course = await archive.course()
        course['usage'] = [{'receipt': original['receipt'], 'usage': {}}]
        await program.record_usage(archive, course, {'receipt': original['receipt'], 'error': 'save_failed'})
        await program.record_usage(archive, course, original)
        self.assertEqual(course['usage'], [{'receipt': original['receipt'], 'usage': original['usage']}])
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_correction_uses_only_rejected_targets_and_accounts_both_receipts_once(self):
        program, runtime, archive, state, sections = await self.analysis_fixture()
        original = await self.analysis_response(archive, state, [
            self.analysis_record(sections[0], sections[0]['id']), self.analysis_record(sections[1])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        correction = await program.correct({**state, **result}, runtime)
        corrected_state = {**state, **result, **correction}
        targeted = corrected_state['job']['payload']['sections']
        self.assertEqual([item['section_id'] for item in targeted], [sections[0]['section_id']])

        async def corrected(messages, tools, operation, payload, **request_options):
            self.assertEqual(operation, 'analyse')
            self.assertEqual([item['section_id'] for item in payload['sections']], [sections[0]['section_id']])
            return tool_response('analyse_sections', {'analyses': [self.analysis_record(sections[0])]})

        self.services.model.complete = AsyncMock(side_effect=corrected)
        called = await program.call(corrected_state, runtime)
        applied = await program.apply({**corrected_state, **called}, runtime)
        self.assertEqual(applied['route'], 'phase_complete')
        saved = await archive.course()
        self.assertEqual(set(saved['analysis_done']), {sections[0]['section_id'], sections[1]['section_id']})
        self.assertNotIn(sections[2]['section_id'], saved['analysis_refs'])
        self.assertEqual(len(saved['usage']), 2)
        self.assertEqual(len({item['receipt'] for item in saved['usage']}), 2)
        self.services.model.complete.assert_awaited_once()
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_wrong_identifier_correction_is_not_reset_by_reapplication(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        await self.analysis_response(archive, state, [self.analysis_record(sections[0], sections[0]['id'])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        correction = await program.correct({**state, **result}, runtime)
        self.assertEqual(correction['route'], 'model')
        corrected_state = {**state, **result, **correction}
        await self.analysis_response(archive, corrected_state,
                                     [self.analysis_record(sections[0], sections[0]['id'])])
        result = await program.apply(corrected_state, runtime)
        following = await program.correct({**corrected_state, **result}, runtime)
        self.assertEqual(following['route'], 'model')
        third_state = {**corrected_state, **result, **following}
        await self.analysis_response(archive, third_state,
                                     [self.analysis_record(sections[0], sections[0]['id'])])
        result = await program.apply(third_state, runtime)
        stopped = await program.correct({**third_state, **result}, runtime)
        self.assertEqual(stopped['route'], 'notice')
        self.assertEqual(stopped['response']['error'], 'monitoring_waiting')
        self.assertEqual(len((await archive.course())['usage']), 3)
        replayed = await program.apply(state, runtime)
        stopped = await program.correct({**state, **replayed}, runtime)
        self.assertEqual(stopped['route'], 'notice')
        self.assertEqual(len((await archive.course())['usage']), 3)
        self.assertFalse((await archive.course())['analysis_done'])

    async def test_analysis_save_failure_does_not_publish_partial_pointers_or_correct(self):
        for failure in ('artifact', 'course'):
            with self.subTest(failure=failure):
                program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
                original = await self.analysis_response(archive, state,
                    [self.analysis_record(section) for section in sections])
                original_put = InMemoryStore.aput
                writes = 0

                async def failing(store, namespace, key, value, **kwargs):
                    nonlocal writes
                    if namespace == archive.namespace('analyses'):
                        writes += 1
                        if failure == 'artifact' and writes == 2:
                            raise OSError('合成产物保存失败')
                    if failure == 'course' and namespace == archive.namespace('course'):
                        raise OSError('合成指针保存失败')
                    return await original_put(store, namespace, key, value, **kwargs)

                with patch.object(InMemoryStore, 'aput', new=failing):
                    result = await program.apply(state, runtime)
                self.assertEqual(result['route'], 'notice')
                self.assertEqual(result['response']['error'], 'save_failed')
                self.assertFalse((await archive.course())['analysis_refs'])
                self.assertFalse((await archive.course())['analysis_done'])
                await program.notice({**state, **result}, runtime)
                saved = await archive.course()
                self.assertEqual(saved['failure'], 'save_failed')
                self.assertFalse(saved['analysis_refs'])
                self.assertEqual(saved['usage'], [{'receipt': original['receipt'], 'usage': original['usage']}])
                self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_multiple_analysis_calls_keep_later_valid_results(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        original = await self.analysis_response(archive, state,
            [self.analysis_record(sections[0], sections[0]['id'])])
        later = tool_response('analyse_sections', {'analyses': [self.analysis_record(sections[1])]})
        later_call = deepcopy(later['message']['tool_calls'][0])
        later_call['id'] = '合成第二个工具调用'
        state['response']['message']['tool_calls'].append(later_call)
        original = deepcopy(state['response'])
        await archive.put('calls', original['receipt'], {
            'status': 'complete', 'response': original, 'input': state['messages']})
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        self.assertEqual((await archive.course())['analysis_done'], [sections[1]['section_id']])
        self.assertEqual([item['section_id'] for item in result['job']['payload']['sections']],
                         [sections[0]['section_id']])
        self.assertEqual(state['response'], original)
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_changed_source_stops_before_saved_or_replayed_analysis_is_applied(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=1)
        await self.analysis_response(archive, state, [self.analysis_record(sections[0])])
        (self.root / '合成主题.md').write_text('合成资料的新版本', encoding='utf-8')
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'source_changed')
        self.assertFalse((await archive.course())['analysis_refs'])
        self.assertFalse((await archive.course())['analysis_done'])

    async def test_partial_publish_failure_does_not_enter_correction(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        original = await self.analysis_response(archive, state, [
            self.analysis_record(sections[0], sections[0]['id']), self.analysis_record(sections[1])])
        original_put = InMemoryStore.aput

        async def failing(store, namespace, key, value, **kwargs):
            if namespace == archive.namespace('course'):
                raise OSError('合成部分成果指针保存失败')
            return await original_put(store, namespace, key, value, **kwargs)

        with patch.object(InMemoryStore, 'aput', new=failing):
            result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'notice')
        self.assertEqual(result['response']['error'], 'save_failed')
        self.assertFalse((await archive.course())['analysis_refs'])
        await program.notice({**state, **result}, runtime)
        self.assertEqual((await archive.course())['usage'],
                         [{'receipt': original['receipt'], 'usage': original['usage']}])
        self.assertEqual((await archive.get('calls', original['receipt']))['response'], original)

    async def test_malformed_item_does_not_hide_valid_later_analysis(self):
        program, runtime, archive, state, sections = await self.analysis_fixture(count=2)
        await self.analysis_response(archive, state, [None, {'section_id': []}, self.analysis_record(sections[1])])
        result = await program.apply(state, runtime)
        self.assertEqual(result['route'], 'correct')
        self.assertEqual((await archive.course())['analysis_done'], [sections[1]['section_id']])
        self.assertEqual([item['section_id'] for item in result['job']['payload']['sections']],
                         [sections[0]['section_id']])

    async def test_full_graph_corrects_only_failed_analysis_then_processes_unreturned_sources(self):
        (self.root / '合成主题1.md').write_text('第二篇合成内容', encoding='utf-8')
        (self.root / '合成主题2.md').write_text('第三篇合成内容', encoding='utf-8')
        self.catalogue = Catalogue(self.root, self.root)
        self.services.catalogue = self.catalogue
        original = self.services.model.complete
        requests = []

        async def planned(messages, tools, operation, payload, **request_options):
            if operation != 'analyse':
                return await original(messages, tools, operation, payload)
            sections = payload['sections']
            requests.append([item['section_id'] for item in sections])
            if len(requests) == 1:
                return tool_response('analyse_sections', {'analyses': [
                    self.analysis_record(sections[0], sections[0]['id'])]})
            return tool_response('analyse_sections', {'analyses': [self.analysis_record(item) for item in sections]})

        self.services.model.complete = planned
        view = await self.prepare()
        self.assertEqual(view['activity']['kind'], 'lesson')
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[1], [requests[0][0]])
        self.assertTrue(all(len(items) == 1 for items in requests))
        self.assertEqual(len({item for group in requests for item in group}), 3)
        self.assertNotEqual(requests[2], requests[0])
        self.assertNotEqual(requests[3], requests[2])
        self.assertEqual(view['preparation'], {'analysed': 3, 'total': 3})
        course = await Archive(self.store, view['id']).course()
        self.assertEqual(len(course['usage']), len({item['receipt'] for item in course['usage']}))

    async def test_complete_graph_teaching_cycle(self):
        view = await self.prepare()
        self.assertEqual(view['activity']['kind'], 'lesson')
        seen = []
        for _ in range(9):
            if view['status'] == 'complete':
                break
            activity = view['activity']
            self.assertIsNotNone(activity)
            seen.append(activity['kind'])
            answer = {'selected': 'apply'} if activity['kind'] == 'choice' else {
                'text': '合成应用与个人归纳', 'action': 'continue'}
            if activity['kind'] == 'summary':
                draft = view['knowledge_summary']
                view = await self.confirm_notes(view)
                continue
            elif activity['kind'] == 'unit_boundary':
                answer = {'action': 'complete_course'}
            view = await self.resume(view, answer=answer)
        self.assertEqual(view['status'], 'complete')
        self.assertEqual(seen, ['lesson', 'example', 'choice', 'feedback', 'practice', 'feedback', 'summary', 'unit_boundary'])
        self.assertTrue(view['units'])
        self.assertNotIn('reasoning_content', str(view))

    async def test_pause_restores_same_waiting_activity_without_generation(self):
        view = await self.create()
        original = view['activity']['id']
        paused = await self.resume(view, kind='pause')
        self.assertEqual(paused['status'], 'paused')
        resumed = await self.resume(paused, kind='continue')
        self.assertEqual(resumed['activity']['id'], original)
        self.assertEqual(resumed['status'], 'waiting')

    async def test_graph_contains_real_business_subgraphs(self):
        nodes = self.graph.get_graph().nodes
        self.assertTrue({'guidance', 'preparation', 'teaching', 'wait', 'review'} <= set(nodes))
        detailed = self.graph.get_graph(xray=True)
        self.assertGreater(len(detailed.nodes), len(nodes))

    async def test_guide_revision_preserves_old_artifacts_and_replans(self):
        view = await self.create()
        first = view['activity']['id']
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        previous = list(view['guide_history'])
        view = await self.resume(view, kind='revise', activity_id=first, answer={'selected': 'exam'})
        self.assertEqual(view['phase'], 'guide')
        self.assertEqual(view['guide_history'][0]['answer']['selected'], 'exam')
        self.assertTrue(await Archive(self.store, self.config['configurable']['thread_id']).get(
            'activities', previous[1]['activity']['id']))

    async def test_pause_inflight_saves_result_then_reuses_without_call(self):
        original = self.services.model.complete
        calls = []
        archive = Archive(self.store, self.config['configurable']['thread_id'])

        async def pause(messages, tools, operation, payload, **request_options):
            calls.append(operation)
            result = await original(messages, tools, operation, payload)
            await archive.put('control', 'pause', {'requested': True})
            return result

        self.services.model.complete = pause
        view = await self.create()
        self.assertEqual(view['status'], 'paused')
        self.assertIsNone(view['activity'])
        self.services.model.complete = original
        view = await self.resume(view, kind='continue')
        self.assertEqual(view['status'], 'waiting')
        self.assertEqual(len(calls), 1)
        self.assertIsNone((await archive.course()).get('pending_result_ref'))

    async def test_uncertain_requires_explicit_charge_confirmation(self):
        original = self.services.model.complete

        async def uncertain(*args, **kwargs):
            raise AgentError('request_uncertain')

        self.services.model.complete = uncertain
        view = await self.create()
        self.assertEqual(view['status'], 'uncertain')
        self.services.model.complete = original
        view = await self.resume(view, kind='confirm_retry', confirm_possible_charge=True)
        self.assertEqual(view['activity']['kind'], 'choice')

    async def test_large_curriculum_is_not_limited_to_eight(self):
        original = self.services.model.complete

        async def large(messages, tools, operation, payload, **request_options):
            result = await original(messages, tools, operation, payload)
            if operation == 'analyse':
                return tool_response('analyse_sections', {'analyses': [{
                    'section_id': item['section_id'], 'summary': '合成多知识点', 'complete': True,
                    'concepts': [{'title': f'知识{index}', 'explanation': f'解释{index}', 'prerequisites': []}
                                 for index in range(180)]} for item in payload['sections']]})
            return result

        self.services.model.complete = large
        view = await self.prepare()
        self.assertEqual(len(view['units']), 180)
        self.assertEqual(view['preparation']['analysed'], view['preparation']['total'])

    async def test_saved_receipt_reused_and_local_reasoning_not_public(self):
        original = self.services.model.complete

        async def thinking(*args, **kwargs):
            result = await original(*args, **kwargs)
            return {**result, 'message': {**result['message'], 'reasoning_content': '合成私有教学推理'}}

        self.services.model.complete = thinking
        view = await self.create()
        self.assertNotIn('合成私有教学推理', str(view))
        course = await Archive(self.store, self.config['configurable']['thread_id']).course()
        protocol = await Archive(self.store, course['id']).get('protocols',
            (await Archive(self.store, course['id']).get('activities', course['activity_ref']))['protocol_ref'])
        self.assertIn('合成私有教学推理', str(protocol))

    async def test_invalid_product_waits_for_person_after_three_same_errors(self):
        calls = []

        async def invalid(*args, **kwargs):
            calls.append(True)
            return {'message': {'role': 'assistant', 'content': '没有合法工具'}, 'finish_reason': 'stop'}

        self.services.model.complete = invalid
        view = await self.create()
        self.assertEqual(len(calls), 3)
        self.assertEqual(view['status'], 'paused')
        self.assertEqual(view['failure'], 'monitoring_waiting')

    async def test_correction_feedback_normalizes_array_positions_and_preserves_failed_arguments(self):
        schema = next(item['function']['parameters'] for item in tools_for('teach')
                      if item['function']['name'] == 'ask_choice')
        first = {'title': '合成题', 'body': '选择', 'options': [
            {'id': 'a', 'label': 1}, {'id': 'b', 'label': '乙'}]}
        second = {'title': '合成题', 'body': '选择', 'options': [
            {'id': 'a', 'label': '甲'}, {'id': 'b', 'label': 99}]}
        details = [Program.output_failure('invalid_output',
            {'function': {'name': 'ask_choice', 'arguments': canonical(value)}}, schema,
            list(Draft202012Validator(schema).iter_errors(value)), [], {}) for value in (first, second)]
        self.assertEqual(details[0]['signature'], details[1]['signature'])
        self.assertEqual(details[0]['errors'][0]['path'], ['options', '*', 'label'])
        self.assertIn('recognition', details[0]['expected_fields'])
        self.assertNotEqual(details[0]['failed_call'], details[1]['failed_call'])

    async def test_review_requires_explicit_confirmation_and_keeps_personal_summary(self):
        view = await self.prepare()
        while view['activity']['kind'] != 'summary':
            activity = view['activity']
            answer = {'selected': 'apply'} if activity['kind'] == 'choice' else {
                'text': '合成个人方法：先确认输入，再检查输出', 'action': 'continue'}
            view = await self.resume(view, answer=answer)
        draft = view['knowledge_summary']
        view = await self.confirm_notes(view, edits={row['module_id']: row['markdown'] + '\n合成个人方法：先确认输入，再检查输出。\n' for row in draft['documents']})
        self.assertEqual(view['activity']['kind'], 'unit_boundary')
        view = await self.resume(view, answer={'action': 'complete_course'})
        archive = Archive(self.store, self.config['configurable']['thread_id'])
        course = await archive.course()
        self.assertEqual(len(course['review_refs']), 1)
        reference = course['review_refs'][0]
        review = await archive.get('reviews', reference)
        self.assertIn('合成个人方法', str(review))
        previous_calls = len(course['usage'])
        with self.assertRaisesRegex(AgentError, 'invalid_input'):
            await self.graph.ainvoke({'command': {'kind': 'review_complete', 'review_id': reference,
                'expected_revision': course['revision'], 'request_id': str(uuid.uuid4())}}, self.config)
        self.assertEqual(await archive.get('reviews', reference), review)
        self.assertEqual(len((await archive.course())['usage']), previous_calls)


if __name__ == '__main__':
    unittest.main()
