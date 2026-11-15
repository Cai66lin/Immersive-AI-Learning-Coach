from copy import deepcopy

from learning_teaching_test_support import TeachingTest
from agent.archive import Archive
from agent.contracts import AgentError
from agent.review import ReviewRound


class ReviewTests(TeachingTest):
    async def test_paused_related_review_cannot_resume_old_body_after_correction_or_deletion(self):
        from learning_teaching_test_support import Index, memory_record
        from agent.memory import Memory
        memory = Memory(Index())
        record = await memory.change(self.store, 'related-create', record=memory_record(scope={'kind': 'general', 'versions': {}}))
        archive = Archive(self.store, 'b')
        await archive.put('units', 'u', {'title': '当前单元', 'concept_ids': []})
        await archive.put('evidence', 'e', {'memory_id': record['id'], 'memory_revision': record['revision']})
        course = {'id': 'b', 'unit_refs': ['u'], 'unit_index': 0, 'phase': 'learn', 'status': 'waiting',
            'activity_ref': 'original-activity', 'protocol_ref': 'original-protocol',
            'learning_tools': {'enabled': True, 'memory': True}, 'active_memory_refs': ['e']}
        review = ReviewRound(archive)
        await review.start(course, None, record['id'])
        saved_id = course['review_round']['review_id']
        await review.accept(course, {'activity_id': course['activity_ref'], 'answer': {'action': 'defer'}})
        corrected = await memory.change(self.store, 'related-edit', memory_id=record['id'],
            expected_revision=record['revision'], body='本人更正后的内容')
        with self.assertRaisesRegex(AgentError, 'memory_context_changed'):
            await review.start(course, saved_id)
        await memory.change(self.store, 'related-delete', memory_id=record['id'],
                            expected_revision=corrected['revision'], delete=True)
        with self.assertRaisesRegex(AgentError, 'memory_context_changed'):
            await review.start(course, saved_id)
        self.assertEqual(course['activity_ref'], 'original-activity')
        self.assertEqual(course['protocol_ref'], 'original-protocol')
        self.assertEqual((await archive.get('reviews', saved_id))['body'], record['body'])

    async def test_partial_course_review_restores_exact_learning_activity_and_current_stop_after_defer(self):
        archive = Archive(self.store, 'a')
        await archive.put('units', 'u', {'title': '单元', 'concept_ids': []})
        await archive.put('reviews', 'r', {'unit_id': 'u', 'body': '已确认小结', 'status': 'due_later'})
        course = {'id': 'a', 'review_refs': ['r'], 'phase': 'learn', 'status': 'waiting',
            'protocol_ref': 'unit-protocol', 'activity_ref': 'current-practice', 'unit_index': 1,
            'unit_activity_count': 4, 'unit_attempt_refs': ['answer-one'], 'unit_boundary': False,
            'consecutive_obstacles': 1, 'learning_tools': {'enabled': True}}
        original = deepcopy(course)
        review = ReviewRound(archive)
        await review.start(course, 'r')
        practice = course['activity_ref']
        await review.accept(course, {'activity_id': practice, 'answer': {'action': 'defer'}})
        self.assertEqual({key: course[key] for key in original}, original)
        course.update(activity_ref='later-practice', protocol_ref='later-protocol', unit_index=2)
        await review.start(course, 'r')
        self.assertEqual(course['activity_ref'], practice)
        await review.accept(course, {'activity_id': practice, 'answer': {'text': '本人独立应用', 'action': 'continue'}})
        feedback = await archive.artifact('activities', {'kind': 'feedback', 'body': '对应反馈', 'title': '核对'})
        course['activity_ref'] = feedback
        await review.accept(course, {'activity_id': feedback, 'answer': {'action': 'continue'}})
        self.assertEqual((course['activity_ref'], course['protocol_ref'], course['unit_index']),
                         ('later-practice', 'later-protocol', 2))
        self.assertEqual(course['unit_attempt_refs'], ['answer-one'])

    async def test_related_review_requires_current_authorized_memory_and_version(self):
        from learning_teaching_test_support import Index, memory_record
        from agent.memory import Memory
        memory = Memory(Index())
        record = await memory.change(self.store, 'create-related', record=memory_record(
            scope={'kind': 'versions', 'versions': {'python': '3.12'}}))
        archive = Archive(self.store, 'b')
        await archive.put('units', 'u', {'title': '当前单元', 'concept_ids': []})
        await archive.put('evidence', 'e', {'memory_id': record['id'], 'memory_revision': record['revision']})
        course = {'id': 'b', 'unit_refs': ['u'], 'unit_index': 0, 'phase': 'learn', 'status': 'waiting',
            'activity_ref': 'active', 'learning_tools': {'enabled': True, 'memory': True},
            'active_memory_refs': ['e'], 'knowledge_environment': {'python': '3.12'}}
        for changes in ({'active_memory_refs': []}, {'knowledge_environment': {'python': '3.11'}},
                        {'learning_tools': {'enabled': True, 'memory': False}}):
            with self.subTest(changes=changes), self.assertRaisesRegex(AgentError, 'review_unavailable'):
                await ReviewRound(archive).start({**course, **changes}, None, record['id'])
        active = deepcopy(course)
        await ReviewRound(archive).start(active, None, record['id'])
        self.assertEqual((await archive.get('reviews', active['review_refs'][0]))['body'], record['body'])
        await memory.change(self.store, 'delete-related', memory_id=record['id'], expected_revision=record['revision'], delete=True)
        with self.assertRaisesRegex(AgentError, 'review_unavailable'):
            await ReviewRound(archive).start(course, None, record['id'])

    async def test_real_answer_feedback_and_user_continue_complete_review(self):
        archive = Archive(self.store, 'a')
        await archive.put('units', 'u', {'title': '单元'})
        await archive.put('reviews', 'r', {'unit_id': 'u', 'body': '方法卡', 'status': 'due_later'})
        course = {'review_refs': ['r'], 'phase': 'complete', 'status': 'complete', 'protocol_ref': 'old', 'learning_tools': {'enabled': True}}
        review = ReviewRound(archive)
        await review.start(course, 'r')
        activity = course['activity_ref']
        self.assertEqual(course['status'], 'waiting')
        await review.accept(course, {'activity_id': activity, 'answer': {'text': '我的实际应用', 'action': 'continue'}})
        self.assertEqual((await review.payload(course))['review_attempt']['answer']['text'], '我的实际应用')
        feedback = await archive.artifact('activities', {'kind': 'feedback', 'title': '反馈', 'body': '具体建议'})
        course['activity_ref'] = feedback
        await review.accept(course, {'activity_id': feedback, 'answer': {'action': 'continue'}})
        self.assertEqual(course['phase'], 'complete')
        self.assertEqual(course['protocol_ref'], 'old')
        saved = await archive.get('reviews', 'r')
        self.assertEqual(saved['status'], 'reviewed')
        self.assertFalse(saved['mastery_claimed'])
        self.assertEqual(saved['feedback_ref'], feedback)

    async def test_card_or_skipping_does_not_create_review_evidence(self):
        archive = Archive(self.store, 'a')
        await archive.put('reviews', 'r', {'unit_id': 'u', 'body': '方法卡', 'status': 'due_later'})
        course = {'review_refs': ['r'], 'phase': 'complete', 'status': 'complete', 'protocol_ref': None, 'learning_tools': {'enabled': True}}
        await ReviewRound(archive).start(course, 'r')
        before = deepcopy(course)
        await ReviewRound(archive).accept(course, {'activity_id': course['activity_ref'], 'answer': {'action': 'defer'}})
        self.assertEqual(course['status'], 'complete')
        await ReviewRound(archive).start(course, 'r')
        self.assertEqual(course, before)
        self.assertEqual((await archive.get('reviews', 'r'))['status'], 'due_later')

    async def test_help_then_feedback_returns_to_question_without_review_completion(self):
        archive = Archive(self.store, 'a')
        await archive.put('units', 'u', {'title': '单元'})
        await archive.put('reviews', 'r', {'unit_id': 'u', 'body': '方法卡', 'status': 'due_later'})
        course = {'review_refs': ['r'], 'phase': 'complete', 'status': 'complete', 'protocol_ref': None, 'learning_tools': {'enabled': True}}
        review = ReviewRound(archive)
        await review.start(course, 'r'); original = course['activity_ref']
        await review.accept(course, {'activity_id': original, 'answer': {'action': 'help', 'text': '希望看一个提示'}})
        self.assertIsNone(course['review_round']['attempt_ref'])
        feedback = await archive.artifact('activities', {'kind': 'feedback', 'title': '提示', 'body': '一个提示'})
        course['activity_ref'] = feedback
        await review.accept(course, {'activity_id': feedback, 'answer': {'action': 'continue'}})
        self.assertEqual(course['activity_ref'], original)
        self.assertEqual(course['review_round']['stage'], 'practice')
        self.assertEqual((await archive.get('reviews', 'r'))['status'], 'due_later')

    async def test_legacy_course_cannot_enter_new_review_flow(self):
        with self.assertRaisesRegex(AgentError, 'review_unavailable'):
            await ReviewRound(Archive(self.store, 'a')).start({'review_refs': ['r']}, 'r')
