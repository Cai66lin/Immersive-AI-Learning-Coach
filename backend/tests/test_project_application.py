"""真实主应用在临时项目中启动；禁止所有网络连接，不读取安装版。"""

import asyncio
from contextlib import redirect_stdout, redirect_stderr
import importlib.util
import io
import logging
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace

import httpx
from test_project_snapshots import sample

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from bilinote_runtime import profile


class ApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_main_application_is_local_paused_and_does_not_load_old_graph(self):
        old_directory = Path.cwd()
        attempts = []
        def forbidden(*args, **kwargs):
            attempts.append(True)
            raise AssertionError('合成主应用不允许真实网络连接')
        with tempfile.TemporaryDirectory() as temporary:
            output = io.StringIO()
            try:
                with patch.object(profile, 'PROJECT_ROOT', Path(temporary)), \
                     patch.dict(os.environ, {'BILINOTE_PROFILE': 'development', 'BILINOTE_DESKTOP_SESSION': 'synthetic-session'}), \
                     patch.object(socket.socket, 'connect', forbidden), \
                     patch('faulthandler.enable'), \
                     redirect_stdout(output), redirect_stderr(output):
                    spec = importlib.util.spec_from_file_location('project_test_main', BACKEND / 'main.py')
                    main = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(main)
                    self.assertNotIn('app.routers.learning', sys.modules)
                    health = main.get_media_health()
                    with patch.object(health, 'start_verification'):
                        async with main.app.router.lifespan_context(main.app):
                            client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://testserver')
                            try:
                                result = await client.get('/api/model-settings')
                                self.assertEqual(result.status_code, 200)
                                templates = result.json()['data']['providers']
                                self.assertEqual(len(templates), 7)
                                self.assertFalse(any(row['key_configured'] for row in templates))
                                self.assertFalse(profile.project_paths().registry.joinpath('registry.dpapi').exists())
                                queue = await client.get('/api/queue_status')
                                self.assertEqual(queue.status_code, 200)
                                self.assertTrue(queue.json()['data']['manual_paused'])
                                added = await client.post('/api/add_provider', json={
                                    'name': '合成统一来源', 'api_key': 'synthetic-not-real',
                                    'base_url': 'https://api.deepseek.com', 'type': 'custom'})
                                self.assertEqual(added.json()['code'], 0)
                                provider_id = added.json()['data']
                                model = await client.post('/api/models', json={
                                    'provider_id': provider_id, 'model_name': 'deepseek-flash'})
                                self.assertEqual(model.json()['code'], 0)
                                settings = (await client.get('/api/model-settings')).json()['data']
                                model_id = settings['models'][0]['id']
                                selected = await client.post('/api/model-settings/selection', json={
                                    'business': 'learning', 'model_id': model_id})
                                self.assertEqual(selected.json()['data']['defaults']['learning'], model_id)
                                routed = await client.put('/api/model-settings/learning-routes', json={
                                    'routes': {'guide': model_id, 'analyse': None}})
                                self.assertEqual(routed.json()['data']['learning_routes'], {'guide': model_id})
                                before_probe = (await client.get('/api/model-settings')).json()['data']
                                probe_calls = []
                                class SyntheticSDK:
                                    def __init__(self, **options):
                                        probe_calls.append(options)
                                        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
                                    def __enter__(self):
                                        return self
                                    def __exit__(self, *args):
                                        pass
                                    def create(self, **options):
                                        probe_calls.append(options)
                                        message = SimpleNamespace(role='assistant', tool_calls=[], content='合成响应')
                                        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason='stop')])
                                with patch('openai.OpenAI', SyntheticSDK):
                                    tested = await client.post('/api/connect_test', json={
                                        'id': provider_id, 'model': 'explicit-form-model',
                                        'api_key': 'synthetic-unsaved', 'base_url': 'https://api.deepseek.com',
                                        'acknowledged': True})
                                    invalid = await client.post('/api/connect_test', json=[{'api_key': 'synthetic-invalid-secret'}])
                                    self.assertNotIn('synthetic-invalid-secret', invalid.text)
                                    unconfirmed = await client.post('/api/connect_test', json={
                                        'id': provider_id, 'model': 'explicit-form-model'})
                                    self.assertNotEqual(unconfirmed.json()['code'], 0)
                                self.assertEqual(tested.json()['code'], 0)
                                self.assertEqual(tested.json()['data']['response'], 'passed')
                                self.assertEqual(tested.json()['data']['tools'], 'failed')
                                self.assertEqual(probe_calls[0]['api_key'], 'synthetic-unsaved')
                                self.assertEqual(probe_calls[1]['model'], 'explicit-form-model')
                                self.assertEqual(len(probe_calls), 2)
                                self.assertEqual(before_probe, (await client.get('/api/model-settings')).json()['data'])
                                providers = await client.get('/api/get_all_providers')
                                self.assertNotIn('synthetic-not-real', providers.text)
                                public = await client.get('/api/model-settings')
                                self.assertNotIn('synthetic-not-real', public.text)
                                staged = await client.post('/api/project-data/stage', json={
                                    'snapshot': sample(), 'confirm_import': True})
                                import_id = staged.json()['data']['id']
                                imported = await client.post('/api/project-data/imports/' + import_id + '/activate')
                                self.assertTrue(imported.json()['data']['state']['tasks'][0]['projectImported'])
                                source = await client.post('/api/project-data/sources', json={
                                    'notes': [{'task_id': 'synthetic-note', 'title': '合成源',
                                               'content': '合成完整正文', 'version': 'version-b'}],
                                    'confirm_scope': True})
                                self.assertEqual(len(source.json()['data']['items']), 1)
                                trash = await client.get('/api/task-trash')
                                self.assertEqual(trash.status_code, 200)
                                self.assertEqual(trash.json()['data']['items'], [])
                                self.assertTrue(profile.project_paths().path('task-trash', 'manifest.sqlite3').is_file())
                                # 真实主应用路由也走同一项目回收链，只使用本测试导入的合成笔记。
                                task = imported.json()['data']['state']['tasks'][0]
                                refs = {'complete': True, 'revision': 'synthetic-app', 'tasks': [
                                    {'id': task['id'], 'images': [], 'video_ids': []}]}
                                recycled = await client.post('/api/task-trash/archive', json={
                                    'operation_id': 'synthetic-main-recycle', 'task': task,
                                    'context': {'group_id': '__ungrouped__', 'order': [task['id']]},
                                    'reading': [], 'chat': {'messages': [], 'draft': ''}, 'references': refs})
                                self.assertEqual(recycled.json()['data']['state'], 'archive_ready')
                                empty_refs = {'complete': True, 'revision': 'synthetic-empty', 'tasks': []}
                                removed = await client.post('/api/task-trash/synthetic-main-recycle/removed', json={'references': empty_refs})
                                self.assertEqual(removed.json()['data']['state'], 'archived')
                                restored = await client.post('/api/task-trash/synthetic-main-recycle/restore')
                                self.assertEqual(restored.json()['data']['snapshot']['task'], task)
                                self.assertEqual((await client.post('/api/task-trash/synthetic-main-recycle/restored')).status_code, 200)
                                # 只模拟跨进程身份与空闲，不连接实际Agent或模型。
                                with patch.object(main.app.state.bridge, 'identity', new=AsyncMock()), \
                                     patch.object(main.app.state.bridge, 'pause_busy', new=AsyncMock()), \
                                     patch.object(main.app.state.bridge, 'idle', new=AsyncMock(return_value=True)):
                                    gate = await client.post('/api/desktop/exit_gate', json={'action': 'prepare', 'attempt': 1},
                                        headers={'X-BiliNote-Desktop-Session': 'synthetic-session'})
                                    self.assertEqual(gate.status_code, 200)
                                    ready = await client.post('/api/project-data/close-ready', json={'attempt': 1},
                                        headers={'X-BiliNote-Desktop-Session': 'synthetic-session'})
                                    self.assertTrue(ready.json()['data']['ready'])
                                    wrong = await client.post('/api/project-data/close-ready', json={'attempt': 1},
                                        headers={'X-BiliNote-Desktop-Session': 'wrong-session'})
                                    self.assertEqual(wrong.status_code, 403)
                                    cancelled = await client.post('/api/desktop/exit_gate', json={'action': 'cancel', 'attempt': 1},
                                        headers={'X-BiliNote-Desktop-Session': 'synthetic-session'})
                                    self.assertEqual(cancelled.status_code, 200)
                                    self.assertFalse(main.app.state.bridge.closing)
                            finally:
                                await client.aclose()
                    from app.db.engine import engine
                    engine.dispose()
                    self.assertTrue(profile.project_paths().root.is_relative_to(Path(temporary)))
                    self.assertFalse(attempts)
            finally:
                if 'app.db.engine' in sys.modules:
                    sys.modules['app.db.engine'].engine.dispose()
                logging.shutdown()
                os.chdir(old_directory)


if __name__ == '__main__':
    unittest.main()
