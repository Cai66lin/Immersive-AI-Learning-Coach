"""空状态与退场边界，全部使用临时资料和显式模拟能力。"""
from importlib.util import find_spec
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from agent.contracts import AgentError, validate_command
from agent.instance import get_services

ROOT = Path(__file__).resolve().parents[2]
BATCH = ROOT / '.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001'


class FreshStateTests(unittest.TestCase):
    def test_real_request_requires_explicit_runtime_profile_before_any_sdk(self):
        from unittest.mock import Mock
        from agent.model import Model
        from test_learning_agent_model import Settings
        config = Settings().model_config()
        config.pop('runtime_profile', None)
        sdk = Mock(side_effect=AssertionError('参数未冻结时不得创建SDK'))
        for profile in (None, {}, {'version': 0}):
            value = dict(config)
            if profile is not None:
                value['runtime_profile'] = profile
            settings = SimpleNamespace(model_config=lambda *args, **kwargs: value)
            with self.subTest(profile=profile), self.assertRaisesRegex(AgentError, 'capacity_configuration_required'):
                Model(settings, sdk).prepare([], [], 'guide')
        sdk.assert_not_called()

    def test_command_type_is_rejected_without_state_or_transport(self):
        for kind in ([], {}, None, 1, True):
            with self.subTest(kind=kind), self.assertRaisesRegex(AgentError, 'invalid_input'):
                validate_command({'kind': kind})

    def test_retired_files_have_exact_archives_and_are_not_active(self):
        import hashlib
        manifest = json.loads((BATCH / 'reports/fresh-state-retirement-001.json').read_text(encoding='utf-8'))
        rows = manifest['files'] if isinstance(manifest, dict) else manifest
        self.assertGreater(len(rows), 80)
        for row in rows:
            with self.subTest(path=row['path']):
                self.assertFalse((ROOT / row['path']).exists())
                archive = ROOT / row['archive']
                self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), row['sha256'])

    def test_removed_commands_are_rejected_before_any_operation(self):
        for kind in ('analyse_batch', 'review_complete', 'unknown', '', None):
            with self.subTest(kind=kind), self.assertRaisesRegex(AgentError, 'invalid_input'):
                validate_command({'kind': kind})
        self.assertEqual(validate_command({'kind': 'continue'})['kind'], 'continue')

    def test_debug_requires_explicit_mock_injection(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(ValueError):
                get_services(root / 'agent', root)
            services = SimpleNamespace(settings=SimpleNamespace(
                model_config=lambda: {'mode': 'mock'}, status=lambda: {'tracing_enabled': False}))
            self.assertIs(get_services(root / 'agent', root, injected=services), services)
            services.settings.model_config = lambda: {'mode': 'real'}
            with self.assertRaises(ValueError):
                get_services(root / 'agent', root, injected=services)


@unittest.skipUnless(find_spec('langgraph'), '图验收在既有Agent环境执行')
class FreshGraphTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_store_creates_only_current_state_and_rejects_batch(self):
        from test_learning_agent_graph import GraphTests
        from agent.archive import Archive
        fixture = GraphTests()
        await fixture.asyncSetUp()
        self.addAsyncCleanup(fixture.asyncTearDown)
        archive = Archive(fixture.store, fixture.config['configurable']['thread_id'])
        self.assertIsNone(await archive.course())
        view = await fixture.create()
        course = await archive.course()
        self.assertEqual(course['state_version'], 1)
        self.assertEqual(set(course['model_plan']['roles']), {'guide', 'analyse', 'route', 'teach'})
        self.assertEqual(course['analysis_done'], [])
        before = await archive.course()
        with self.assertRaisesRegex(AgentError, 'invalid_input'):
            await fixture.graph.ainvoke({'command': {'kind': 'analyse_batch',
                'expected_revision': view['revision'], 'request_id': 'synthetic-retired'}}, fixture.config)
        self.assertEqual(await archive.course(), before)

