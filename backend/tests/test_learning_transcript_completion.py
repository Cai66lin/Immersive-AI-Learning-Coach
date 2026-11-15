from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from learning_teaching_test_support import TeachingTest

FILE = Path(__file__).resolve().parents[1] / 'app/services/learning/transcript_completion.py'
SPEC = spec_from_file_location('synthetic_transcript_completion', FILE)
MODULE = module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
TranscriptCompletion, TranscriptFailure = MODULE.TranscriptCompletion, MODULE.TranscriptFailure


class TranscriptTests(TeachingTest):
    async def test_failed_intent_save_before_transcript_post_counts_zero_and_can_retry(self):
        import httpx, json
        from agent.archive import Archive
        from agent.contracts import AgentError
        from agent.monitoring import Monitor
        from agent.resource_budget import ResourceBudget
        from agent.transcripts import Transcripts
        archive = Archive(self.store, 'a')
        course = {'id': 'a', 'sources': [{'id': 's', 'revision': 'v1'}],
                  'learning_tools': {'enabled': True, 'transcript': True}}
        result = {'source_id': 's', 'revision': 'v1', 'charged_seconds': 2, 'transcript': {'text': '合成'}}
        calls = []
        def respond(request):
            body = json.loads(request.content); calls.append(body)
            return httpx.Response(200, json={'cached': None} if body.get('existing_only') else result)
        monitor = Monitor(archive, course)
        async def monitored(*_):
            return monitor
        service = Transcripts(lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(respond), **kw), monitored)
        failed = False
        def fail(ns, key, value):
            nonlocal failed
            if ns[-1] == 'transcript_calls' and value.get('sent') and value.get('status') == 'started' and not failed:
                failed = True
                return True
            return False
        self.store.fail = fail
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await service.read(archive, course, 's', 'one')
        ledger = await archive.get('resource_budget', 'current')
        self.assertTrue(ledger['operations']['one']['not_sent'])
        self.assertEqual(ledger['used']['transcript_requests'], 0)
        self.assertFalse((await archive.get('transcript_calls', 'one'))['sent'])
        self.assertTrue(all(body.get('existing_only') for body in calls))
        self.assertFalse((await ResourceBudget(archive, course).status())['pending'])
        self.store.fail = None
        self.assertEqual(await service.read(archive, course, 's', 'one'), result)
        self.assertEqual(sum(not body.get('existing_only') for body in calls), 1)
        self.assertEqual((await ResourceBudget(archive, course).status())['used']['transcript_requests'], 1)
        await monitor.close()

    async def test_cached_transcript_recovery_finishes_only_the_matching_attempt(self):
        from agent.archive import Archive
        from agent.contracts import identity, AgentError
        from agent.monitoring import Monitor
        from agent.resource_budget import ResourceBudget
        from agent.transcripts import Transcripts
        archive = Archive(self.store, 'a')
        source = {'id': 's', 'revision': 'v1'}
        course = {'id': 'a', 'sources': [source], 'learning_tools': {'enabled': True, 'transcript': True}}
        budget = ResourceBudget(archive, course)
        request = {'source': source, 'engine': None}
        await budget.reserve('one', {'transcript_requests': 1}, request)
        await budget.sent('one')
        monitor = Monitor(archive, course)
        await monitor.before_send('one', 'transcript', request)
        monitor.begin('one'); monitor.reading_complete('one')
        fingerprint = identity({'source': source, 'policy': course['learning_tools']})
        await archive.put('transcript_calls', 'one', {'fingerprint': fingerprint, 'status': 'started', 'sent': True})
        result = {'source_id': 's', 'revision': 'v1', 'charged_seconds': 2, 'transcript': {'text': '合成正文'}}
        await archive.put('transcript_results', 'one', result)
        async def monitored(*_):
            return monitor
        service = Transcripts(lambda **_: self.fail('完整结果恢复发生新HTTP请求'), monitored)
        for failure_kind in ('transcript_calls', 'resource_budget'):
            self.store.fail = lambda ns, key, value: ns[-1] == failure_kind
            with self.assertRaisesRegex(AgentError, 'save_failed'):
                await service.read(archive, course, 's', 'one')
            self.assertEqual(monitor.status()['status'], 'finishing')
        self.store.fail = None
        self.assertEqual(await service.read(archive, course, 's', 'one'), result)
        self.assertEqual(monitor.status()['status'], 'finished')
        self.assertEqual((await archive.get('transcript_calls', 'one'))['status'], 'complete')
        await monitor.before_send('two', 'transcript', request)
        self.assertEqual(await service.read(archive, course, 's', 'one'), result)
        self.assertEqual(monitor.status()['attempt_id'], 'two')
        monitor.finish('two', failed=True)
        await monitor.close()

    async def test_pause_after_audio_preparation_blocks_the_actual_transcription_send(self):
        service, calls = self.service()
        def stop():
            raise TranscriptFailure('paused')
        with self.assertRaisesRegex(TranscriptFailure, 'paused'):
            service.run(self.source(), self.policy(), 'stopped-before-cloud', before_send=stop)
        self.assertEqual(calls, ['subtitles', 'audio'])
        self.assertFalse(service.active)

    async def test_other_operation_cache_does_not_clear_unknown_original_charge(self):
        import httpx
        from agent.archive import Archive
        from agent.contracts import identity, AgentError
        from agent.resource_budget import ResourceBudget
        from agent.transcripts import Transcripts
        source = {'id': 's', 'revision': 'v1'}
        course = {'id': 'a', 'sources': [source], 'learning_tools': {'enabled': True, 'transcript': True,
            'version': 2}}
        archive = Archive(self.store, 'a'); budget = ResourceBudget(archive, course)
        await budget.reserve('one', {'transcript_requests': 1, 'transcript_seconds': 20}, {'source': source})
        await budget.sent('one'); await budget.settle('one', uncertain=True)
        await archive.put('transcript_calls', 'one', {'fingerprint': identity({'source': source, 'policy': course['learning_tools']}),
            'status': 'uncertain', 'error': 'transcript_request_uncertain', 'sent': True})
        result = {'source_id': 's', 'revision': 'v1', 'charged_seconds': 12,
                  'method': 'configured_transcriber', 'transcript': {'text': '合成缓存', 'segments': []}}
        same = False; calls = []
        def respond(request):
            import json
            self.assertTrue(json.loads(request.content)['existing_only']); calls.append(True)
            return httpx.Response(200, json={'cached': result, 'same_operation': same})
        service = Transcripts(lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs))
        with self.assertRaisesRegex(AgentError, 'transcript_request_uncertain'):
            await service.read(archive, course, 's', 'one')
        self.assertEqual((await budget.status())['used'].get('transcript_seconds'), None)
        self.assertTrue((await budget.status())['uncertain'])
        self.assertIsNone(await archive.get('transcript_results', 'one'))
        same = True
        self.assertEqual((await service.read(archive, course, 's', 'one'))['charged_seconds'], 12)
        self.assertEqual((await budget.status())['used']['transcript_seconds'], 12)
        self.assertFalse((await budget.status())['uncertain'])
        self.assertEqual(len(calls), 2)
    def service(self, *, subtitles=None, fail=False, seconds=12):
        calls = []
        class Downloader:
            def download_subtitles(self, url, output_dir):
                calls.append('subtitles')
                return subtitles
            def download(self, url, output_dir, **kwargs):
                calls.append('audio')
                p = Path(output_dir) / 'synthetic.wav'
                p.write_bytes(b'RIFF-synthetic-only')
                return SimpleNamespace(file_path=str(p))
        class Engine:
            def transcript(self, file_path):
                calls.append('transcribe')
                if fail:
                    raise TimeoutError('敏感异常')
                return {'text': '合成转录', 'segments': [{'text': '合成转录', 'start': 0, 'end': seconds}]}
        service = TranscriptCompletion(self.root / 'jobs', lambda _: Downloader(), lambda _: Engine(),
                                       lambda _: seconds, lambda _: True)
        return service, calls

    def source(self):
        return {'id': 's', 'revision': 'v1', 'platform': 'synthetic', 'url': 'https://example.com/video'}

    def policy(self):
        return {'enabled': True, 'transcript': True, 'download': True, 'audio': True,
                'transcriber': {'transcriber_type': 'synthetic'}, 'version': 2}

    async def test_platform_subtitles_and_saved_result_are_reused(self):
        service, calls = self.service(subtitles={'text': '合成字幕'})
        first = service.run(self.source(), self.policy(), 'one')
        self.assertEqual(first['method'], 'platform_subtitles')
        self.assertEqual(service.run(self.source(), self.policy(), 'one'), first)
        self.assertEqual(calls, ['subtitles'])

    async def test_missing_subtitles_use_existing_engine_once(self):
        service, calls = self.service()
        result = service.run(self.source(), self.policy(), 'one')
        self.assertEqual(result['seconds'], 12)
        self.assertEqual(calls, ['subtitles', 'audio', 'transcribe'])

    async def test_failure_remains_explicit_and_cannot_resend(self):
        service, calls = self.service(fail=True)
        for _ in range(2):
            with self.assertRaisesRegex(TranscriptFailure, 'transcript_request_uncertain'):
                service.run(self.source(), self.policy(), 'one')
        self.assertEqual(calls, ['subtitles', 'audio', 'transcribe'])
        self.assertNotIn('敏感异常', ''.join(p.read_text(encoding='utf-8') for p in self.root.rglob('*.json')))

    async def test_audio_authorization_duration_and_shutdown_are_enforced(self):
        service, calls = self.service(seconds=99)
        result = service.run(self.source(), self.policy(), 'over')
        self.assertEqual(result['charged_seconds'], 99)
        self.assertIn('transcribe', calls)
        service.closing = True
        with self.assertRaisesRegex(TranscriptFailure, 'exit_in_progress'):
            service.run(self.source(), self.policy(), 'close')

    async def test_complete_paid_result_survives_failed_save_and_flush_without_resend(self):
        service, calls = self.service()
        original = service._write
        def write(path, value):
            if path.name == 'result.json':
                raise OSError('合成磁盘故障')
            return original(path, value)
        with patch.object(service, '_write', side_effect=write):
            with self.assertRaisesRegex(TranscriptFailure, 'transcript_request_uncertain'):
                service.run(self.source(), self.policy(), 'one')
            self.assertEqual(len(service.unsaved), 1)
            with self.assertRaises(OSError):
                service.flush()
        self.assertTrue(service.flush())
        self.assertEqual(service.unsaved, {})
        result = service.run(self.source(), self.policy(), 'one')
        self.assertEqual(result['transcript']['text'], '合成转录')
        reused = service.run(self.source(), self.policy(), 'two')
        self.assertTrue(reused['reused'])
        self.assertEqual(reused['charged_seconds'], 0)
        self.assertEqual(calls.count('transcribe'), 1)

    async def test_registered_subtitle_hash_and_scope_are_checked(self):
        import hashlib
        import json
        service, calls = self.service()
        path = service.registered_root / 'backend/data/subtitles.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'text': '精确登记字幕'}), encoding='utf-8')
        reference = {'path': 'backend/data/subtitles.json', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                     'bytes': path.stat().st_size}
        source = {**self.source(), 'transcript_ref': reference}
        result = service.run(source, self.policy(), 'registered')
        self.assertEqual(result['method'], 'registered_transcript')
        self.assertEqual(calls, [])
        path.write_text('{}', encoding='utf-8')
        with self.assertRaisesRegex(TranscriptFailure, 'source_changed'):
            service.artifact(reference)
        with self.assertRaisesRegex(TranscriptFailure, 'source_denied'):
            service.artifact({**reference, 'path': 'settings/secret.json'})
