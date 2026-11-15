"""使用固定文件MCP的真实stdio检查，模型与外部网络均不发送。"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.archive import Archive
from agent.contracts import AgentError
from agent.mcp_tools import MCPFiles, safe_path
from learning_teaching_test_support import Store

try:
    SDK = importlib.util.find_spec('langchain.mcp') is not None
except ModuleNotFoundError:
    SDK = False

EXPERIMENT = Path(r'D:\software\BiliNoteLearningAgent\experiments\mcp-markdown-20261106-001')


class BoundaryTests(unittest.TestCase):
    def test_sdk_error_classification_keeps_transient_ids_out_of_correction_details(self):
        from agent.mcp_tools import check_result
        details = []
        for transient in ('lc_one', 'lc_two'):
            with self.assertRaises(AgentError) as raised:
                check_result({'status': 'error', 'content': [{'type': 'text', 'id': transient,
                    'text': 'Invalid arguments: edits must be an array'}]})
            self.assertEqual(raised.exception.category, 'invalid_output')
            self.assertIn('edits', raised.exception.model_feedback['message'])
            details.append(raised.exception.details)
        self.assertEqual(*details)
        for message, category in (('Error: ENAMETOOLONG synthetic', 'mcp_io_failed'),
                                  ('unclassified failure', 'mcp_operation_uncertain')):
            with self.assertRaises(AgentError) as raised:
                check_result({'status': 'error', 'content': message})
            self.assertEqual(raised.exception.category, category)

    def test_unavailable_runtime_has_only_public_status(self):
        self.assertEqual(MCPFiles(Path('synthetic')).status(), {'ready': False, 'error': 'mcp_not_ready'})

    def test_traversal_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(AgentError):
                safe_path(Path(folder), Path(folder) / '../outside.md')

    def test_short_physical_names_keep_full_owner_identity_and_refuse_collisions(self):
        with tempfile.TemporaryDirectory() as folder:
            files = MCPFiles(folder)
            first = {'id': 'a' * 16 + 'first', 'generation': 'b' * 64}
            workspace = files.prepare_workspace(first)
            self.assertEqual(workspace.parts[-2:], ('a' * 16, 'b' * 16))
            self.assertEqual(files.prepare_workspace(first), workspace)
            with self.assertRaisesRegex(AgentError, 'mcp_workspace_conflict'):
                files.prepare_workspace({'id': 'a' * 16 + 'second', 'generation': 'b' * 64})


@unittest.skipUnless(SDK, '本环境未安装MCP SDK；候选环境执行真实stdio')
class FileTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.workspace = self.root / 'task' / 'draft'
        self.guard = self.root / 'node-network.cjs'
        self.guard.write_text("const net=require('node:net');const tls=require('node:tls');function deny(){throw Error('合成禁止网络')}net.Socket.prototype.connect=deny;tls.connect=deny;globalThis.fetch=deny;", encoding='utf-8')
        node = EXPERIMENT / 'node/node-v24.22.2-win-x64/node.exe'
        server = EXPERIMENT / 'server/node_modules/@modelcontextprotocol/server-filesystem/dist/index.js'
        config = {'node': str(node), 'server': str(server),
                  'node_sha256': hashlib.sha256(node.read_bytes()).hexdigest(),
                  'server_sha256': hashlib.sha256(server.read_bytes()).hexdigest()}

        def adapter(configuration):
            from langchain.mcp import MCPAdapter
            configuration['mcpServers']['filesystem']['args'][:0] = ['--require', str(self.guard)]
            return MCPAdapter(configuration)

        self.mcp = MCPFiles(self.root, config, adapter)
        self.store = Store()
        self.archive = Archive(self.store, 'synthetic-mcp-course')
        self.task = {'id': 'task', 'generation': 'draft', 'paths': {'course.md': 'module'}}
        self.mcp.prepare_workspace(self.task)
        self.definitions, binding = await self.mcp.definitions(self.workspace)
        self.task['binding'] = binding
        self.path = self.workspace / 'course.md'

    async def call(self, name, arguments, operation):
        return await self.mcp.invoke(self.archive, self.task, operation, name, arguments)

    async def test_sdk_discovers_four_tools_and_receipt_reuses_same_write(self):
        self.assertEqual({row['function']['name'] for row in self.definitions},
                         {'write_file', 'read_text_file', 'edit_file', 'list_directory'})
        text = '# 知识\r\n\r\n```python\r\nx = 1\r\n```\r\n\r\n| 名称 | 值 |\r\n|---|---|\r\n| 公式 | $x$ |\r\n'
        arguments = {'path': str(self.path), 'content': text}
        result = await self.call('write_file', arguments, 'write-one')
        self.assertEqual(result['status'], 'success')
        with patch.object(self.mcp, 'session', side_effect=AssertionError('已存结果不得重发')):
            self.assertEqual(await self.call('write_file', arguments, 'write-one'), result)
        self.assertEqual(self.path.read_bytes(), text.encode('utf-8'))

    async def test_ambiguous_edit_never_reaches_server(self):
        self.path.write_bytes('重复\n重复\n'.encode('utf-8'))
        with patch.object(self.mcp, 'session', side_effect=AssertionError('歧义编辑不得发送')):
            with self.assertRaisesRegex(AgentError, 'mcp_edit_ambiguous'):
                await self.call('edit_file', {'path': str(self.path), 'edits': [{'oldText': '重复', 'newText': '改变'}]}, 'edit-ambiguous')
        self.assertEqual(self.path.read_bytes(), '重复\n重复\n'.encode('utf-8'))

    async def test_crlf_edit_preserves_untouched_bytes_through_the_existing_sdk(self):
        before = '第一段\r\n第二段\r\n'.encode('utf-8')
        self.path.write_bytes(before)
        result = await self.call('edit_file', {'path': str(self.path), 'edits': [{'oldText': '第二段', 'newText': '补充'}]}, 'crlf')
        self.assertEqual(result['status'], 'success')
        self.assertEqual(self.path.read_bytes(), before.replace('第二段'.encode('utf-8'), '补充'.encode('utf-8')))

    async def test_saving_complete_result_can_retry_without_reexecuting(self):
        self.store.fail = lambda namespace, key, value: namespace[-1] == 'mcp-operations' and value['status'] == 'complete'
        arguments = {'path': str(self.path), 'content': '已实际写入'}
        with self.assertRaisesRegex(AgentError, 'save_failed'):
            await self.call('write_file', arguments, 'save-failure')
        self.assertEqual(self.path.read_text(encoding='utf-8'), '已实际写入')
        self.assertEqual(len(self.mcp.pending), 1)
        self.store.fail = None
        with patch.object(self.mcp, 'session', side_effect=AssertionError('补存不重新执行')):
            self.assertEqual((await self.call('write_file', arguments, 'save-failure'))['status'], 'success')
        await self.mcp.close()

    async def test_uncertain_operation_cannot_be_reissued_after_restart(self):
        await self.archive.put('mcp-operations', 'uncertain', {'signature':
            __import__('agent.contracts', fromlist=['identity']).identity(['task', self.task['binding'], 'write_file', {'path': str(self.path), 'content': '正文'}]), 'status': 'started'})
        with self.assertRaisesRegex(AgentError, 'mcp_operation_uncertain'):
            await self.call('write_file', {'path': str(self.path), 'content': '正文'}, 'uncertain')

    async def test_sdk_exception_is_an_uncertain_stop_and_never_a_parameter_correction(self):
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def broken(_workspace):
            raise ValueError('合成SDK会话故障')
            yield
        with patch.object(self.mcp, 'session', broken):
            with self.assertRaisesRegex(AgentError, 'mcp_operation_uncertain'):
                await self.call('write_file', {'path': str(self.path), 'content': '保留草稿'}, 'sdk-failed')
        self.assertEqual((await self.archive.get('mcp-operations', 'sdk-failed'))['status'], 'uncertain')
        with patch.object(self.mcp, 'session', side_effect=AssertionError('不能重发未知操作')):
            with self.assertRaisesRegex(AgentError, 'mcp_operation_uncertain'):
                await self.call('write_file', {'path': str(self.path), 'content': '保留草稿'}, 'sdk-failed')

    async def test_catalog_identity_change_stops_operation(self):
        self.task['binding'] = 'changed'
        with self.assertRaisesRegex(AgentError, 'mcp_changed'):
            await self.call('write_file', {'path': str(self.path), 'content': '正文'}, 'changed')
        self.assertFalse(self.path.exists())
