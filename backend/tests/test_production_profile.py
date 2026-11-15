"""安装根、可写数据与普通Web分流；全部使用受控临时目录。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bilinote_runtime import profile


class ProductionProfileTests(unittest.TestCase):
    def test_production_paths_override_inherited_caches_before_use(self):
        with tempfile.TemporaryDirectory() as temporary:
            install = Path(temporary) / '安装 目录'
            install.mkdir()
            environment = dict(BILINOTE_PROFILE='production', BILINOTE_INSTALL_ROOT=str(install),
                               DATABASE_URL='outside', BACKEND_PORT='9999', TEMP='outside',
                               HF_HOME='outside', OPENAI_API_KEY='synthetic-only')
            paths = profile.bootstrap(environ=environment, change_cwd=False)
            self.assertEqual(paths.root, install / 'data')
            self.assertTrue(profile.is_desktop(environment))
            self.assertFalse(profile.is_project(environment))
            self.assertEqual(environment['BACKEND_HOST'], '127.0.0.1')
            self.assertEqual(environment['BACKEND_PORT'], '8483')
            self.assertEqual(environment['BILINOTE_AGENT_URL'], 'http://127.0.0.1:2025')
            self.assertEqual(environment['BILINOTE_NOTE_STORAGE'], 'repository-v1')
            self.assertNotIn('OPENAI_API_KEY', environment)
            for name in ('NOTE_OUTPUT_DIR', 'VECTOR_DB_DIR', 'OUT_DIR', 'HF_HOME', 'HF_HUB_CACHE',
                         'HUGGINGFACE_HUB_CACHE', 'TRANSFORMERS_CACHE', 'TORCH_HOME',
                         'XDG_CACHE_HOME', 'NUMBA_CACHE_DIR', 'TEMP', 'TMP'):
                self.assertTrue(Path(environment[name]).is_relative_to(paths.root), name)
            self.assertIn(paths.root.as_posix(), environment['DATABASE_URL'])
            self.assertEqual(profile.runtime_paths(environ=environment), paths)

    def test_ordinary_web_keeps_existing_defaults_without_install_identity(self):
        environment = {'BILINOTE_PROFILE': 'production', 'DATABASE_URL': 'synthetic-web'}
        self.assertFalse(profile.is_desktop(environment))
        self.assertIsNone(profile.bootstrap(environ=environment))
        self.assertEqual(environment, {'BILINOTE_PROFILE': 'production', 'DATABASE_URL': 'synthetic-web'})

    def test_project_keeps_its_data_and_ports(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {'BILINOTE_PROFILE': 'development'}
            paths = profile.bootstrap(project_root=temporary, environ=environment, change_cwd=False)
            self.assertTrue(profile.is_desktop(environment))
            self.assertEqual(paths.root, Path(temporary) / '.local-data/development')
            self.assertEqual(environment['BACKEND_PORT'], '8484')
            self.assertEqual(environment['BILINOTE_AGENT_URL'], 'http://127.0.0.1:2024')

    def test_managed_production_never_reads_dotenv(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}):
                with patch('dotenv.load_dotenv', side_effect=AssertionError('不得读取用户.env')):
                    self.assertFalse(profile.load_environment())

    def test_invalid_install_identity_stops_without_fallback(self):
        for value in ('', 'relative-install'):
            with self.subTest(value=value), self.assertRaises(profile.ProfileError):
                profile.bootstrap(environ={'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': value},
                                  change_cwd=False)
        with self.assertRaises(profile.ProfileError):
            profile.bootstrap(environ={'BILINOTE_PROFILE': 'unknown', 'BILINOTE_INSTALL_ROOT': 'relative'},
                              change_cwd=False)

    def test_project_and_install_identity_cannot_be_combined(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(profile.ProfileError):
                profile.bootstrap(project_root=temporary,
                    environ={'BILINOTE_PROFILE': 'development', 'BILINOTE_INSTALL_ROOT': temporary},
                    change_cwd=False)

    def test_unwritable_data_stops_before_database_or_model_use(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(Path, 'mkdir', side_effect=PermissionError('合成不可写')):
                with self.assertRaises(profile.ProfileError):
                    profile.bootstrap(environ={'BILINOTE_PROFILE': 'production',
                                      'BILINOTE_INSTALL_ROOT': temporary}, change_cwd=False)

    def test_writable_helpers_use_managed_data_without_appdata(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}
            with patch.dict(os.environ, environment):
                from app.utils.path_helper import get_app_dir, get_data_dir, get_model_dir
                for value in (get_app_dir(), get_data_dir(), get_model_dir()):
                    self.assertTrue(Path(value).is_relative_to(Path(temporary) / 'data'))


if __name__ == '__main__':
    unittest.main()
