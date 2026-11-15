"""明确模型映射与暂停接回；已取得响应、补图预算及收费不确定均保留。"""

import importlib.util
import json
from pathlib import Path
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.resume import attach_run, documents, latest_version
from bilinote_runtime.note_repository.contracts import digest


class ResumeTests(RepositoryCase):
    def test_partial_result_mapping_preserves_spent_automatic_repair_budget(self):
        from bilinote_runtime.note_repository.binding import bind_run
        from bilinote_runtime.note_repository.stages import StageLedger
        from bilinote_runtime.note_repository.resume import repair_budget
        with bind_run(self.repository, 'run-1') as binding:
            source = binding.workspace / 'video.mp4'
            source.write_bytes(b'synthetic-video')
            StageLedger(binding).run('media', lambda: {'video_path': str(source)}, artifacts=lambda: [(source, 'postprocess')])
        self.repository.publish('run-1', {'markdown': '合成未补齐成果', 'completion': {'status': 'partial', 'failed': 1}})
        with self.repository.database.transaction() as connection:
            repair_budget(self.repository, connection, 'run-1', automatic_attempts=2, manual=False, state='failed')
        result = attach_run(self.repository, 'run-1', target=None, operation_id='repair-resume', confirmed=True)
        self.assertTrue(result['repair_only'])
        job = self.queue.get_job('note-1', 1, 'repair')
        self.assertEqual(job['automatic_attempts'], 2)
        self.assertEqual(job['state'], 'failed')
        self.assertFalse(self.queue.has_runnable())
        self.assertFalse(self.queue.task_snapshot('note-1')['can_resume'])

    def setUp(self):
        super().setUp()
        path = Path(__file__).resolve().parents[1] / 'app/services/task_queue_repository.py'
        spec = importlib.util.spec_from_file_location('resume_queue', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.queue = module.QueueRepository(self.repository.database.path, note_repository=self.repository)
        self.repository.create_note(note_id='note-1')
        self.repository.start_run('note-1', {'model_name': 'synthetic', 'provider_id': 'original-provider',
            'platform': 'synthetic', 'video_url': 'https://synthetic.invalid/video', 'quality': 'medium'}, run_id='run-1')
        self.repository.save_stage('run-1', 'configuration', {'transcriber_type': 'synthetic', 'whisper_model_size': 'tiny'})
        self.source = {'provider_id': 'original-provider', 'provider_type': 'built-in', 'model_name': 'synthetic',
                       'endpoint': 'https://synthetic.invalid/v1', 'revision': None}
        self.repository.save_stage('run-1', 'model_binding', self.source)
        self.target = {'binding': {**self.source, 'provider_id': 'local-provider'}, 'registry_binding': {'model_id': 1, 'revision': 'model-revision'}}

    def attach(self, operation='mapping-1', target=None):
        return attach_run(self.repository, 'run-1', target=self.target if target is None else target, operation_id=operation, confirmed=True)

    def test_explicit_mapping_registers_same_run_paused_and_preserves_original_intent(self):
        result = self.attach()
        self.assertTrue(result['paused'])
        self.assertEqual(result['model_requests'], 0)
        self.assertEqual(self.repository.run('run-1')['request']['provider_id'], 'original-provider')
        self.assertEqual(self.queue.get_job('note-1', 1)['payload']['provider_id'], 'local-provider')
        self.assertFalse(self.queue.has_runnable())
        self.assertTrue(self.queue.task_snapshot('note-1')['can_resume'])
        self.queue.control_task('note-1', 'resume', 1)
        self.assertTrue(self.queue.has_runnable())

    def test_mapping_receipt_replay_does_not_duplicate_job_or_stage(self):
        saved = self.attach()
        self.assertEqual(saved, self.attach())
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM jobs WHERE kind='generate'").fetchone()[0], 1)
            self.assertEqual(latest_version(documents(self.repository, 'run-1', connection), 'resume-map')['version'], 0)

    def test_different_endpoint_or_model_is_not_guessed_equivalent(self):
        for fields in ({'endpoint': 'https://different.invalid'}, {'model_name': 'different-model'}):
            target = {**self.target, 'binding': {**self.target['binding'], **fields}}
            with self.assertRaisesRegex(RepositoryError, 'model_not_equivalent'):
                self.attach(target=target)
        self.assertIsNone(self.queue.get_job('note-1', 1))

    def test_uncertain_call_prevents_mapping_and_never_resets_its_record(self):
        call = self.repository.begin_call('run-1', 'part-1', 'synthetic-digest')
        with self.assertRaisesRegex(RepositoryError, 'charge_uncertain'):
            self.attach()
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute('SELECT state FROM note_calls WHERE id=?', (call['id'],)).fetchone()[0], 'intent')

    def test_saved_call_keeps_original_binding_and_new_call_records_confirmed_target(self):
        first = self.repository.begin_call('run-1', 'part-1', 'synthetic-first')
        self.repository.finish_call(first['id'], {'content': '已取得的合成响应'})
        self.attach()
        self.repository.begin_call('run-1', 'part-2', 'synthetic-second')
        with closing(self.repository.database.connect()) as connection:
            bindings = [json.loads(row[0]) for row in connection.execute('SELECT binding FROM note_calls ORDER BY created,id')]
        self.assertEqual(bindings[0], self.source)
        self.assertEqual(bindings[1], self.target)
        self.assertEqual(self.repository.begin_call('run-1', 'part-1', 'synthetic-first')['result'], {'content': '已取得的合成响应'})

    def test_attach_failure_rolls_back_mapping_and_scheduler_together(self):
        def fault(point):
            if point == 'stage_before_commit':
                raise OSError('合成登记保存失败')
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.attach()
        self.assertIsNone(self.queue.get_job('note-1', 1))
        self.assertFalse(any(row['stage'].startswith('resume-map:') for row in self.repository.stages('run-1')))

    def test_zip_roundtrip_mapping_reuses_saved_stage_and_model_response(self):
        from unittest.mock import Mock
        from bilinote_runtime.note_repository import NoteRepository
        from bilinote_runtime.note_repository.archive import Archives
        from bilinote_runtime.note_repository.importer import Imports
        from bilinote_runtime.note_repository.binding import bind_run
        from bilinote_runtime.note_repository.stages import StageLedger
        from bilinote_runtime.note_repository.calls import PaidCalls
        with bind_run(self.repository, 'run-1') as binding:
            file = binding.workspace / 'audio.mp3'
            file.write_bytes(b'synthetic-audio')
            StageLedger(binding).run('media', lambda: {'audio_path': str(file)}, lambda: [(file, 'summary')])
        call = self.repository.begin_call('run-1', 'summary-0', digest({'model': 'synthetic'}))
        response = {'choices': [{'content': '合成已计费响应', 'finish_reason': 'stop'}], 'usage': {}}
        self.repository.finish_call(call['id'], response)
        self.repository.set_run_state('run-1', 'paused')
        archive = Archives(self.repository)
        operation = archive.export()
        destination = NoteRepository(self.root / 'roundtrip', free_bytes=lambda: 20 * 1024 ** 3)
        imports = Imports(destination)
        imports.create('import-1')
        with archive.artifact(operation['id']).open('rb') as stream:
            imports.upload('import-1', stream)
        imports.preflight('import-1')
        imports.publish('import-1')
        queue = type(self.queue)(destination.database.path, note_repository=destination)
        self.assertFalse(queue.has_runnable())
        attach_run(destination, 'run-1', target=self.target, operation_id='resume-1', confirmed=True)
        self.assertFalse(queue.has_runnable())
        queue.control_task('note-1', 'resume', 1)
        job = queue.claim()
        self.assertEqual(job['payload']['provider_id'], 'local-provider')
        with bind_run(destination, 'run-1') as binding:
            callback = Mock(side_effect=AssertionError('不得重下载'))
            media = StageLedger(binding).run('media', callback)
            self.assertEqual(Path(media['audio_path']).read_bytes(), b'synthetic-audio')
            callback.assert_not_called()
            client = Mock()
            recovered = PaidCalls(binding).invoke(client, 'summary-0', {'model': 'synthetic'})
            self.assertEqual(recovered.choices[0].message.content, '合成已计费响应')
            client.with_options.return_value.chat.completions.create.assert_not_called()
