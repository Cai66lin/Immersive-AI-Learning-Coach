"""随包组件按相对路径和摘要定位；不取得或执行真实运行组件。"""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import importlib.util
from types import SimpleNamespace
import zipfile
from unittest.mock import patch

from bilinote_runtime import profile


class ReleaseRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec('langgraph'), '独立Agent装配属于Agent环境')
    def test_installed_agent_entry_builds_real_graph_with_installation_bound_services(self):
        import os
        from agent import instance
        backend = Path(__file__).resolve().parents[1]
        original_directory = Path.cwd()
        original_tempdir = tempfile.tempdir
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); value = self.fixture(root)
            data = root / 'data/learning-agent'; data.mkdir(parents=True)
            try:
                with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}):
                    os.chdir(data)
                    spec = importlib.util.spec_from_file_location('synthetic_installed_agent_entry', backend / 'learning_agent_entry.py')
                    entry = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(entry)
                    self.assertEqual(entry.INSTANCE, 'production')
                    self.assertEqual(entry.services.settings.registry.root, root / 'data/settings/models')
                    self.assertEqual(entry.services.retrieval.embedding.root, root / 'runtime/e5')
                    self.assertEqual(entry.services.mcp.root, data / 'note-workspaces')
                    self.assertEqual(entry.services.mcp.configuration['node'], str(root / value['components']['node']['path']))
                    self.assertIsNotNone(entry.graph)
            finally:
                os.chdir(original_directory)
                tempfile.tempdir = original_tempdir
                instance._instances.pop(str(data.resolve()), None)

    def tool(self):
        path = Path(__file__).resolve().parents[2] / 'tools/prepare-learning-runtime.py'
        spec = importlib.util.spec_from_file_location('synthetic_runtime_preparer', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_runtime_preparation_uses_standard_offline_pip_and_keeps_original_sources(self):
        tool = self.tool()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            incoming, output = root / 'incoming', root / 'output'
            incoming.mkdir(); output.mkdir()
            def entry(name, content):
                path = incoming / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
                return {'source': name, 'bytes': len(content), 'sha256': hashlib.sha256(content).hexdigest()}
            archive = incoming / 'python.zip'
            with zipfile.ZipFile(archive, 'w') as package:
                package.writestr('python.exe', b'synthetic-python')
                package.writestr('python312._pth', b'original')
            assets, components = {}, {'python': {'path': 'runtime/python/python.exe', 'version': 'synthetic'}}
            for name in ('agent_config', 'node', 'filesystem', 'webview2', 'e5', 'minilm', 'ffmpeg', 'ffprobe'):
                directory = name in ('webview2', 'e5', 'minilm')
                path = 'runtime/' + name
                assets[path + '/component.bin' if directory else path] = entry(name + '.bin', name.encode())
                components[name] = {'path': path, 'version': 'synthetic'}
            assets['licenses/synthetic.txt'] = entry('license.txt', b'synthetic-license')
            assets['learning-agent/backend/empty.py'] = entry('empty.py', b'')
            patches = {name: entry('patches/' + name, name.encode()) for name in tool.PATCHES}
            document = {'format': 'bilinote-learning-distribution-v1', 'app_version': '2.5.0', 'python_version': '3.12',
                'python_archive': entry('python.zip', archive.read_bytes()), 'files': assets, 'components': components,
                'patches': patches, 'licenses': ['licenses/synthetic.txt'], 'wheels': [entry('synthetic.whl', b'wheel')]}
            lock = root / 'requirements.lock'; lock.write_text('synthetic==1', encoding='utf-8')
            document['lock_sha256'] = tool.digest(lock)
            calls = []
            def install(command, **options):
                calls.append((command, options))
                site = Path(command[command.index('--target') + 1])
                for name in tool.PATCHES:
                    path = site / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(b'official-wheel')
                return SimpleNamespace(stdout='synthetic-success', returncode=0)
            with patch.object(tool.sys, 'version_info', (3, 12, 6)), patch.object(tool, 'PATCHES', {
                    name: item['sha256'] for name, item in patches.items()}):
                manifest = tool.prepare(document, incoming, output, output / 'distribution', lock, run=install)
                with self.assertRaisesRegex(ValueError, '已存在'):
                    tool.prepare(document, incoming, output, output / 'distribution', lock, run=install)
            command, options = calls[0]
            for flag in ('--no-index', '--no-deps', '--only-binary=:all:', '--require-hashes', '--no-compile', '--isolated'):
                self.assertIn(flag, command)
            self.assertTrue(Path(options['env']['TEMP']).is_relative_to(output))
            self.assertNotIn('preparation.log', manifest['files'])
            self.assertEqual(manifest['files']['learning-agent/backend/empty.py']['bytes'], 0)
            self.assertIn('../../learning-agent/backend', (output / 'distribution/runtime/python/python312._pth').read_text(encoding='utf-8'))
            self.assertEqual(tool.digest(archive), document['python_archive']['sha256'])
            self.assertEqual(len(calls), 1)

    def test_preparation_rejects_private_paths_changed_inputs_and_existing_targets(self):
        tool = self.tool()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); path = root / 'component.bin'; path.write_bytes(b'original')
            entry = {'source': 'component.bin', 'bytes': 8, 'sha256': hashlib.sha256(b'original').hexdigest()}
            self.assertEqual(tool.source_file(root, entry), path)
            path.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                tool.source_file(root, entry)
            for name in ('../outside', 'data/owned', '.env', 'runtime/key.dpapi', 'C:/outside'):
                with self.assertRaises(ValueError):
                    tool.relative(name)
            with patch.object(tool.sys, 'version_info', (3, 12, 6)):
                with self.assertRaisesRegex(ValueError, '已存在'):
                    tool.prepare({'format': 'bilinote-learning-distribution-v1', 'app_version': '2.5.0',
                                  'python_version': '3.12'}, root, root, root, path)

    def fixture(self, root):
        components = {}
        files = {}
        directories = {'webview2', 'e5', 'minilm'}
        for name in ('python', 'agent_config', 'node', 'filesystem', 'webview2', 'e5', 'minilm', 'ffmpeg', 'ffprobe'):
            relative = 'runtime/' + name
            if name in directories:
                content = relative + '/component.bin'
            else:
                relative += '.bin'
                content = relative
            path = root / content
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(('synthetic-' + name).encode('utf-8'))
            files[content] = {'bytes': path.stat().st_size,
                              'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
            components[name] = {'path': relative, 'version': 'synthetic-1'}
        value = {'format': 'bilinote-runtime-v1', 'profile': 'production', 'app_version': '2.5.0',
                 'components': components, 'files': files}
        self.save(root, value)
        return value

    def save(self, root, value):
        (root / 'runtime-manifest.json').write_text(json.dumps(value), encoding='utf-8')

    def test_components_are_bound_to_installation_and_actual_file_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value = self.fixture(root)
            environment = {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}
            with patch.dict(os.environ, environment):
                self.assertEqual(profile.runtime_component('python'), root / value['components']['python']['path'])
                self.assertEqual(profile.runtime_component('e5'), root / 'runtime/e5')
                (root / value['components']['python']['path']).write_bytes(b'changed')
                with self.assertRaises(profile.ProfileError):
                    profile.runtime_component('python')

    def test_traversal_data_paths_and_missing_resources_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value = self.fixture(root)
            environment = {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}
            with patch.dict(os.environ, environment):
                for invalid in ('../outside', 'data/owned-model', '/absolute', 'C:/outside'):
                    with self.subTest(invalid=invalid):
                        changed = json.loads(json.dumps(value))
                        changed['components']['python']['path'] = invalid
                        self.save(root, changed)
                        with self.assertRaises(profile.ProfileError):
                            profile.runtime_component('python')
                self.save(root, value)
                (root / 'runtime/e5/component.bin').unlink()
                with self.assertRaises(profile.ProfileError):
                    profile.runtime_component('e5')

    def test_unknown_manifest_or_project_identity_is_not_a_release(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            value = self.fixture(root)
            with patch.dict(os.environ, {'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': temporary}):
                value['profile'] = 'development'
                self.save(root, value)
                with self.assertRaises(profile.ProfileError):
                    profile.runtime_component('node')
            with patch.dict(os.environ, {'BILINOTE_PROFILE': 'development'}):
                with self.assertRaises(profile.ProfileError):
                    profile.runtime_component('node')


if __name__ == '__main__':
    unittest.main()
