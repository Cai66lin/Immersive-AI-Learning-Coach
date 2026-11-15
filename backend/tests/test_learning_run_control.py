"""发送门、旧决策隔离与跨循环取消的合成验证。"""

import asyncio
from copy import deepcopy
import threading

from test_learning_monitoring import AgentError, MemoryArchive, Monitor, SafeCase


class RunControlTests(SafeCase):
    async def test_pause_waits_network_finish_and_boundary_reports_saved(self):
        await self.alert()
        status = await self.choose('pause_after_save')
        self.assertEqual(status['interrupt_state'], 'finishing')
        self.monitor.finish('a', result={'saved_later': True})
        self.assertEqual(self.monitor.status()['interrupt_state'], 'finished')
        self.assertFalse(await self.monitor.boundary())
        self.assertEqual(self.monitor.status()['interrupt_state'], 'saved')
        with self.assertRaises(AgentError):
            await self.monitor.before_send('b', 'teach', {})

    async def test_wrong_event_revision_run_and_replayed_request_cannot_mutate_state(self):
        event = await self.alert()
        before = deepcopy(self.monitor.status())
        for identifier, revision, run in [('other', event['revision'], 'run'),
                (event['id'], event['revision'] - 1, 'run'), (event['id'], event['revision'], 'old-run')]:
            with self.assertRaises(AgentError):
                await self.monitor.decision(identifier, revision, 'interrupt_now', 'bad', run)
            self.assertEqual(self.monitor.status(), before)
        await self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'once', 'run')
        accepted = deepcopy(self.monitor.status())
        await self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'once', 'run')
        self.assertEqual(self.monitor.status(), accepted)
        with self.assertRaises(AgentError):
            await self.monitor.decision(event['id'], event['revision'], 'interrupt_now', 'once', 'run')

    async def test_explicit_pause_survives_progress_until_explicit_continue(self):
        await self.alert()
        await self.choose('pause_after_save')
        self.monitor.fragment('a', content='读取恢复')
        self.monitor.finish('a', result='新成果', progress=True)
        self.assertFalse(await self.monitor.boundary())
        self.assertTrue(self.monitor.status()['waiting'])
        await self.choose('continue_observe', request_id='resume')
        await self.begin('b')

    async def test_http_decision_from_another_loop_uses_same_monitor(self):
        event = await self.alert()
        def decide():
            asyncio.set_event_loop(self.other_loop)
            return self.other_loop.run_until_complete(self.monitor.decision(event['id'], event['revision'], 'continue_observe', 'http', 'run'))
        status = await asyncio.to_thread(decide)
        self.assertFalse(status['waiting'])
        self.assertEqual(status['event']['state'], 'observing')

    async def test_old_attempt_fragments_and_finish_do_not_affect_next_attempt(self):
        await self.begin()
        self.monitor.finish('a', result='done', progress=True)
        await self.begin('b')
        before = deepcopy(self.monitor.status(True))
        self.assertFalse(self.monitor.fragment('a', content='旧数据'))
        self.assertFalse(self.monitor.finish('a', result='旧结果', incomplete=True))
        self.assertEqual(self.monitor.status(True), before)
        with self.assertRaises(AgentError):
            self.monitor.begin('a')

    async def test_interrupt_without_callback_never_claims_cancelled(self):
        await self.alert()
        status = await self.choose('interrupt_now')
        self.assertEqual(status['interrupt_state'], 'unavailable')
        self.assertEqual(status['status'], 'running')
        self.monitor.finish('a', incomplete=True)
        self.assertEqual(self.monitor.status()['status'], 'incomplete')

    async def test_cancel_runs_on_execution_loop_and_finish_confirms_actual_outcome(self):
        loop = self.other_loop
        started, cancelled = threading.Event(), threading.Event()
        execution_threads = []
        def worker():
            asyncio.set_event_loop(loop)
            started.set()
            loop.run_forever()
        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            def cancel():
                execution_threads.append(threading.get_ident())
                cancelled.set()
            await self.begin(cancel=cancel, loop=loop)
            self.clock.advance(120)
            self.monitor.check()
            status = await self.choose('interrupt_now')
            self.assertIn(status['interrupt_state'], ('requested', 'dispatched'))
            self.assertTrue(await asyncio.to_thread(cancelled.wait, 2))
            self.assertEqual(execution_threads, [thread.ident])
            self.assertEqual(self.monitor.status()['status'], 'running')
            self.monitor.finish('a', incomplete=True)
            self.assertEqual(self.monitor.status()['interrupt_state'], 'incomplete')
            self.assertTrue(self.monitor.status()['waiting'])
        finally:
            loop.call_soon_threadsafe(loop.stop)
            await asyncio.to_thread(thread.join, 2)

    async def test_late_scheduled_cancel_cannot_cancel_next_attempt(self):
        callbacks = []
        class DelayedLoop:
            def is_closed(self):
                return False
            def call_soon_threadsafe(self, callback):
                callbacks.append(callback)
        cancelled = []
        await self.begin(cancel=lambda: cancelled.append('a'), loop=DelayedLoop())
        self.clock.advance(120)
        self.monitor.check()
        await self.choose('interrupt_now')
        self.monitor.finish('a', result='done', progress=True)
        await self.choose('continue_observe', request_id='resume')
        await self.begin('b')
        callbacks.pop()()
        self.assertEqual(cancelled, [])
        self.assertEqual(self.monitor.status()['attempt_id'], 'b')

    async def test_actual_task_cancel_requires_finish_to_mark_incomplete(self):
        async def pending():
            await asyncio.Future()
        task = asyncio.create_task(pending())
        try:
            await self.begin(cancel=task.cancel)
            self.clock.advance(120)
            self.monitor.check()
            await self.choose('interrupt_now')
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(self.monitor.status()['status'], 'running')
            self.monitor.finish('a', incomplete=True)
            self.assertEqual(self.monitor.status()['status'], 'incomplete')
        finally:
            task.cancel()

    async def test_archive_failure_closes_send_gate_and_never_changes_course(self):
        original = deepcopy(self.course)
        class FailedArchive(MemoryArchive):
            async def put(self, *args):
                raise AgentError('save_failed')
        monitor = Monitor(FailedArchive(), self.course, self.clock)
        with self.assertRaises(AgentError):
            await monitor.before_send('a', 'teach', {})
        self.assertEqual(self.course, original)
        with self.assertRaises(AgentError):
            await monitor.close()

    async def test_close_prevents_starting_an_already_prepared_request(self):
        await self.monitor.before_send('a', 'teach', {})
        await self.monitor.close()
        with self.assertRaises(AgentError) as stopped:
            self.monitor.begin('a')
        self.assertEqual(stopped.exception.category, 'monitoring_waiting')

    async def test_reading_complete_detaches_queued_cancel_during_graph_save(self):
        callbacks, cancelled = [], []
        class DelayedLoop:
            def is_closed(self):
                return False
            def call_soon_threadsafe(self, callback):
                callbacks.append(callback)
        await self.begin(cancel=lambda: cancelled.append('graph'), loop=DelayedLoop())
        self.clock.advance(120)
        self.monitor.check()
        await self.choose('interrupt_now')
        self.assertFalse(self.monitor.reading_complete('old-attempt'))
        self.assertTrue(self.monitor.reading_complete('a'))
        self.assertFalse(self.monitor.reading_complete('a'))
        elapsed = self.monitor.status()['elapsed_seconds']
        callbacks.pop()()
        self.assertEqual(cancelled, [])
        self.clock.advance(1000)
        self.assertEqual(self.monitor.status()['status'], 'finishing')
        self.assertEqual(self.monitor.status()['elapsed_seconds'], elapsed)
        await self.choose('interrupt_now', request_id='after-reading')
        self.assertEqual(cancelled, [])
        self.assertEqual(self.monitor.status()['interrupt_state'], 'finishing')
        with self.assertRaises(AgentError):
            await self.monitor.close()
        self.monitor.finish('a', result='完整且已保存', progress=True)
        self.assertEqual(self.monitor.status()['status'], 'finished')
        self.assertEqual(self.monitor.status()['elapsed_seconds'], elapsed)

    async def test_snapshot_failure_retains_memory_and_flush_never_resends_sdk(self):
        class RecoverableArchive(MemoryArchive):
            broken = False
            async def put(self, *args):
                if self.broken:
                    raise AgentError('save_failed')
                return await super().put(*args)
        self.archive = RecoverableArchive()
        self.monitor = Monitor(self.archive, self.course, self.clock)
        cancelled = []
        await self.begin(cancel=lambda: cancelled.append('cancelled'), secrets=('synthetic-secret',))
        self.archive.broken = True
        self.clock.advance(1)
        self.assertTrue(self.monitor.fragment('a', content='synthetic-secret正文'))
        await asyncio.sleep(.02)
        self.assertTrue(self.monitor.status()['unsaved'])
        self.assertEqual(self.monitor.status()['status'], 'running')
        self.assertEqual(cancelled, [])
        self.assertEqual(self.monitor.status(True)['partial']['content'], '[已遮蔽]正文')
        self.monitor.reading_complete('a')
        with self.assertRaises(AgentError):
            await self.monitor.before_send('blocked', 'teach', {})
        with self.assertRaises(AgentError):
            await self.monitor.close()
        self.archive.broken = False
        self.assertTrue(await self.monitor.flush())
        self.assertFalse(self.monitor.status()['unsaved'])
        self.assertEqual(self.monitor.status()['status'], 'finishing')
        with self.assertRaises(AgentError):
            await self.monitor.close()
        self.monitor.finish('a', result='Graph已保存', progress=True)
        self.assertTrue(await self.monitor.boundary())
        self.assertEqual(self.monitor.status()['counts']['requests'], 1)
        self.assertEqual(cancelled, [])
        self.assertEqual(self.archive.rows['monitoring-snapshots', 'a']['partial']['content'], '[已遮蔽]正文')

    async def test_decision_idempotency_survives_more_than_128_decisions_and_reload(self):
        original = await self.alert()
        for index in range(140):
            await self.choose('continue_observe', request_id=str(index))
        current = self.monitor.status()
        restored = Monitor(self.archive, self.course, self.clock)
        try:
            loaded = await restored.load()
            await restored.decision(original['id'], original['revision'], 'continue_observe', '0', 'run')
            self.assertEqual(restored.status()['event']['revision'], loaded['event']['revision'])
            self.assertEqual(len(self.archive.rows['monitoring', 'current']['decisions']), 140)
            with self.assertRaises(AgentError) as conflict:
                await restored.decision(original['id'], original['revision'], 'interrupt_now', '0', 'run')
            self.assertEqual(conflict.exception.category, 'operation_conflict')
        finally:
            await restored.close()


if __name__ == '__main__':
    import unittest
    unittest.main()
