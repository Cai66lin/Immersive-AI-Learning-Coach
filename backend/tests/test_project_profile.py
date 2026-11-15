"""仅临时仓库和合成环境；不读取生产配置或启动服务。"""

import ast
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
from bilinote_runtime.profile import ProfileError, bootstrap, checked_path, is_project, load_environment


class ProjectProfileTests(unittest.TestCase):
    def test_default_is_production_and_unknown_never_falls_back(self):
        self.assertFalse(is_project({}))
        with self.assertRaises(ProfileError):
            is_project({'BILINOTE_PROFILE': 'unknown'})
        environment = {'DATABASE_URL': 'synthetic-original'}
        self.assertIsNone(bootstrap(environ=environment))
        self.assertEqual(environment, {'DATABASE_URL': 'synthetic-original'})

    def test_all_write_paths_override_inherited_production(self):
        with tempfile.TemporaryDirectory() as temporary:
            environment = dict(BILINOTE_PROFILE='development', DATABASE_URL='synthetic-production',
                               NOTE_OUTPUT_DIR='outside', VECTOR_DB_DIR='outside', OUT_DIR='outside',
                               OPENAI_API_KEY='synthetic-not-real', LANGSMITH_API_KEY='synthetic-not-real')
            paths = bootstrap(project_root=temporary, environ=environment, change_cwd=False)
            self.assertEqual(paths.root, Path(temporary) / '.local-data' / 'development')
            self.assertEqual(environment['BACKEND_PORT'], '8484')
            self.assertEqual(environment['BACKEND_HOST'], '127.0.0.1')
            self.assertNotIn('OPENAI_API_KEY', environment)
            self.assertNotIn('LANGSMITH_API_KEY', environment)
            for key in ('NOTE_OUTPUT_DIR', 'VECTOR_DB_DIR', 'OUT_DIR', 'HF_HOME', 'HF_HUB_CACHE',
                        'HUGGINGFACE_HUB_CACHE', 'TRANSFORMERS_CACHE', 'TORCH_HOME',
                        'XDG_CACHE_HOME', 'NUMBA_CACHE_DIR', 'TEMP', 'TMP'):
                self.assertTrue(Path(environment[key]).is_relative_to(paths.root))
            self.assertIn(paths.root.as_posix(), environment['DATABASE_URL'])

    def test_no_dotenv_read_in_project(self):
        with patch.dict(os.environ, {'BILINOTE_PROFILE': 'development'}):
            with patch('dotenv.load_dotenv', side_effect=AssertionError('不得读生产配置')):
                self.assertFalse(load_environment())

    def test_production_dotenv_arguments_are_preserved(self):
        with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production'}):
            with patch('dotenv.load_dotenv', return_value=True) as loader:
                self.assertTrue(load_environment('synthetic.env', override=False))
                loader.assert_called_once_with('synthetic.env', override=False)

    def test_traversal_and_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ProfileError):
                checked_path(temporary, '..', 'outside')
            destination = Path(temporary) / 'target'
            destination.mkdir()
            link = Path(temporary) / 'link'
            try:
                link.symlink_to(destination, target_is_directory=True)
            except OSError:
                return
            with self.assertRaises(ProfileError):
                checked_path(temporary, 'link', 'new')

    def test_bootstrap_precedes_any_third_party_business_import(self):
        tree = ast.parse((BACKEND / 'main.py').read_text(encoding='utf-8'))
        calls = [index for index, node in enumerate(tree.body) if isinstance(node, ast.Expr)
                 and isinstance(node.value, ast.Call) and getattr(node.value.func, 'id', '') == 'bootstrap']
        imports = [index for index, node in enumerate(tree.body) if isinstance(node, ast.ImportFrom)
                   and (node.module or '').startswith('app')]
        self.assertTrue(calls and min(calls) < min(imports))


if __name__ == '__main__':
    unittest.main()
