"""仅用合成课程验证框架等待、调整和保存，不调用供应商。"""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import uuid

import test_learning_agent_graph as fixture
from agent.archive import Archive
from agent.contracts import AgentError
from agent.graph import Program


class FrameworkTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.GraphTests.asyncSetUp
    asyncTearDown = fixture.GraphTests.asyncTearDown
    create = fixture.GraphTests.create
    resume = fixture.GraphTests.resume

    async def ready(self):
        view = await self.create()
        view = await self.resume(view, answer={'selected': 'practice'})
        view = await self.resume(view, answer={'selected': 'beginner'})
        return await self.resume(view, kind='prepare', consent_body=True)

    def archive(self):
        return Archive(self.store, self.config['configurable']['thread_id'])

    async def test_complete_preparation_really_waits_before_teaching(self):
        view = await self.ready()
        self.assertEqual((view['phase'], view['status']), ('await_framework', 'waiting'))
        self.assertEqual(view['activity']['kind'], 'framework')
        self.assertTrue(view['framework']['awaiting_confirmation'])
        self.assertTrue(view['framework']['units'])
        self.assertEqual(view['preparation']['analysed'], view['preparation']['total'])
        self.assertNotIn('analysis_refs', view)

    async def test_explicit_confirmation_starts_teaching(self):
        view = await self.ready()
        view = await self.resume(view, kind='confirm_framework', framework_revision=1)
        self.assertEqual(view['phase'], 'learn')
        self.assertEqual(view['activity']['kind'], 'lesson')

    async def test_revision_reuses_analysis_and_keeps_old_artifacts_and_receipts(self):
        view = await self.ready()
        original = await self.archive().course()
        operations = []
        complete = self.services.model.complete

        async def tracked(messages, tools, operation, payload, course=None, **request_options):
            operations.append(operation)
            return await complete(messages, tools, operation, payload, course)

        with patch.object(self.services.model, 'complete', side_effect=tracked):
            view = await self.resume(view, kind='revise_framework', framework_revision=1,
                                     instruction='先给基础示例，适当拆分单元并调整深浅')
        current = await self.archive().course()
        self.assertEqual(view['phase'], 'await_framework')
        self.assertEqual(view['framework']['revision'], 2)
        self.assertEqual(operations, ['route'])
        self.assertEqual(current['analysis_refs'], original['analysis_refs'])
        self.assertEqual(current['sources'], original['sources'])
        self.assertEqual(current['framework_history'][0]['unit_refs'], original['unit_refs'])
        self.assertTrue(all([await self.archive().get('units', key) for key in original['unit_refs']]))
        self.assertEqual(current['usage'][:len(original['usage'])], original['usage'])

    async def test_pause_and_continue_do_not_confirm_or_regenerate(self):
        view = await self.ready()
        original = await self.archive().course()
        view = await self.resume(view, kind='pause')
        view = await self.resume(view, kind='continue')
        self.assertEqual((view['phase'], view['status']), ('await_framework', 'waiting'))
        self.assertEqual((await self.archive().course())['usage'], original['usage'])
        self.assertEqual(view['framework']['revision'], 1)

    async def test_stale_framework_revision_does_not_change_authoritative_course(self):
        view = await self.ready()
        original = await self.archive().course()
        with self.assertRaises(AgentError):
            await self.resume(view, kind='confirm_framework', framework_revision=99)
        self.assertEqual(await self.archive().course(), original)

    async def test_normalized_course_uses_one_framework_confirmation_path(self):
        await self.ready()
        course = await self.archive().course()
        course['workflow_version'] = 1
        course.update(phase='route', status='running')
        course = await self.archive().publish(course, str(uuid.uuid4()), '合成旧课')
        result = await Program(self.services).plan({'course_id': course['id']}, SimpleNamespace(store=self.store))
        self.assertEqual(result['course']['phase'], 'await_framework')

    async def test_framework_save_failure_preserves_confirmed_analysis(self):
        view = await self.ready()
        original = deepcopy(await self.archive().course())
        with patch.object(Archive, 'publish', side_effect=AgentError('save_failed')):
            with self.assertRaises(AgentError):
                await self.resume(view, kind='revise_framework', framework_revision=1, instruction='调整单元深浅')
        self.assertEqual(await self.archive().course(), original)
