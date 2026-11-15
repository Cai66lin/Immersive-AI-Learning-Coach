"""生产配置、仓库与薄网关使用同一安装身份；不启动真实服务。"""
import os
from importlib.util import find_spec
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import httpx


class ProductionApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_installed_media_bootstrap_never_searches_environment_files(self):
        import importlib.util
        from unittest.mock import Mock
        path = Path(__file__).resolve().parents[1] / 'ffmpeg_helper.py'
        loader = importlib.util.spec_from_file_location('synthetic_ffmpeg_bootstrap', path)
        module = importlib.util.module_from_spec(loader)
        with tempfile.TemporaryDirectory() as temporary, \
                patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}), \
                patch('os.path.isfile', return_value=False), \
                patch.dict('sys.modules', {'app.utils.logger': Mock(get_logger=Mock(return_value=Mock()))}), \
                patch('dotenv.load_dotenv', Mock(side_effect=AssertionError('桌面启动不得搜索环境文件'))):
            loader.loader.exec_module(module)

    async def test_installed_services_use_registry_and_repository(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary,
                           'BILINOTE_NOTE_STORAGE': 'repository-v1'}
            with patch.dict(os.environ, environment):
                from app.services import model_settings, note_repository
                marker = object()
                with patch.object(model_settings, 'ModelRegistry', return_value=marker) as factory:
                    self.assertIs(model_settings.registry(), marker)
                    factory.assert_called_once_with()
                with patch.object(note_repository, 'NoteRuntime', return_value=marker) as factory:
                    self.assertIs(note_repository.create_runtime(), marker)
                    self.assertEqual(factory.call_args.args[0], Path(temporary) / 'data/note-repository')
    @unittest.skipUnless(find_spec('fastapi'), '薄网关仅属于主后端环境')
    async def test_installed_bridge_uses_own_agent_identity(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}):
                from app.routers.learning_agent import Bridge
                bridge = Bridge('production', transport=httpx.MockTransport(
                    lambda request: httpx.Response(200, json={'service': 'bilinote-learning-agent',
                                                             'protocol': 4, 'instance': 'production'})))
                try:
                    self.assertEqual(str(bridge.http.base_url).rstrip('/'), 'http://127.0.0.1:2025')
                    self.assertEqual((await bridge.identity())['instance'], 'production')
                finally:
                    await bridge.http.aclose()

    async def test_ordinary_web_does_not_enable_desktop_registry(self):
        with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production'}):
            with patch.dict(os.environ) as environment:
                environment.pop('BILINOTE_INSTALL_ROOT', None)
                from app.services import model_settings
                from bilinote_runtime.model_registry import RegistryError
                with self.assertRaises(RegistryError):
                    model_settings.registry()


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(find_spec('fastapi'), '完整主应用属于主后端环境')
class ProductionFullApplicationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_installed_main_uses_local_registry_repository_and_agent_bridge(self):
        import importlib.util
        import io
        import logging
        import sys
        from contextlib import redirect_stdout, redirect_stderr
        from test_release_runtime_contract import ReleaseRuntimeTests
        from bilinote_runtime import profile
        backend = Path(__file__).resolve().parents[1]
        old_directory = Path.cwd()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            ReleaseRuntimeTests().fixture(root)
            try:
                with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary,
                                             'BILINOTE_DESKTOP_SESSION': 'synthetic-only'}), \
                        patch('faulthandler.enable'), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    loader = importlib.util.spec_from_file_location('synthetic_production_main', backend / 'main.py')
                    main = importlib.util.module_from_spec(loader)
                    loader.loader.exec_module(main)
                    with patch.object(main.get_media_health(), 'start_verification'):
                        async with main.app.router.lifespan_context(main.app):
                            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url='http://synthetic') as client:
                                settings = await client.get('/api/model-settings')
                                self.assertEqual(settings.json()['code'], 0)
                                self.assertEqual(main.app.state.bridge.instance, 'production')
                                self.assertEqual(str(main.app.state.bridge.http.base_url).rstrip('/'), 'http://127.0.0.1:2025')
                                self.assertIsNotNone(main.app.state.note_repository_runtime)
                                self.assertEqual(profile.runtime_paths().root, root / 'data')
                                self.assertTrue((root / 'data/note-repository/catalog.sqlite3').is_file())
                                self.assertTrue((root / 'data/backend/logs/app.log').is_file())
                                from unittest.mock import AsyncMock
                                with patch.object(main.app.state.bridge, 'identity', new=AsyncMock()), \
                                        patch.object(main.app.state.bridge, 'pause_busy', new=AsyncMock()), \
                                        patch.object(main.app.state.bridge, 'idle', new=AsyncMock(return_value=False)) as idle:
                                    headers = {'X-BiliNote-Desktop-Session': 'synthetic-only'}
                                    gate = await client.post('/api/desktop/exit_gate', json={'action': 'prepare', 'attempt': 1}, headers=headers)
                                    self.assertEqual(gate.status_code, 200)
                                    ready = await client.post('/api/project-data/close-ready', json={'attempt': 1}, headers=headers)
                                    self.assertEqual(ready.status_code, 409)
                                    idle.return_value = True
                                    ready = await client.post('/api/project-data/close-ready', json={'attempt': 1}, headers=headers)
                                    self.assertTrue(ready.json()['data']['ready'])
                                    wrong = await client.post('/api/project-data/close-ready', json={'attempt': 2}, headers=headers)
                                    self.assertEqual(wrong.status_code, 409)
            finally:
                if 'app.db.engine' in sys.modules:
                    sys.modules['app.db.engine'].engine.dispose()
                logging.shutdown()
                os.chdir(old_directory)
