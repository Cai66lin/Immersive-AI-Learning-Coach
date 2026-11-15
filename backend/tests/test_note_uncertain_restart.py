"""合成不确定调用的明确新运行、事务幂等和无敏感文本诊断。"""
import importlib.util
import json
import ast
import asyncio
import sys
import types
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run
from bilinote_runtime.note_repository.calls import PaidCalls
from bilinote_runtime.note_repository.call_failures import classify


class UncertainRestartTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[1] / 'app/services/task_queue_repository.py'
        spec = importlib.util.spec_from_file_location('uncertain_synthetic_queue', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.Queue = module.QueueRepository
        self.queue = self.Queue(self.repository.database.path, note_repository=self.repository)
        original = self.note_run()
        self.head = self.repository.publish(original['run_id'], {'markdown': '原始合成成果'})['revision_id']
        self.form = {'model_name': 'synthetic', 'video_understanding': True, 'video_interval': 6, 'grid_size': [2, 2]}
        self.job = self.queue.enqueue_generation('note-1', self.form)
        self.run = self.queue.canonical_run('note-1', self.job['generation'])
        self.call = self.repository.begin_call(self.run['id'], 'summary-0', 'synthetic-request')
        self.repository.finish_call(self.call['id'], uncertain=True)
        self.confirmation = {'run_id': self.run['id'], 'operation_id': 'restart-1', 'confirmed': True}

    def submit(self, confirmation=None, **form):
        return self.queue.enqueue_generation('note-1', {**self.form, **form,
            'restart_confirmation': self.confirmation if confirmation is None else confirmation})

    def record(self, table, identity):
        with closing(self.repository.database.connect()) as connection:
            return dict(connection.execute('SELECT * FROM ' + table + ' WHERE id=?', (identity,)).fetchone())

    def test_confirmation_creates_one_new_generation_and_retains_all_old_evidence(self):
        old_run, old_call = self.record('note_runs', self.run['id']), self.record('note_calls', self.call['id'])
        new = self.submit()
        self.assertEqual(new['generation'], self.job['generation'] + 1)
        self.assertEqual(self.record('note_runs', self.run['id']), old_run)
        self.assertEqual(self.record('note_calls', self.call['id']), old_call)
        self.assertEqual(self.repository.get('note-1')['head'], self.head)
        self.assertNotIn('restart_confirmation', new['payload'])
        current = self.queue.canonical_run('note-1', new['generation'])
        self.assertEqual(current['base_head'], self.head)
        self.assertFalse(current['uncertain'])
        self.assertNotIn('restart_confirmation', current['request'])

    def test_duplicate_confirmation_does_not_create_another_job_or_run(self):
        first = self.submit()
        second = self.submit()
        self.assertEqual(first['id'], second['id'])
        self.assertEqual(first['generation'], second['generation'])
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_runs').fetchone()[0], 3)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_receipts WHERE kind='uncertain_restart'").fetchone()[0], 1)

    def test_submission_receipt_can_be_checked_readonly_without_reposting(self):
        self.assertEqual(self.queue.generation_submission('note-1', 'restart-1'), {'found': False})
        new = self.submit()
        before = self.record('note_runs', new['run_id'])
        result = self.queue.generation_submission('note-1', 'restart-1')
        self.assertEqual(result, {'found': True, 'task_id': 'note-1', 'generation': new['generation'], 'run_id': new['run_id']})
        self.assertEqual(self.record('note_runs', new['run_id']), before)
        with self.assertRaisesRegex(RepositoryError, 'idempotency_conflict'):
            self.queue.generation_submission('another-note', 'restart-1')

    def test_concurrent_same_confirmation_has_only_one_new_generation(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.submit(), range(2)))
        self.assertEqual(results[0]['id'], results[1]['id'])
        self.assertEqual(results[0]['generation'], results[1]['generation'])

    def test_changed_payload_with_same_operation_is_conflict(self):
        self.submit()
        with self.assertRaisesRegex(RepositoryError, 'idempotency_conflict'):
            self.submit(model_name='different-synthetic')

    def test_no_confirmation_or_cancelled_confirmation_never_creates_a_run(self):
        with self.assertRaisesRegex(RepositoryError, 'restart_confirmation_required'):
            self.queue.enqueue_generation('note-1', self.form)
        for confirmation in ({**self.confirmation, 'confirmed': False},
                             {**self.confirmation, 'confirmed': 'true'},
                             {**self.confirmation, 'unknown': 'discard'}):
            with self.subTest(confirmation=confirmation), self.assertRaisesRegex(RepositoryError, 'restart_confirmation_required'):
                self.submit(confirmation)
        self.assertEqual(self.queue.canonical_run('note-1', self.job['generation'])['uncertain'], 1)

    def test_changed_previous_run_is_rejected(self):
        with self.assertRaisesRegex(RepositoryError, 'restart_confirmation_expired'):
            self.submit({**self.confirmation, 'run_id': 'not-current'})
        self.submit()
        with self.assertRaisesRegex(RepositoryError, 'restart_confirmation_expired'):
            self.submit({**self.confirmation, 'operation_id': 'second-operation'})

    def test_confirmation_cannot_restart_a_different_note(self):
        self.repository.create_note(note_id='note-other')
        with self.assertRaisesRegex(RepositoryError, 'restart_confirmation_expired'):
            self.queue.enqueue_generation('note-other', {**self.form, 'restart_confirmation': self.confirmation})

    def test_actual_running_job_and_save_barrier_still_refuse_restart(self):
        with self.queue._connection(write=True) as connection:
            connection.execute("UPDATE jobs SET state='running' WHERE id=?", (self.job['id'],))
        with self.assertRaisesRegex(RepositoryError, 'activity_not_settled'):
            self.submit()
        self.repository.database.sealed = True
        with self.assertRaisesRegex(RepositoryError, 'repository_closing'):
            self.submit()

    def test_failure_before_commit_rolls_back_job_run_and_confirmation_receipt(self):
        def fault(point):
            if point == 'uncertain_restart_before_commit':
                raise OSError('合成事务中断')
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.submit()
        self.assertEqual(self.queue.get_job('note-1', self.job['generation'])['state'], 'queued')
        with closing(self.repository.database.connect()) as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_runs').fetchone()[0], 2)
            self.assertIsNone(connection.execute("SELECT 1 FROM note_receipts WHERE id='restart-1'").fetchone())
        self.repository.fault = lambda point: None
        self.assertEqual(self.submit()['generation'], self.job['generation'] + 1)

    def test_legacy_queue_does_not_accept_restart_confirmation(self):
        queue = self.Queue(self.root / 'synthetic-legacy.sqlite3')
        with self.assertRaises(ValueError):
            queue.enqueue_generation('note-1', {**self.form, 'restart_confirmation': self.confirmation})

    def test_diagnostic_categories_never_capture_exception_text_or_headers(self):
        class APITimeoutError(Exception):
            pass
        class APIConnectionError(Exception):
            pass
        for error, category in [(APITimeoutError('合成机密'), 'timeout'),
                                (APIConnectionError('合成机密'), 'connection'),
                                (RuntimeError('合成机密'), 'unknown')]:
            self.assertEqual(classify(error), {'category': category})
            self.assertNotIn('合成机密', json.dumps(classify(error), ensure_ascii=False))
        error = RuntimeError('合成机密')
        error.status_code = 429
        self.assertEqual(classify(error), {'category': 'rate_limited', 'http_status': 429})
        self.assertEqual(classify(error, saving=True), {'category': 'response_save'})

    def test_sdk_failure_is_saved_with_only_fixed_category_and_no_automatic_reissue(self):
        new = self.submit()
        run = self.queue.canonical_run('note-1', new['generation'])
        invocations = []
        def create(**request):
            invocations.append(request)
            raise ConnectionError('合成密钥 sk-synthetic-secret 和响应正文不得写入诊断')
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        client.with_options = lambda **options: client
        with bind_run(self.repository, run['id']) as binding:
            calls = PaidCalls(binding)
            for _ in range(2):
                with self.assertRaisesRegex(RepositoryError, 'charge_uncertain'):
                    calls.invoke(client, 'synthetic-call', {'model': 'synthetic'})
        self.assertEqual(len(invocations), 1)
        self.assertEqual(self.repository.state('note-1')['run']['failure'], {'category': 'connection'})
        with closing(self.repository.database.connect()) as connection:
            row = connection.execute('SELECT usage FROM note_calls WHERE run_id=?', (run['id'],)).fetchone()
        self.assertEqual(json.loads(row[0]), {'failure': {'category': 'connection'}})
        self.assertNotIn('sk-synthetic-secret', row[0])

    def test_historical_unknown_failure_is_not_fabricated(self):
        self.assertIsNone(self.repository.state('note-1')['run']['failure'])

    def test_actual_generate_contract_and_route_over_memory_asgi(self):
        from enum import Enum
        from typing import Optional
        from urllib.parse import urlparse
        from fastapi import FastAPI, HTTPException
        from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, field_validator, model_validator
        import httpx
        source = Path(__file__).resolve().parents[1] / 'app/routers/note.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and
                    node.name in {'UncertainRestartRequest', 'VideoRequest', 'generate_note', 'generation_submission'}]
        self.assertEqual(len(selected), 4)
        app = FastAPI()
        class Replies:
            @staticmethod
            def success(value):
                return {'code': 0, 'data': value}
        namespace = {'__name__': 'synthetic_generate_contract', 'BaseModel': BaseModel, 'ConfigDict': ConfigDict,
                     'StrictBool': StrictBool, 'StrictStr': StrictStr, 'Optional': Optional,
                     'DownloadQuality': Enum('DownloadQuality', {'medium': 'medium'}), 'model_validator': model_validator,
                     'field_validator': field_validator, 'urlparse': urlparse, 'normalize_video_url': lambda value: value,
                     'is_supported_video_url': lambda value: True, 'router': SimpleNamespace(post=lambda path: lambda fn: fn, get=lambda path: lambda fn: fn),
                     'logger': SimpleNamespace(info=lambda *args: None), 'extract_video_id': lambda *args: 'BVsynthetic',
                     'task_queue': SimpleNamespace(submit_generation=self.queue.enqueue_generation, task_snapshot=self.queue.task_snapshot,
                                                   get_repository=lambda: self.queue),
                     'R': Replies, 'HTTPException': HTTPException}
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(source), 'exec'), namespace)
        namespace['VideoRequest'].model_rebuild(_types_namespace=namespace)
        app.post('/generate_note')(namespace['generate_note'])
        app.get('/tasks/generation_submission/{operation_id}')(namespace['generation_submission'])
        manager = types.ModuleType('app.services.transcriber_config_manager')
        manager.TranscriberConfigManager = lambda: SimpleNamespace(is_model_ready=lambda: {'ready': True})
        # 仅创建标准库事件循环的本机唤醒管道；ASGI和业务代码始终禁网。
        self.network.stop()
        loop = asyncio.new_event_loop()
        self.network.start()
        body = {**self.form, 'task_id': 'note-1', 'platform': 'bilibili', 'quality': 'medium',
                'provider_id': 'provider-synthetic', 'video_url': 'https://www.bilibili.com/video/BVsynthetic?p=9'}
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
                pending = await client.get('/tasks/generation_submission/restart-1', params={'task_id': 'note-1'})
                self.assertEqual(pending.json()['data'], {'found': False})
                missing = await client.post('/generate_note', json=body)
                self.assertEqual(missing.status_code, 500)
                bad = await client.post('/generate_note', json={**body, 'restart_confirmation': {**self.confirmation, 'confirmed': 'true'}})
                self.assertEqual(bad.status_code, 422)
                first = await client.post('/generate_note', json={**body, 'restart_confirmation': self.confirmation})
                second = await client.post('/generate_note', json={**body, 'restart_confirmation': self.confirmation})
                self.assertEqual(first.status_code, 200)
                self.assertEqual(first.json()['data']['generation'], self.job['generation'] + 1)
                self.assertTrue(first.json()['data']['run_id'])
                self.assertEqual(first.json()['data']['run_id'], second.json()['data']['run_id'])
                saved = await client.get('/tasks/generation_submission/restart-1', params={'task_id': 'note-1'})
                self.assertEqual(saved.json()['data']['run_id'], first.json()['data']['run_id'])
        try:
            with patch.dict(sys.modules, {'app.services.transcriber_config_manager': manager}):
                loop.run_until_complete(run())
        finally:
            loop.close()
