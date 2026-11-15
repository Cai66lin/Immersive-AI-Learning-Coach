"""本人审阅反馈与分页证据沿原任务冻结，完整记录保持。"""
from copy import deepcopy
from types import SimpleNamespace
import asyncio
import uuid
from unittest.mock import AsyncMock, patch
import httpx

from agent.contracts import AgentError
from agent.evidence import Evidence
from agent.input_projection import tool_result
from agent.note_tasks import NoteTasks
from learning_teaching_test_support import KnowledgeFixture, SyntheticMCP


class FeedbackTests(KnowledgeFixture):
    async def test_same_course_http_retry_cannot_overwrite_new_feedback_when_original_arrives_late(self):
        from agent.archive import Archive
        from agent.contracts import STATE_VERSION
        from agent.server import create_app
        identifier = str(uuid.uuid4())
        archive = Archive(self.store, identifier)
        course = {**self.course, 'id': identifier, 'state_version': STATE_VERSION, 'note_task_refs': []}
        await archive.put('units', self.unit_id, self.unit)
        await archive.put('course', 'current', course)
        summary = type(self.summary)(archive, self.memory)
        command = {'operation_id': 'original', 'previous_operation': None, 'text': 'A',
                   'proposal_revision': (await summary.preview(course))['revision']}
        entered, release = asyncio.Event(), asyncio.Event()
        original_put = self.store.aput
        held = False
        async def put(namespace, key, value):
            nonlocal held
            if namespace[-1] == 'knowledge-feedback-drafts' and value['text'] == 'A' and not held:
                held = True
                entered.set()
                await release.wait()
            await original_put(namespace, key, value)
        app = create_app(SimpleNamespace(store=self.store, memory=self.memory, catalogue=self.notes,
                                        close=AsyncMock()), 'debug')
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
            path = '/learning/courses/' + identifier + '/knowledge-notes'
            with patch.object(self.store, 'aput', put), patch.object(type(self.summary), 'note_call', AsyncMock(return_value=[])):
                first = asyncio.create_task(client.put(path, json=command))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    retry = asyncio.create_task(client.put(path, json=command))
                    await asyncio.wait({retry}, timeout=.5)
                    newer = {**command, 'operation_id': 'newer', 'previous_operation': 'original', 'text': 'B'}
                    if retry.done():
                        self.assertEqual((await retry).status_code, 200)
                        self.assertEqual((await client.put(path, json=newer)).status_code, 200)
                        release.set()
                    else:
                        release.set()
                        self.assertEqual((await retry).status_code, 200)
                        self.assertEqual((await client.put(path, json=newer)).status_code, 200)
                    self.assertEqual((await first).status_code, 200)
                    current = (await client.get(path)).json()
                    self.assertEqual(current['feedback_draft']['text'], 'B')
                    self.assertIsNone(current['feedback_recovery'])
                    self.assertEqual((await client.put(path, json=command)).status_code, 200)
                    self.assertEqual((await archive.get('knowledge-feedback-drafts', 'current'))['text'], 'B')
                finally:
                    release.set()
                    await first

    async def test_incomplete_feedback_receipt_blocks_new_operation_until_original_finishes(self):
        view = await self.summary.preview(self.course)
        command = {'operation_id': 'incomplete', 'proposal_revision': view['revision'],
                   'previous_operation': None, 'text': '原反馈'}
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'knowledge-feedback-edits' and value['status'] == 'complete'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.summary.save_feedback(self.course, command)
        self.store.fail = None
        with self.assertRaisesRegex(AgentError, 'summary_save_pending'):
            await self.summary.save_feedback(self.course, {**command, 'operation_id': 'next',
                'previous_operation': 'incomplete', 'text': '新反馈'})
        await self.summary.save_feedback(self.course, command)
        await self.summary.save_feedback(self.course, {**command, 'operation_id': 'next',
            'previous_operation': 'incomplete', 'text': '新反馈'})
        await self.summary.save_feedback(self.course, command)
        self.assertEqual((await self.summary.preview(self.course))['feedback_draft']['text'], '新反馈')

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.course.update(completed_units=[], analysis_refs={'s': ['analysis']}, unit_attempt_refs=[])
        await self.archive.put('analyses', 'analysis', {'concepts': self.concepts})
        self.services = SimpleNamespace(memory=self.memory, mcp=SyntheticMCP(self.root / 'mcp'))
        self.tasks = NoteTasks(self.archive, self.services)
        await self.tasks.create(self.course, {'title': '整理', 'body': '原收尾长文保持留档。'}, 'activity')
        self.key = self.course['active_note_task']

    async def test_feedback_frozen_with_seen_proposal_and_operation_keeps_old_generation(self):
        await self.tasks.begin(self.course)
        original = deepcopy(await self.tasks.get(self.key))
        feedback = {'text': '请核对适用条件，保留原术语与示例。', 'proposal_revision': 'seen-proposal',
                    'operation_id': 'user-feedback', 'origin': 'user'}
        task = await self.tasks.get(self.key)
        await self.tasks.restart(self.course, task, 'user-feedback', review_feedback=feedback)
        _, payload = await self.tasks.payload(self.course)
        self.assertEqual(payload['review_feedback'], feedback)
        self.assertEqual(task['generations'][0]['drafts'], original['drafts'])
        self.assertNotIn('原收尾长文', str(payload))
        feedback['text'] = '调用者之后改写不能影响冻结输入'
        self.assertNotEqual((await self.tasks.get(self.key))['review_feedback'], feedback)
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await self.tasks.restart(self.course, await self.tasks.get(self.key), 'user-feedback', review_feedback=feedback)

    async def test_long_web_result_projects_first_page_and_can_read_all_original_bytes(self):
        evidence = Evidence(self.archive, self.services)
        body = ('中文条件与API术语。\n' * 6000)
        rows = await evidence.register(self.course, [{'kind': 'web', 'representation': 'body',
            'url': 'https://example.com/official', 'content': body}], 'fetched-original')
        original = deepcopy(rows)
        projected = tool_result({'evidence': rows}, {'resources': {}, 'literal_markers': []})['evidence'][0]
        self.assertEqual(projected['content'], body[:12000])
        self.assertEqual(projected['next_offset'], 12000)
        self.assertEqual(projected['total_chars'], len(body))
        self.assertEqual(rows, original)
        offset, complete = 0, ''
        while offset is not None:
            page = await evidence.read(self.course, rows[0]['id'], offset=offset)
            complete += page['content']
            offset = page['next_offset']
        self.assertEqual(complete, body)
        self.assertEqual((await self.archive.get('evidence', rows[0]['id']))['content'], body)

    async def test_feedback_save_is_recoverable_and_cannot_overwrite_another_operation(self):
        view = await self.summary.preview(self.course)
        command = {'operation_id': 'save-feedback', 'proposal_revision': view['revision'],
                   'previous_operation': None, 'text': '请解释这个前提的来源。'}
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'knowledge-feedback-drafts'
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.summary.save_feedback(self.course, command)
        self.store.fail = None
        self.assertEqual((await self.summary.preview(self.course))['feedback_recovery'], command)
        saved = await self.summary.save_feedback(self.course, command)
        self.assertEqual(await self.summary.save_feedback(self.course, command), saved)
        current = await self.summary.preview(self.course)
        self.assertEqual(current['feedback_draft']['text'], command['text'])
        self.assertEqual(current['revision'], view['revision'])
        with self.assertRaisesRegex(AgentError, 'stale_summary'):
            await self.summary.save_feedback(self.course, {**command, 'operation_id': 'other-operation', 'text': '其他输入'})
        with self.assertRaisesRegex(AgentError, 'operation_conflict'):
            await self.summary.save_feedback(self.course, {**command, 'text': '改变同一操作内容'})
