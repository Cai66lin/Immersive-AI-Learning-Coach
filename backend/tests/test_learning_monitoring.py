"""监测仅使用内存档案、假时钟和本批合成目录。"""

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'app/services/learning'))
from agent.contracts import AgentError, canonical
from agent.monitoring import DEFAULT_RULES, Monitor, validate_rules

FIXTURES = ROOT.parent / '.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/fixtures'


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class MemoryArchive:
    def __init__(self):
        self.rows = {}

    async def get(self, kind, key, default=None):
        return deepcopy(self.rows.get((kind, key), default))

    async def put(self, kind, key, value):
        canonical(value)
        self.rows[kind, key] = deepcopy(value)
        return key


class SafeCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        FIXTURES.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='monitoring-', dir=FIXTURES)
        self.addCleanup(self.directory.cleanup)
        self.fixture = Path(self.directory.name).resolve()
        self.environment = patch.dict(os.environ, {key: str(self.fixture) for key in ('TEMP', 'TMP', 'TMPDIR')})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        # Windows循环的内部socketpair先建立，业务执行期仍完全禁止连接。
        self.other_loop = asyncio.new_event_loop()
        self.addCleanup(self.other_loop.close)
        self.guarding = True
        def guard(event, arguments):
            if not self.guarding:
                return
            if event.startswith('socket.') and event in ('socket.connect', 'socket.getaddrinfo'):
                raise AssertionError('合成测试禁止联网')
            if event == 'open' and isinstance(arguments[0], (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(arguments[0])).resolve()
                mode, flags = arguments[1:3]
                if '.local-data' in path.parts:
                    raise AssertionError('合成测试禁止读取真实资料')
                writing = bool(mode and any(value in mode for value in 'wax+')) or bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT))
                if writing and not path.is_relative_to(self.fixture):
                    raise AssertionError('合成写入越界')
        sys.addaudithook(guard)
        self.addCleanup(lambda: setattr(self, 'guarding', False))
        self.clock, self.archive = Clock(), MemoryArchive()
        self.course = {'id': 'synthetic-course', 'learning_tools': {'version': 2, 'monitoring': {}}}
        self.monitor = Monitor(self.archive, self.course, self.clock, lambda: 'synthetic-utc')

    async def asyncTearDown(self):
        if self.monitor.status()['status'] in ('running', 'finishing'):
            self.monitor.finish(self.monitor.status()['attempt_id'], incomplete=True)
        await self.monitor.close()

    async def begin(self, attempt='a', request=None, **kwargs):
        await self.monitor.before_send(attempt, 'teach', request or {'target': 'one'}, run_id='run')
        self.monitor.begin(attempt, **kwargs)

    async def alert(self):
        await self.begin()
        self.clock.advance(120)
        self.monitor.check()
        return self.monitor.status()['event']

    async def choose(self, action, request_id='decision'):
        event = self.monitor.status()['event']
        return await self.monitor.decision(event['id'], event['revision'], action, request_id, run_id='run')


class MonitoringTests(SafeCase):
    async def test_mcp_model_feedback_and_physical_paths_stay_out_of_public_error_details(self):
        detail = self.correction_detail()
        detail['failed_call'] = {'name': 'edit_file', 'arguments': '{"path":"synthetic-physical-path","edits":[]}'}
        detail['tool_error'] = {'message': 'Invalid arguments: synthetic-physical-path'}
        detail['details'] = [{'path': ['arguments'], 'type': 'sdk_invalid_parameters', 'expected': '按声明修正参数。'}]
        await self.monitor.correction_error('target', 'teach', 'sdk-error', detail)
        public = self.monitor.status(include_details=True)['correction_error']
        self.assertNotIn('synthetic-physical-path', public)
        self.assertNotIn('tool_error', public)
        self.assertIn('sdk_invalid_parameters', public)
        self.assertIn('tool_error', detail)

    async def test_failed_correction_save_freezes_waiting_time_until_resumed(self):
        with patch.object(self.archive, 'put', side_effect=OSError('合成保存失败')):
            with self.assertRaises(AgentError):
                await self.monitor.correction_error('target', 'teach', 'r1', self.correction_detail())
        self.clock.advance(900)
        state = self.monitor.status()
        self.assertEqual(state['correction']['elapsed_seconds'], 0)
        self.assertFalse(state['correction']['active'])
        await self.monitor.flush()
        await self.begin('resumed')
        self.clock.advance(20)
        self.monitor.fragment('resumed', content='恢复执行')
        self.assertEqual(self.monitor.status()['correction']['elapsed_seconds'], 20)

    async def test_failed_monitor_save_keeps_current_read_active_until_real_finish(self):
        await self.monitor.correction_error('target', 'teach', 'r1', self.correction_detail())
        await self.begin('inflight')
        with patch.object(self.archive, 'put', side_effect=OSError('合成保存失败')):
            with self.assertRaises(AgentError):
                await self.monitor.flush()
        self.clock.advance(30)
        self.monitor.fragment('inflight', content='真实仍在读取')
        self.assertEqual(self.monitor.status()['correction']['elapsed_seconds'], 30)
        self.monitor.finish('inflight')
        self.clock.advance(900)
        self.assertEqual(self.monitor.status()['correction']['elapsed_seconds'], 30)
        await self.monitor.flush()

    @staticmethod
    def correction_detail(kind='type', body='合成参数'):
        return {'signature': {'tool': 'ask_choice', 'path': ['options', '*', 'label'], 'type': kind},
                'failed_call': {'name': 'ask_choice', 'arguments': body}, 'errors': [{'type': kind}]}

    async def test_correction_error_survives_valid_lookup_and_deduplicates_saved_response(self):
        detail = self.correction_detail()
        await self.monitor.correction_error('target', 'teach', 'r1', detail)
        self.monitor.observe_result('read_source', {'id': 'one'}, {'text': '新证据'}, progress=True)
        await self.monitor.correction_error('target', 'teach', 'r2', detail)
        state = await self.monitor.correction_error('target', 'teach', 'r3', detail)
        self.assertTrue(state['waiting'])
        self.assertEqual(state['correction']['error_count'], 3)
        self.assertEqual(state['event']['reason'], 'correction_repeated')
        replay = await self.monitor.correction_error('target', 'teach', 'r3', detail)
        self.assertEqual(replay['correction']['error_count'], 3)

    async def test_different_errors_reset_count_but_not_cross_request_active_time(self):
        await self.monitor.correction_error('target', 'teach', 'r1', self.correction_detail())
        await self.begin('one')
        self.clock.advance(300)
        self.monitor.fragment('one', content='持续有效输出')
        self.monitor.finish('one')
        await self.monitor.correction_error('target', 'teach', 'r2', self.correction_detail('required'))
        await self.begin('two')
        self.clock.advance(300)
        self.monitor.fragment('two', content='新的有效输出')
        state = self.monitor.status()
        self.assertEqual(state['correction']['error_count'], 1)
        self.assertEqual(state['correction']['elapsed_seconds'], 600)
        self.assertEqual(state['event']['reason'], 'correction_long')
        self.assertTrue(state['waiting'])

    async def test_correction_pause_restart_excludes_offline_time_and_completion_ends_window(self):
        await self.monitor.correction_error('target', 'teach', 'r1', self.correction_detail())
        self.clock.advance(45)
        await self.monitor.pause_correction()
        self.clock.advance(86400)
        recovered = Monitor(self.archive, {'id': self.monitor.course_id}, self.clock)
        await recovered.load()
        self.assertEqual(recovered.status()['correction']['elapsed_seconds'], 45)
        await recovered.before_send('new', 'teach', {'target': 'one'})
        recovered.begin('new')
        self.clock.advance(15)
        recovered.fragment('new', content='继续')
        recovered.finish('new')
        self.assertEqual(recovered.status()['correction']['elapsed_seconds'], 60)
        await recovered.complete_correction('target')
        self.assertIsNone(recovered.status()['correction'])
        await recovered.close()

    async def test_correction_continue_observation_requires_three_additional_same_errors(self):
        detail = self.correction_detail()
        for i in range(3):
            await self.monitor.correction_error('target', 'teach', f'r{i}', detail)
        await self.monitor.pause_correction()
        event = self.monitor.status()['event']
        await self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'observe')
        for i in range(3, 5):
            state = await self.monitor.correction_error('target', 'teach', f'r{i}', detail)
            self.assertFalse(state['waiting'])
        state = await self.monitor.correction_error('target', 'teach', 'r5', detail)
        self.assertTrue(state['waiting'])
        self.assertEqual(state['event']['id'], event['id'])

    async def test_correction_observation_recheck_uses_active_time_after_restart(self):
        detail = self.correction_detail()
        for i in range(3):
            await self.monitor.correction_error('target', 'teach', f'r{i}', detail)
        await self.monitor.pause_correction()
        event = self.monitor.status()['event']
        await self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'observe')
        await self.begin('observing')
        self.clock.advance(120)
        self.monitor.fragment('observing', content='进展')
        self.monitor.finish('observing')
        await self.monitor.pause_correction()
        self.clock.advance(86400)
        recovered = Monitor(self.archive, {'id': self.monitor.course_id}, self.clock)
        await recovered.load()
        self.assertFalse(recovered.status()['waiting'])
        await recovered.before_send('resumed', 'teach', {'target': 'one'})
        recovered.begin('resumed')
        self.clock.advance(180)
        recovered.fragment('resumed', content='继续进展')
        self.assertTrue(recovered.status()['waiting'])
        recovered.finish('resumed')
        await recovered.close()

    async def test_observation_baseline_is_reset_when_an_old_error_returns_after_a_different_error(self):
        detail = self.correction_detail()
        for i in range(3):
            await self.monitor.correction_error('target', 'teach', f'r{i}', detail)
        await self.monitor.pause_correction()
        event = self.monitor.status()['event']
        await self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'observe')
        await self.monitor.correction_error('target', 'teach', 'different', self.correction_detail('required'))
        for i in range(3, 6):
            state = await self.monitor.correction_error('target', 'teach', f'r{i}', detail)
        self.assertTrue(state['waiting'])
        self.assertEqual(state['correction']['error_count'], 3)

    async def test_correction_details_are_local_and_redacted_and_failed_save_closes_gate(self):
        self.monitor._secrets = ('synthetic-key',)
        detail = self.correction_detail(body='synthetic-key')
        with patch.object(self.archive, 'put', side_effect=OSError('合成保存失败')):
            with self.assertRaises(AgentError):
                await self.monitor.correction_error('target', 'teach', 'r1', detail)
        self.assertTrue(self.monitor.status()['unsaved'])
        with self.assertRaises(AgentError):
            await self.monitor.before_send('blocked', 'teach', {})
        await self.monitor.flush()
        public = self.monitor.status()
        self.assertNotIn('correction_error', public)
        self.assertNotIn('synthetic-key', canonical(self.archive.rows['monitoring', 'current']))
        self.assertIn('[已遮蔽]', self.monitor.status(include_details=True)['correction_error'])
        self.monitor._secrets = ('synthetic-quote"key',)
        protected = self.correction_detail(body=canonical({'api_key': 'unlisted-sensitive-value', 'text': 'synthetic-quote"key'}))
        await self.monitor.correction_error('target', 'teach', 'r2', protected)
        stored = self.monitor.status(include_details=True)['correction_error']
        self.assertNotIn('unlisted-sensitive-value', stored)
        self.assertNotIn('synthetic-quote', stored)

    async def test_denied_close_during_running_request_does_not_pause_correction_clock(self):
        await self.monitor.correction_error('target', 'teach', 'r1', self.correction_detail())
        await self.begin('running')
        self.clock.advance(30)
        with self.assertRaises(AgentError):
            await self.monitor.close()
        self.clock.advance(30)
        self.monitor.fragment('running', content='仍在执行')
        self.assertEqual(self.monitor.status()['correction']['elapsed_seconds'], 60)

    async def test_rules_and_safety_guards(self):
        self.assertEqual(validate_rules({}), DEFAULT_RULES)
        for value in ({'stall_seconds': False}, {'stall_seconds': 0}, {'unexpected': 1}):
            with self.assertRaises(AgentError):
                validate_rules(value)
        with self.assertRaises(AssertionError):
            (ROOT.parent / '.local-data/forbidden').read_bytes()
        with self.assertRaises(AssertionError):
            socket.getaddrinfo('invalid.example', 443)

    async def test_stall_requires_nonempty_content_reasoning_or_arguments(self):
        await self.begin()
        self.clock.advance(119)
        self.monitor.fragment('a', content=' \n')
        self.assertIsNone(self.monitor.status()['event'])
        self.clock.advance(1)
        self.monitor.check()
        event = self.monitor.status()['event']
        self.assertEqual(event['kind'], 'no_output')
        self.assertTrue(self.monitor.status()['waiting'])
        self.monitor.check()
        self.assertEqual(self.monitor.status()['event']['revision'], event['revision'])
        self.monitor.fragment('a', reasoning='合成推理')
        self.assertEqual(self.monitor.status()['event']['state'], 'resolved')
        self.assertFalse(self.monitor.status()['waiting'])
        self.clock.advance(119)
        self.monitor.fragment('a', arguments='{}')
        self.clock.advance(119)
        self.assertFalse(self.monitor.status()['waiting'])

    async def test_long_output_is_notice_and_does_not_close_send_gate(self):
        await self.begin()
        for _ in range(6):
            self.clock.advance(100)
            self.monitor.fragment('a', content='合成片段')
        status = self.monitor.status()
        self.assertEqual(status['event']['kind'], 'long_output')
        self.assertEqual(status['event']['severity'], 'info')
        self.assertFalse(status['waiting'])
        self.monitor.finish('a', result='新结果', progress=True)
        await self.monitor.before_send('b', 'teach', {'target': 'two'})

    async def test_three_identical_results_ignore_transport_ids_and_argument_spacing(self):
        for index in range(3):
            await self.begin(str(index))
            self.monitor.finish(str(index), result={'receipt': str(index), 'message': {'tool_calls': [
                {'id': str(index), 'function': {'name': 'tool', 'arguments': '{ "x": 1 }' if index else '{"x":1}'}}]}})
        self.assertEqual(self.monitor.status()['event']['kind'], 'repeated_result')
        self.assertEqual(self.monitor.status()['counts']['repeats'], 3)
        with self.assertRaises(AgentError) as stopped:
            await self.monitor.before_send('blocked', 'teach', {})
        self.assertEqual(stopped.exception.category, 'monitoring_waiting')

    async def test_progress_breaks_repeat_streak_and_different_target_does_not_merge(self):
        for attempt, target, progress in [('a', 'one', False), ('b', 'two', False), ('c', 'two', True), ('d', 'two', False)]:
            await self.begin(attempt, {'target': target})
            self.monitor.finish(attempt, result='same', progress=progress)
        self.assertIsNone(self.monitor.status()['event'])
        self.assertEqual(self.monitor.status()['counts']['repeats'], 1)

    async def test_observe_rechecks_after_five_minutes_and_merges_event(self):
        original = await self.alert()
        await self.choose('continue_observe')
        self.clock.advance(299)
        self.assertFalse(self.monitor.status()['waiting'])
        self.clock.advance(1)
        status = self.monitor.status()
        self.assertTrue(status['waiting'])
        self.assertEqual(status['event']['id'], original['id'])
        self.assertGreater(status['event']['revision'], original['revision'])

    async def test_observe_rechecks_after_three_more_repeats(self):
        for index in range(3):
            await self.begin(str(index))
            self.monitor.finish(str(index), result='same')
        original = self.monitor.status()['event']['id']
        await self.choose('continue_observe')
        for index in range(3, 6):
            await self.begin(str(index))
            self.monitor.finish(str(index), result='same')
            self.assertEqual(self.monitor.status()['waiting'], index == 5)
        self.assertEqual(self.monitor.status()['event']['id'], original)

    async def test_fragmented_secrets_never_enter_status_store_or_snapshot(self):
        await self.begin(request={'token': 'synthetic-private-token'}, secrets=('synthetic-private-token',))
        for field in ('content', 'reasoning', 'arguments'):
            for piece in ('prefix synthetic-', 'private-', 'token suffix'):
                self.monitor.fragment('a', **{field: piece})
                status = self.monitor.status(True)
                self.assertNotIn('synthetic-private-token', json.dumps(status))
                self.assertNotIn('synthetic-', status['partial'][field])
        self.monitor.finish('a', result='done')
        await self.monitor.boundary()
        raw = canonical(self.archive.rows['monitoring', 'current'])
        self.assertNotIn('synthetic-private-token', raw)
        self.assertIn('[已遮蔽]', raw)
        ordinary = self.monitor.status()
        self.assertNotIn('request', ordinary)
        self.assertNotIn('partial', ordinary)
        self.assertEqual(self.monitor.status(True)['partial']['content'], 'prefix [已遮蔽] suffix')

    async def test_state_is_canonical_and_reloads_without_course_mutation(self):
        original = deepcopy(self.course)
        await self.begin()
        self.monitor.fragment('a', content='合成')
        self.monitor.finish('a', result='done', progress=True)
        await self.monitor.boundary()
        other = Monitor(self.archive, self.course, self.clock, lambda: 'synthetic-utc')
        try:
            self.assertEqual((await other.load())['attempt_id'], 'a')
            self.assertEqual(other.status(True)['partial']['content'], '合成')
        finally:
            await other.close()
        self.assertEqual(self.course, original)
        self.assertTrue(all(kind in ('monitoring', 'monitoring-snapshots') for kind, _ in self.archive.rows))

    async def test_timer_detects_stall_without_fragment_or_http_poll(self):
        await self.begin()
        self.clock.advance(120)
        await asyncio.sleep(1.05)
        self.assertTrue(self.monitor.status()['waiting'])
        await self.monitor.boundary()
        self.assertEqual(self.archive.rows['monitoring', 'current']['event']['kind'], 'no_output')

    async def test_custom_rules_and_truncated_secret_prefix_are_safe(self):
        self.monitor.update_rules({'stall_seconds': 20})
        await self.begin(secrets=('synthetic-private-token',))
        self.monitor.fragment('a', content='synthetic-private-')
        self.clock.advance(20)
        self.assertTrue(self.monitor.status()['waiting'])
        self.monitor.finish('a', incomplete=True)
        await self.monitor.boundary()
        self.assertEqual(self.monitor.status(True)['partial']['content'], '[已遮蔽]')

    async def failed_preparation(self, kind):
        put = self.archive.put
        async def failing_put(row_kind, key, value):
            if row_kind == kind:
                raise OSError('合成保存失败')
            return await put(row_kind, key, value)
        with patch.object(self.archive, 'put', side_effect=failing_put):
            with self.assertRaises(AgentError) as failed:
                await self.monitor.before_send('unsent', 'teach', {'private': '合成未发送正文'}, run_id='run')
            self.assertEqual(failed.exception.category, 'monitoring_save_failed')
            state = self.monitor.status(True)
            self.assertEqual((state['status'], state['interrupt_state']), ('failed', 'failed'))
            self.assertEqual(state['counts'], {'requests': 0, 'finished': 0, 'repeats': 0})
            self.assertIsNone(state['started_at'])
            self.assertEqual(state['request'], '')
            self.assertTrue(state['unsaved'])
            self.assertIsNone(self.monitor._request)
            self.assertFalse(self.monitor.finish('other', failed=True))
            with self.assertRaises(AgentError):
                await self.monitor.before_send('blocked', 'teach', {})
            with self.assertRaises(AgentError):
                await self.monitor.flush()
        self.assertTrue(await self.monitor.flush())
        self.assertFalse(self.monitor.status()['waiting'])
        self.assertEqual(self.archive.rows['monitoring', 'current']['status'], 'failed')
        self.assertNotIn('合成未发送正文', canonical(self.archive.rows['monitoring-snapshots', 'unsent']))
        with self.assertRaises(AgentError) as reused:
            await self.monitor.before_send('unsent', 'teach', {})
        self.assertEqual(reused.exception.category, 'monitoring_attempt_reused')
        await self.begin('next')
        self.assertEqual(self.monitor.status()['counts']['requests'], 1)

    async def test_prepared_snapshot_failure_can_be_saved_without_any_send(self):
        await self.failed_preparation('monitoring-snapshots')

    async def test_prepared_current_failure_can_be_saved_without_any_send(self):
        await self.failed_preparation('monitoring')

    async def test_only_matching_prepared_attempt_finishes_as_unsent_failure(self):
        await self.monitor.before_send('unsent', 'teach', {'target': 'one'})
        self.assertFalse(self.monitor.finish('old', incomplete=True))
        self.assertEqual(self.monitor.status()['status'], 'prepared')
        self.assertTrue(self.monitor.finish('unsent', incomplete=True))
        self.assertFalse(self.monitor.finish('unsent', failed=True))
        await self.monitor.flush()
        state = self.monitor.status()
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['elapsed_seconds'], 0)
        self.assertEqual(state['counts']['requests'], 0)
        self.assertEqual(state['counts']['finished'], 0)
        self.assertIsNone(state['event'])
        await self.begin('next')

    async def test_rule_update_preserves_event_evidence_and_uses_new_recheck(self):
        for index in range(3):
            await self.begin(str(index))
            self.monitor.finish(str(index), result='same')
        before = deepcopy(self.monitor._state)
        rules = {'repeat_limit': 5, 'stall_seconds': 20, 'long_seconds': 70, 'recheck_seconds': 10}
        result = self.monitor.update_rules(rules)
        rules['stall_seconds'] = result['stall_seconds'] = 1
        self.assertEqual(self.monitor._state, before)
        self.assertEqual(self.monitor.rules['stall_seconds'], 20)
        with self.assertRaises(AgentError):
            self.monitor.update_rules({'stall_seconds': False})
        self.assertEqual(self.monitor._state, before)
        await self.choose('continue_observe')
        self.clock.advance(9)
        self.assertFalse(self.monitor.status()['waiting'])
        self.clock.advance(1)
        self.assertTrue(self.monitor.status()['waiting'])

    async def test_rule_update_rejects_prepared_running_and_finishing(self):
        await self.monitor.before_send('a', 'teach', {})
        for state in ('prepared', 'running', 'finishing'):
            self.assertEqual(self.monitor.status()['status'], state)
            with self.assertRaises(AgentError) as busy:
                self.monitor.update_rules({'stall_seconds': 20})
            self.assertEqual(busy.exception.category, 'activity_running')
            self.assertEqual(self.monitor.rules, DEFAULT_RULES)
            if state == 'prepared':
                self.monitor.begin('a')
            elif state == 'running':
                self.monitor.reading_complete('a')

    async def test_repeat_normalization_preserves_business_ids(self):
        for index in range(3):
            request = {'messages': [{'role': 'tool', 'tool_call_id': str(index), 'content': 'same'}],
                       'fingerprint': str(index), 'receipt': str(index), 'usage': {'total': index}}
            await self.begin(str(index), request=request)
            self.monitor.reading_complete(str(index))
            self.monitor.finish(str(index), result={'role': 'assistant', 'receipt': str(index), 'usage': {'total': index},
                'tool_calls': [{'id': str(index), 'function': {'name': 'save',
                    'arguments': '{"knowledge_id":"stable","source_id":"source-one","id":"business"}'}}]})
        self.assertEqual(self.monitor.status()['counts']['repeats'], 3)
        await self.choose('continue_observe')
        await self.begin('different', request=request)
        self.monitor.finish('different', result={'role': 'assistant', 'tool_calls': [{'id': 'transport',
            'function': {'name': 'save', 'arguments': '{"knowledge_id":"changed","source_id":"source-one","id":"business"}'}}]})
        self.assertEqual(self.monitor.status()['counts']['repeats'], 1)

    async def test_long_request_and_all_partial_channels_are_retained_in_full(self):
        prefix, suffix, secret = '前文' * 5000, '后文' * 5000, 'synthetic-long-secret'
        request = {'body': prefix + secret + suffix}
        await self.begin(request=request, secrets=(secret,))
        for field in ('content', 'reasoning', 'arguments'):
            for piece in (prefix + 'synthetic-', 'long-', 'secret' + suffix):
                self.monitor.fragment('a', **{field: piece})
        self.monitor.reading_complete('a')
        self.monitor.finish('a', result='saved', progress=True)
        await self.monitor.boundary()
        expected = prefix + '[已遮蔽]' + suffix
        current = self.archive.rows['monitoring', 'current']
        snapshot = self.archive.rows['monitoring-snapshots', 'a']
        self.assertEqual(json.loads(current['request'])['body'], expected)
        self.assertEqual(json.loads(snapshot['request'])['body'], expected)
        for field in ('content', 'reasoning', 'arguments'):
            self.assertGreater(len(current['partial'][field]), 8192)
            self.assertEqual(current['partial'][field], expected)
            self.assertEqual(snapshot['partial'][field], expected)
        self.assertNotIn(secret, canonical(current))

    async def test_network_finish_without_result_does_not_count_repeated_outcomes(self):
        for index in range(5):
            await self.begin(str(index))
            self.monitor.reading_complete(str(index))
            self.monitor.finish(str(index))
        self.assertEqual(self.monitor.status()['counts']['repeats'], 0)
        self.assertIsNone(self.monitor.status()['event'])

    async def test_cached_logical_results_are_observed_between_other_operations(self):
        await self.monitor.load()
        for index in range(3):
            self.monitor.observe_result('model', {'target': 'one'}, {'value': index})
            self.monitor.observe_result('search_web', {'query': 'same'}, {'items': ['cached']})
        self.assertEqual(self.monitor.status()['event']['kind'], 'repeated_result')
        self.assertEqual(self.monitor.status()['event']['evidence']['operation'], 'search_web')
        self.assertTrue(self.monitor.status()['waiting'])
        self.monitor.observe_result('save', {}, {'saved': True}, progress=True)
        self.assertFalse(self.monitor.status()['waiting'])

    async def test_evidence_audit_ids_are_ignored_but_source_and_memory_ids_are_kept(self):
        await self.monitor.load()
        for index in range(3):
            self.monitor.observe_result('search_web', {'query': 'same'}, {'items': [{'id': 'evidence-' + str(index),
                'operation_id': str(index), 'kind': 'web', 'source_id': 'source', 'memory_id': 'memory',
                'version': 'one', 'knowledge_id': 'knowledge', 'content': 'same'}]})
        self.assertEqual(self.monitor.status()['counts']['repeats'], 3)
        for field in ('source_id', 'memory_id', 'version', 'knowledge_id', 'content'):
            self.monitor.observe_result('save', {}, {}, progress=True)
            first = {'id': 'evidence-one', 'operation_id': 'one', 'kind': 'web', field: 'one'}
            second = {**first, 'id': 'evidence-two', 'operation_id': 'two', field: 'two'}
            self.monitor.observe_result('search_web', {}, [first])
            self.monitor.observe_result('search_web', {}, [second])
            self.assertEqual(self.monitor.status()['counts']['repeats'], 1)


if __name__ == '__main__':
    unittest.main()
