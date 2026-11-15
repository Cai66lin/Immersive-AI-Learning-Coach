"""统一模型绑定及项目来源适配；模拟工具，不联网、不读取真实配置。"""

from pathlib import Path
import importlib.util
import os
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import patch

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / 'app/services/learning'))
from bilinote_runtime.model_registry import ModelRegistry
from bilinote_runtime.snapshots import publish_sources
from agent.settings import Settings
from agent.contracts import AgentError, identity
from agent.project_sources import ProjectCatalogue
from test_model_registry import SyntheticProtector


class ProjectAgentTests(unittest.TestCase):
    def test_project_cli_resolves_graph_and_http_without_changing_data_directory(self):
        """执行既有CLI的清单处理，但不导入真实入口或启动服务。"""
        from click.testing import CliRunner
        from langgraph_cli.cli import cli

        previous = Path.cwd()
        checked = []
        server = ModuleType('langgraph_api.cli')

        def check_start(host, port, reload, graphs, **options):
            for reference in (graphs['learning'], options['http']['app']):
                module, attribute = reference.rsplit(':', 1)
                if module.endswith('.py'):
                    resolved = Path(module).resolve()
                else:
                    spec = importlib.util.find_spec(module)
                    resolved = Path(spec.origin).resolve() if spec else None
                self.assertEqual(resolved, BACKEND / 'learning_agent_entry.py')
                self.assertTrue(resolved.is_file(), '入口必须从源码目录加载，不能在数据目录查找')
                checked.append(attribute)
            self.assertEqual(Path.cwd(), data)
            self.assertEqual(options['env'], {})
            self.assertFalse(options['open_browser'])
            self.assertFalse(reload)

        server.run_server = check_start
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary).resolve()
            try:
                os.chdir(data)
                with patch.dict(os.environ, {'LANGGRAPH_CLI_NO_ANALYTICS': '1'}), \
                     patch.dict(sys.modules, {'langgraph_api.cli': server}), \
                     patch.object(sys, 'path', [str(BACKEND), *sys.path]):
                    result = CliRunner().invoke(cli, ['dev', '--host', '127.0.0.1',
                        '--port', '2024', '--no-browser', '--no-reload', '--allow-blocking',
                        '--config', str(BACKEND / 'langgraph.project.json')])
                if result.exception:
                    raise result.exception
                self.assertEqual(result.exit_code, 0)
                self.assertEqual(checked, ['graph', 'app'])
            finally:
                os.chdir(previous)

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.registry = ModelRegistry(self.root / 'models', protector=SyntheticProtector())
        self.registry.save_provider('a', name='合成A', base_url='https://api.deepseek.com', api_key='synthetic-key-a')
        self.registry.save_provider('b', name='合成B', base_url='https://api.deepseek.com', api_key='synthetic-key-b')
        self.first = self.registry.save_model('a', 'deepseek-flash')
        self.second = self.registry.save_model('b', 'deepseek-flash')
        self.registry.select('learning', self.first['id'])
        readonly = ModelRegistry(self.registry.root, protector=SyntheticProtector(), readonly=True)
        self.settings = Settings(self.root / 'settings', self.root, SyntheticProtector(), registry=readonly)

    def test_bound_config_key_and_fingerprint_survive_default_switch(self):
        plan = self.settings.learning_plan()
        course = {'model_revision': identity(plan), 'model_plan': plan}
        self.registry.select('learning', self.second['id'])
        self.assertEqual(self.settings.fingerprint(course), course['model_revision'])
        self.assertEqual(self.settings.model_key(course), 'synthetic-key-a')
        self.assertEqual(self.settings.model_key(), 'synthetic-key-b')
        self.assertTrue(self.settings.status()['model_managed'])
        self.assertNotIn('synthetic-key', str(self.settings.status()))

    def test_changed_bound_configuration_denied_but_unrelated_change_allowed(self):
        plan = self.settings.learning_plan()
        course = {'model_revision': identity(plan), 'model_plan': plan}
        self.registry.save_provider('b', api_key='synthetic-changed-b')
        self.assertEqual(self.settings.fingerprint(course), course['model_revision'])
        self.registry.save_provider('a', api_key='synthetic-changed-a')
        with self.assertRaises(AgentError):
            self.settings.fingerprint(course)

    def test_agent_cannot_create_a_second_model_configuration(self):
        self.assertFalse(hasattr(self.settings, 'configure_model'))
        self.assertFalse((self.root / 'settings/model').exists())

    def test_unverified_single_model_course_is_rejected(self):
        self.assertFalse(hasattr(self.registry, 'bind_legacy'))
        with self.assertRaises(AgentError):
            self.settings.fingerprint({'model_revision': 'unverified-original-fingerprint'})

    def test_project_catalogue_refresh_and_old_version_rejection(self):
        root = self.root / 'sources'
        root.joinpath('legacy').mkdir(parents=True)
        root.joinpath('legacy/旧课程.md').write_text('# 合成旧材料', encoding='utf-8')
        catalogue = ProjectCatalogue(root)
        self.assertEqual(catalogue.catalogue(), [])
        first = publish_sources(root, [{'task_id': 'synthetic-note', 'title': '合成源', 'content': '完整内容', 'version': 'a'}])[0]
        self.assertEqual(len(catalogue.catalogue()), 1)
        self.assertEqual(catalogue.read(first), '完整内容')
        publish_sources(root, [{'task_id': 'synthetic-note', 'title': '合成源', 'content': '新版内容', 'version': 'b'}])
        with self.assertRaises(AgentError):
            catalogue.ensure([first])
        self.assertEqual(catalogue.paths, {})


if __name__ == '__main__':
    unittest.main()
