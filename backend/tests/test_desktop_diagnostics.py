"""合成认证与正文只能留在测试内存，不成为桌面诊断。"""
import io
import json
import threading
import unittest
from unittest.mock import patch
from bilinote_runtime.desktop_diagnostics import emit, failure, PREFIX


class DiagnosticTests(unittest.TestCase):
    environment = {'BILINOTE_PROFILE': 'development', 'BILINOTE_DESKTOP_DIAGNOSTICS': '1'}

    def test_production_and_missing_flag_are_silent(self):
        for env in ({}, {'BILINOTE_PROFILE': 'development'}, {'BILINOTE_PROFILE': 'production', 'BILINOTE_DESKTOP_DIAGNOSTICS': '1'}):
            output = io.StringIO()
            self.assertFalse(emit('ready', stream=output, environ=env))
            self.assertEqual(output.getvalue(), '')

    def test_only_closed_schema_and_fixed_values_are_emitted(self):
        output = io.StringIO()
        self.assertTrue(emit('ready', stream=output, environ=self.environment))
        self.assertFalse(emit('synthetic-private-body', stream=output, environ=self.environment))
        self.assertFalse(emit('request_failed', 'synthetic-key', stream=output, environ=self.environment))
        self.assertEqual(json.loads(output.getvalue()[len(PREFIX):]), {'event': 'ready', 'category': 'none'})

    def test_exception_text_is_never_read(self):
        class SensitiveError(Exception):
            def __str__(self):
                raise AssertionError('不能读取合成错误正文')
        self.assertEqual(failure(SensitiveError()), 'operation_failed')
        self.assertEqual(failure(TimeoutError('synthetic-private')), 'timeout')

    def test_parallel_events_remain_separate_valid_records(self):
        output = io.StringIO()
        threads = [threading.Thread(target=emit, args=('ready',), kwargs={'stream': output, 'environ': self.environment}) for _ in range(20)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        rows = output.getvalue().splitlines()
        self.assertEqual(len(rows), 20)
        for row in rows:
            self.assertEqual(json.loads(row[len(PREFIX):]), {'event': 'ready', 'category': 'none'})

    def test_diagnostic_output_failure_does_not_replace_business_error(self):
        class Closed:
            def write(self, value): raise OSError('synthetic-private')
        self.assertFalse(emit('ready', stream=Closed(), environ=self.environment))

    def test_agent_actual_starlette_preserves_health_and_exception_propagation(self):
        """在两套实际Starlette运行，不能用主后端版本代替Agent装配验收。"""
        import asyncio
        import importlib.util
        import sys
        import types
        from pathlib import Path
        import httpx

        package = types.ModuleType('synthetic_desktop_agent_compatibility')
        package.__path__ = [str(Path(__file__).resolve().parents[1] / 'app/services/learning/agent')]
        class PrivateFailure(RuntimeError):
            def __str__(self):
                raise AssertionError('诊断不得读取合成业务异常原文')
        class Services:
            busy_courses = set()
            observer = types.SimpleNamespace(failed=False)
            settings = types.SimpleNamespace(status=lambda: {'mode': 'mock'})
            async def close(self): self.closed = True
        services = Services()
        events = []
        loop = asyncio.new_event_loop()
        try:
            with patch.dict(sys.modules, {'synthetic_desktop_agent_compatibility': package}), \
                 patch('socket.socket.connect', side_effect=AssertionError('禁止联网')):
                spec = importlib.util.spec_from_file_location('synthetic_desktop_agent_compatibility.server', Path(package.__path__[0]) / 'server.py')
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                app = module.create_app(services, 'synthetic')
                async def run():
                    async with app.router.lifespan_context(app):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://synthetic') as client:
                            response = await client.get('/learning/health')
                            self.assertEqual(response.status_code, 200)
                            self.assertEqual(response.json(), {'service': 'bilinote-learning-agent', 'protocol': 4,
                                'instance': 'synthetic', 'active_courses': 0, 'pending_saves': 0, 'mode': 'mock', 'observability_missing': False,
                                'trace_failure': None})
                            services.observer.failed = True
                            services.observer.last_failure = {'category': 'authentication', 'stage': 'create', 'http_status': 401}
                            response = await client.get('/learning/health')
                            self.assertEqual(response.json()['trace_failure'], services.observer.last_failure)
                            self.assertEqual(response.status_code, 200)
                            self.assertNotIn('synthetic-private', response.text)
                            def fail(): raise PrivateFailure()
                            services.settings.status = fail
                            with self.assertRaises(PrivateFailure):
                                await client.get('/learning/settings')
                with patch.object(module, 'emit', side_effect=lambda event, category='none': events.append((event, category))):
                    loop.run_until_complete(run())
        finally:
            loop.close()
        self.assertEqual(events, [('starting', 'none'), ('ready', 'none'),
                                  ('request_failed', 'operation_failed'), ('stopping', 'none')])
        self.assertTrue(services.closed)

    def test_agent_asgi_lifecycle_and_failure_emit_only_fixed_categories(self):
        import asyncio
        import importlib.util
        import socket
        import sys
        import types
        from pathlib import Path
        import httpx
        package = types.ModuleType('synthetic_desktop_agent')
        package.__path__ = [str(Path(__file__).resolve().parents[1] / 'app/services/learning/agent')]
        class Services:
            busy_courses = set()
            observer = types.SimpleNamespace(failed=False)
            settings = types.SimpleNamespace(status=lambda: (_ for _ in ()).throw(RuntimeError('synthetic-private-only')))
            async def close(self): self.closed = True
        services = Services()
        output = io.StringIO()
        loop = asyncio.new_event_loop()
        try:
            with patch.dict(sys.modules, {'synthetic_desktop_agent': package}), patch.dict('os.environ', self.environment), \
                 patch('socket.socket.connect', side_effect=AssertionError('禁止联网')):
                spec = importlib.util.spec_from_file_location('synthetic_desktop_agent.server', Path(package.__path__[0]) / 'server.py')
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                app = module.create_app(services, 'synthetic')
                async def run():
                    async with app.router.lifespan_context(app):
                        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url='http://synthetic') as client:
                            self.assertEqual((await client.get('/learning/health')).status_code, 200)
                            self.assertEqual((await client.get('/learning/settings')).status_code, 500)
                            self.assertEqual((await client.get('/missing')).status_code, 404)
                # 捕获固定事件通道；第三方标准流由原生过滤测试独立验收。
                with patch.object(module, 'emit', side_effect=lambda event, category='none': emit(event, category, stream=output, environ=self.environment)):
                    loop.run_until_complete(run())
        finally:
            loop.close()
        entries = [json.loads(row[len(PREFIX):]) for row in output.getvalue().splitlines()]
        self.assertEqual([row['event'] for row in entries], ['starting', 'ready', 'request_failed', 'request_failed', 'stopping'])
        self.assertEqual(entries[2]['category'], 'operation_failed')
        self.assertEqual(entries[3]['category'], 'request_rejected')
        self.assertTrue(services.closed)
        self.assertNotIn('synthetic-private-only', output.getvalue())
