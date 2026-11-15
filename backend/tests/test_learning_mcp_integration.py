"""MCP候选环境的安装边界及生产装配合成验证。"""
from pathlib import Path
import importlib.util
import os
import io
import builtins
import tempfile
import unittest
from unittest.mock import patch
import importlib.util as util

SCRIPTS = Path(__file__).resolve().parents[2] / '.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/scripts'


class EnvironmentTests(unittest.TestCase):
    @staticmethod
    def module():
        spec = importlib.util.spec_from_file_location('mcp_environment', SCRIPTS / 'prepare_mcp_integration_environment.py')
        result = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(result)
        return result

    def test_bootstrap_receives_only_safe_environment_and_experiment_temp(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'synthetic-sensitive'}):
            root = Path(folder)
            env = module.environment(root)
            with patch.object(module.subprocess, 'run') as run:
                module.bootstrap(root, env)
            self.assertEqual(run.call_args.kwargs['env']['TEMP'], str(root / 'tmp'))
            self.assertEqual(run.call_args.kwargs['env']['TMP'], str(root / 'tmp'))
            self.assertNotIn('DEEPSEEK_API_KEY', run.call_args.kwargs['env'])
            self.assertIn('venv', run.call_args.args[0])

    def test_changed_local_wheel_is_refused(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as folder:
            wheel = Path(folder) / module.WHEEL.name
            wheel.write_bytes(b'synthetic-tampered-wheel')
            with self.assertRaises(ValueError):
                module.verified_wheel(wheel)

    def test_unregistered_filename_is_refused(self):
        module = self.module()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                module.verified_wheel(Path(folder) / 'other.whl')

    def test_real_containers_and_outside_writes_remain_blocked(self):
        import probe_mcp_markdown as guard
        root = Path(__file__).resolve().parents[2]
        marker = root / '.local-data/mcp-denied-synthetic-marker.dpapi'
        self.assertFalse(marker.exists())
        for opening in (Path.read_bytes, lambda p: p.open('rb'), lambda p: io.open(p, 'rb'),
                        lambda p: builtins.open(p, 'rb'), lambda p: os.open(p, os.O_RDONLY)):
            with self.subTest(opening=opening), self.assertRaises(AssertionError):
                opening(marker)
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            allowed = parent / 'allowed'
            allowed.mkdir()
            outside = parent / 'denied'
            with patch.object(guard, 'FIXTURE', allowed):
                for writing in (lambda: outside.mkdir(), lambda: (outside / 'marker').write_bytes(b'synthetic')):
                    with self.subTest(writing=writing), self.assertRaises(AssertionError):
                        writing()
            self.assertFalse(outside.exists())

    def test_only_synthetic_protector_files_are_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'registry.dpapi'
            path.write_bytes(b'synthetic-protector-only')
            self.assertEqual(path.read_bytes(), b'synthetic-protector-only')

    def test_candidate_patch_must_match_both_registered_files_before_any_write(self):
        import hashlib
        module = self.module()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original, candidate = root / 'original', root / 'candidate'
            original.mkdir()
            candidate.mkdir()
            for name in module.PATCHES:
                (original / name).write_bytes(b'synthetic-patched')
                (candidate / name).write_bytes(b'synthetic-official')
            expected = {name: (hashlib.sha256(b'synthetic-patched').hexdigest(),
                               hashlib.sha256(b'synthetic-official').hexdigest()) for name in module.PATCHES}
            with patch.object(module, 'PATCHES', expected):
                self.assertEqual(len(module.patch_bytes(original, candidate)), 2)
                (candidate / 'checkpoint.py').write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    module.patch_bytes(original, candidate)
            self.assertEqual((candidate / '_persistence.py').read_bytes(), b'synthetic-official')


try:
    SDK = util.find_spec('langchain.mcp') is not None
except ModuleNotFoundError:
    SDK = False


@unittest.skipUnless(SDK, '完整候选环境验证真实SDK和生产图')
class MCPGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_keeps_invalid_draft_and_reuses_local_edit_for_correction(self):
        from test_learning_note_tasks import TaskTests
        fixture = TaskTests('test_missing_anchor_can_be_fixed_without_losing_the_original_draft')
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        fixture.services.mcp = self.services.mcp
        await fixture.test_missing_anchor_can_be_fixed_without_losing_the_original_draft()

    async def test_real_stdio_updates_a_published_dependency_with_its_original_source(self):
        from test_learning_note_tasks import TaskTests
        fixture = TaskTests('test_reordering_collects_published_dependency_and_keeps_its_actual_sources')
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        fixture.services.mcp = self.services.mcp
        await fixture.test_reordering_collects_published_dependency_and_keeps_its_actual_sources()

    async def asyncSetUp(self):
        from test_learning_agent_graph import GraphTests
        from test_learning_mcp import FileTests
        await GraphTests.asyncSetUp(self)
        self.addAsyncCleanup(GraphTests.asyncTearDown, self)
        fixture = FileTests()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.services.mcp = fixture.mcp

    async def create(self, **extra):
        from test_learning_agent_graph import GraphTests
        return await GraphTests.create(self, **extra)

    async def resume(self, *args, **kwargs):
        from test_learning_agent_graph import GraphTests
        return await GraphTests.resume(self, *args, **kwargs)

    async def test_production_graph_uses_sdk_file_tools_before_canonical_review(self):
        from test_learning_agent_graph import GraphTests
        from agent.archive import Archive
        from agent.server import create_app
        from agent.model import NOTES_SYSTEM
        from copy import deepcopy
        note_inputs = []
        original = self.services.model.complete
        async def capture(messages, tools, operation, payload, *args, **kwargs):
            if payload.get('note_task'):
                note_inputs.append((deepcopy(messages), deepcopy(payload['note_task'])))
                finish = next(tool for tool in tools if tool['function']['name'] == 'collect_summary')
                self.assertIn('disputes', finish['function']['parameters']['required'])
            return await original(messages, tools, operation, payload, *args, **kwargs)
        self.services.model.complete = capture
        self.addCleanup(setattr, self.services.model, 'complete', original)
        view = await GraphTests.prepare(self)
        for answer in ({'action': 'continue'}, {'action': 'continue'}, {'selected': 'apply'},
                       {'action': 'continue'}, {'text': '本人合成应用'}, {'action': 'continue'}):
            view = await self.resume(view, answer=answer)
        self.assertEqual(view['activity']['kind'], 'summary')
        if not view['knowledge_summary']['documents']:
            import json
            archive = Archive(self.store, view['id'])
            operations = await self.store.asearch(archive.namespace('mcp-operations'), limit=100)
            print('合成文件停点', json.dumps({'public': view,
                'operations': [row.value for row in operations]}, ensure_ascii=False))
        self.assertEqual(len(view['knowledge_summary']['documents']), 1)
        self.assertTrue(note_inputs)
        for messages, task in note_inputs:
            self.assertEqual(messages[0]['content'], NOTES_SYSTEM)
            self.assertEqual(task['teaching_suggestion']['origin'], 'teaching_model')
            self.assertTrue(task['classroom'])
            self.assertTrue(all('activity' in row and 'attempt' in row for row in task['classroom']))
            self.assertTrue(all(row['source_role'] == 'selected_course_material' for row in task['source_bodies']))
        states = [next(row for row in task['documents'] if set(row['bindings']) & set(task['unit']['concept_ids']))['content_state']
                  for _, task in note_inputs]
        self.assertEqual(states[0], 'outline_only')
        self.assertEqual(states, ['outline_only'] * len(states))
        self.assertTrue(any(message['role'] == 'tool' for messages, _ in note_inputs[1:] for message in messages))
        self.assertEqual(self.notes.knowledge_notes(view['id']), [])
        archive = Archive(self.store, view['id'])
        operations = await self.store.asearch(archive.namespace('mcp-operations'), limit=100)
        self.assertEqual([row.value['tool'] for row in operations], ['write_file'])
        self.assertEqual(operations[0].value['status'], 'complete')
        before = len((await archive.course())['usage'])
        confirmed = await GraphTests.confirm_notes(self, view)
        self.assertEqual(confirmed['activity']['kind'], 'unit_boundary')
        self.assertEqual(len((await archive.course())['usage']), before)
        self.assertEqual(len(self.notes.knowledge_notes(view['id'])), 1)
        application = create_app(self.services, 'synthetic-instance')
        self.assertTrue(application.routes)
