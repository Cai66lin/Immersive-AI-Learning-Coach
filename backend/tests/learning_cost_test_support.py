"""成本优化合成夹具；复用现有真实图、Store与检查点。"""

from copy import deepcopy
import unittest
import uuid
from agent.archive import Archive
import test_learning_agent_graph as fixtures


class LearningFixture(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.GraphTests.asyncSetUp
    asyncTearDown = fixtures.GraphTests.asyncTearDown
    create = fixtures.GraphTests.create
    resume = fixtures.GraphTests.resume
    prepare = fixtures.GraphTests.prepare
    analysis_fixture = fixtures.GraphTests.analysis_fixture
    analysis_record = fixtures.GraphTests.analysis_record
    analysis_response = fixtures.GraphTests.analysis_response
    confirm_notes = fixtures.GraphTests.confirm_notes

    async def paused_analysis(self, count=4):
        program, runtime, archive, state, sections = await self.analysis_fixture(count)
        course = await archive.course()
        course.update(status='paused', activity_ref=None, protocol_ref=None)
        course = await archive.publish(course, 'synthetic-pause', '合成停点')
        return program, runtime, archive, {**deepcopy(state), 'course': course}, sections
