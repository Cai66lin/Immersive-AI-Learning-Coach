"""追踪只使用模拟客户端；验证动作固定、脱敏与故障降级。"""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'app' / 'services' / 'learning'
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.observation import Observer, redact


class Settings:
    enabled = True

    def status(self):
        return {'tracing_enabled': self.enabled, 'trace_project': 'synthetic-only'}

    def model_config(self):
        return {'mode': 'real'}

    def model_key(self):
        return 'synthetic-model-secret'

    def observation_key(self):
        return 'synthetic-trace-secret'


class Client:
    def __init__(self):
        self.rows = []

    def create_run(self, **kwargs):
        self.rows.append(('create', kwargs))

    def update_run(self, **kwargs):
        self.rows.append(('update', kwargs))


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_apac_sdk_allows_slow_upload_with_ten_second_wait_and_no_retry(self):
        import asyncio
        from threading import Event
        from unittest.mock import patch
        from urllib.parse import urlsplit
        import langsmith
        import requests
        started, release = Event(), Event()
        clients, requests_seen = [], []
        original = langsmith.Client

        class ApacSettings(Settings):
            def status(self):
                return {**super().status(), 'trace_endpoint': 'https://apac.api.smith.langchain.com',
                        'trace_agent_id': 'synthetic-agent', 'trace_environment': 'local'}
            def observation_key(self, endpoint):
                return 'synthetic-trace-secret'

        def client(**kwargs):
            value = original(**kwargs)
            clients.append(value)
            return value

        def transport(session, method, url, **kwargs):
            parsed = urlsplit(url)
            self.assertEqual(parsed.hostname, 'apac.api.smith.langchain.com')
            self.assertTrue(parsed.path == '/info' or parsed.path == '/runs' or parsed.path.startswith('/runs/'))
            requests_seen.append((method, parsed.path, kwargs.get('timeout')))
            if method == 'POST' and parsed.path == '/runs' and not started.is_set():
                started.set()
                self.assertTrue(release.wait(3), '合成慢上传须正常释放')
            response = requests.Response()
            response.status_code, response._content, response.url = 200, b'{}', url
            response.headers['Content-Type'] = 'application/json'
            response.request = requests.Request(method, url).prepare()
            return response

        with patch.object(langsmith, 'Client', client), patch.object(requests.Session, 'request', transport):
            observer = Observer(ApacSettings())
            try:
                action = observer.begin()
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                saved = {'saved': True}
                observer.span(action, '合成节点', {}, saved)
                observer.finish(action, saved)
                await asyncio.sleep(1.05)
                self.assertFalse(observer.failed)
                self.assertEqual(saved, {'saved': True})
            finally:
                release.set()
                await observer.close()
        self.assertFalse(observer.failed)
        self.assertEqual(len(clients), 1)
        self.assertEqual(clients[0]._timeout, (10, 10))
        self.assertEqual(clients[0].retry_config.total, 0)
        self.assertEqual([method for method, path, _ in requests_seen if path.startswith('/runs')],
                         ['POST', 'POST', 'PATCH'])
        self.assertTrue(all(timeout == (10, 10) for _, _, timeout in requests_seen))

    async def test_close_keeps_five_second_wait_when_upload_is_blocked(self):
        import asyncio
        from threading import Event
        from time import monotonic
        started, release = Event(), Event()

        class BlockedClient(Client):
            def create_run(self, **kwargs):
                started.set()
                release.wait()
                super().create_run(**kwargs)

        observer = Observer(Settings(), BlockedClient)
        try:
            action = observer.begin()
            observer.finish(action, {'saved': True})
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            start = monotonic()
            await asyncio.wait_for(observer.close(), 6)
            self.assertLess(monotonic() - start, 6)
            self.assertTrue(observer.failed)
            self.assertFalse(observer.sessions)
        finally:
            release.set()
            if observer.worker:
                await asyncio.to_thread(observer.worker.join, 2)
        self.assertFalse(observer.worker.is_alive())

    def test_trace_failure_uses_only_types_and_http_status(self):
        from types import SimpleNamespace
        from queue import Full
        import requests
        from langsmith.utils import LangSmithAuthError, LangSmithConnectionError, LangSmithRequestTimeout
        from agent import observation
        class SensitiveError(Exception):
            def __str__(self):
                raise AssertionError('不能读取合成敏感异常原文')
        cases = [(SensitiveError(), 'sdk_failure', None),
                 (TimeoutError('synthetic-key'), 'timeout', None),
                 (requests.exceptions.ReadTimeout('synthetic-key'), 'timeout', None),
                 (LangSmithRequestTimeout('synthetic-key'), 'timeout', None),
                 (LangSmithAuthError('synthetic-key'), 'authentication', None),
                 (ConnectionError('synthetic-key'), 'connection', None),
                 (Full('synthetic-private'), 'queue_full', None)]
        chained = LangSmithConnectionError('synthetic-key')
        chained.__cause__ = requests.exceptions.ConnectTimeout('synthetic-key')
        cases.append((chained, 'timeout', None))
        for code, category in ((401, 'authentication'), (403, 'permission'), (429, 'rate_limit'),
                               (400, 'request_rejected'), (500, 'request_rejected')):
            error = requests.exceptions.HTTPError('synthetic-private-response')
            error.response = SimpleNamespace(status_code=code)
            cases.append((error, category, code))
        for error, category, code in cases:
            with self.subTest(category=category, code=code):
                self.assertEqual(observation.trace_failure(error, 'create_run'),
                                 {'category': category, 'stage': 'create', 'http_status': code})
        chained.__cause__ = chained
        self.assertEqual(observation.trace_failure(chained, 'update_run')['stage'], 'update')
        class PrivateResponse:
            status_code = 403
            @property
            def text(self): raise AssertionError('不能读取合成响应正文')
            @property
            def headers(self): raise AssertionError('不能读取合成响应头')
        private = requests.exceptions.HTTPError('synthetic-secret')
        private.response = PrivateResponse()
        self.assertEqual(observation.trace_failure(private, 'create_run')['category'], 'permission')

    async def test_failed_upload_records_safe_detail_once_and_keeps_local_result(self):
        class FailedClient(Client):
            def create_run(self, **kwargs):
                self.rows.append(('create', None))
                raise TimeoutError('synthetic-private-body Bearer synthetic-secret')
        client = FailedClient()
        observer = Observer(Settings(), lambda: client)
        action = observer.begin()
        saved = {'saved': True, 'result': 'synthetic-local-result'}
        observer.span(action, '模型', {'body': 'synthetic-private'}, saved)
        observer.finish(action, saved)
        await observer.close()
        self.assertEqual(observer.last_failure, {'category': 'timeout', 'stage': 'create', 'http_status': None})
        self.assertEqual(client.rows, [('create', None)])
        self.assertEqual(saved, {'saved': True, 'result': 'synthetic-local-result'})
        self.assertNotIn('synthetic', str(observer.last_failure))
        self.assertFalse(observer.sessions)

    async def test_update_failure_is_distinguished_from_create(self):
        class FailedUpdate(Client):
            def update_run(self, **kwargs):
                raise ConnectionError('synthetic-sensitive')
        observer = Observer(Settings(), FailedUpdate)
        action = observer.begin()
        observer.finish(action, {'saved': True})
        await observer.close()
        self.assertEqual(observer.last_failure, {'category': 'connection', 'stage': 'update', 'http_status': None})

    async def test_managed_course_filters_all_actual_role_keys_not_only_current_default(self):
        class ManagedSettings(Settings):
            registry = object()
            def model_keys(self, course):
                self.course = course
                return ('synthetic-guide-secret', 'synthetic-teach-secret')
        settings, client = ManagedSettings(), Client()
        observer = Observer(settings, lambda: client)
        course = {'model_revision': 'synthetic-bound-plan'}
        action = observer.begin(course)
        observer.span(action, '不同职责模型', {'text': 'synthetic-guide-secret'},
                      {'text': 'synthetic-teach-secret', 'operation': 'teach', 'model_binding': {'revision': 'synthetic'}})
        observer.finish(action, {'saved': True})
        await observer.close()
        self.assertEqual(settings.course, course)
        self.assertEqual(len(client.rows), 3)
        for secret in ('synthetic-guide-secret', 'synthetic-teach-secret', 'synthetic-trace-secret'):
            self.assertNotIn(secret, str(client.rows))
        self.assertIn('teach', str(client.rows))

    async def test_action_snapshot_and_secret_filtering(self):
        client, settings = Client(), Settings()
        observer = Observer(settings, lambda: client)
        action = observer.begin()
        settings.enabled = False
        observer.span(action, '模型', {'api_key': 'synthetic-only', 'text': 'synthetic-model-secret'},
                      {'reasoning_content': '教学推理', 'authorization': 'Bearer synthetic-only',
                       'usage': {'prompt_tokens': 100, 'prompt_cache_hit_tokens': 80}}, run_type='llm')
        observer.finish(action, {'saved': True})
        observer.span(action, '等待恢复重复执行', {}, {})
        await observer.close()
        self.assertFalse(observer.failed)
        self.assertEqual(len(client.rows), 3)
        self.assertEqual(client.rows[1][1]['parent_run_id'], client.rows[0][1]['id'])
        self.assertIn('教学推理', str(client.rows))
        self.assertNotIn('synthetic-model-secret', str(client.rows))
        self.assertNotIn('Bearer synthetic-only', str(client.rows))
        self.assertEqual(client.rows[1][1]['outputs']['usage_metadata']['input_token_details']['cache_read'], 80)
        self.assertFalse(observer.begin()['enabled'])

    async def test_cloud_failure_never_escapes_or_repeats_business(self):
        def unavailable():
            raise RuntimeError('synthetic-only')
        observer = Observer(Settings(), unavailable)
        action = observer.begin()
        observer.span(action, '节点', {}, {'saved': True})
        observer.finish(action, {'saved': True})
        await observer.close()
        self.assertTrue(observer.failed)
        self.assertFalse(observer.sessions)

    def test_redact_does_not_modify_local_record(self):
        original = {'messages': [{'reasoning_content': '教学推理', 'text': 'Bearer synthetic'}]}
        result = redact(original)
        self.assertIn('Bearer synthetic', str(original))
        self.assertNotIn('Bearer synthetic', str(result))
        self.assertIn('教学推理', str(result))


class TraceFailurePersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_failure_keeps_real_graph_course_and_completed_call(self):
        import test_learning_agent_graph as fixtures
        from agent.archive import Archive
        await fixtures.GraphTests.asyncSetUp(self)
        try:
            def unavailable(): raise TimeoutError('synthetic-sensitive-response')
            self.services.observer = Observer(Settings(), unavailable)
            view = await fixtures.GraphTests.create(self)
            await self.services.observer.close()
            archive = Archive(self.store, view['id'])
            saved = await archive.course()
            self.assertEqual(saved['revision'], view['revision'])
            self.assertEqual(saved['activity_ref'], view['activity']['id'])
            self.assertTrue(saved['usage'])
            call = await archive.get('calls', saved['usage'][-1]['receipt'])
            self.assertEqual(call['status'], 'complete')
            self.assertEqual(self.services.observer.last_failure['category'], 'timeout')
        finally:
            await fixtures.GraphTests.asyncTearDown(self)
