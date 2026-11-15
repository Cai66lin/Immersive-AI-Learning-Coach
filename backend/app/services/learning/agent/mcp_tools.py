"""现成SDK负责工具协议；本模块只约束草稿、版本和业务操作回执。"""
from contextlib import asynccontextmanager
from asyncio import CancelledError
from copy import deepcopy
import hashlib
import os
from pathlib import Path
import stat
import re

from .contracts import AgentError, identity, canonical

FILE_TOOLS = frozenset(('read_text_file', 'write_file', 'edit_file', 'list_directory'))


def check_result(result):
    if result.get('status') != 'error':
        return
    content = result.get('content', [])
    message = content if isinstance(content, str) else '\n'.join(
        row.get('text', '') for row in content if isinstance(row, dict) and row.get('type') == 'text')
    if re.search(r'\b(?:ENOENT|EACCES|EPERM|ENOSPC|EIO|ENAMETOOLONG|EROFS|EBUSY|EISDIR|ENOTDIR)\b', message):
        raise AgentError('mcp_io_failed')
    if re.search(r'invalid (?:arguments|parameters)|could not find exact match|multiple matches|validation error', message, re.I):
        error = AgentError('invalid_output', details=[{'path': ['arguments'], 'type': 'sdk_invalid_parameters',
            'expected': '按工具参数声明和当前文件内容修正参数；已保存草稿保留。'}])
        # 完整SDK块留在回执；模型只需具体错误文字，随机内容ID不进入计数。
        error.model_feedback = {'message': message, 'executed': True, 'saved': '实际文件快照已保存，请先读取后修正。'}
        raise error
    raise AgentError('mcp_operation_uncertain')


def safe_path(root, path):
    root, path = Path(root).absolute(), Path(path).absolute()
    for parent in (path, *path.parents):
        if parent.exists() and getattr(parent.lstat(), 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise AgentError('source_denied')
    if not path.resolve().is_relative_to(root.resolve()):
        raise AgentError('source_denied')
    return path


class MCPFiles:
    def __init__(self, root, configuration=None, adapter_factory=None):
        self.root = Path(root).absolute()
        self.configuration = deepcopy(configuration)
        self.adapter_factory = adapter_factory
        self.pending = {}

    def status(self):
        if not self.configuration:
            return {'ready': False, 'error': 'mcp_not_ready'}
        try:
            self.runtime_identity()
            from importlib.util import find_spec
            if self.adapter_factory is None and find_spec('langchain.mcp') is None:
                raise ImportError()
            return {'ready': True, 'error': None}
        except (ImportError, ModuleNotFoundError, OSError, AgentError):
            return {'ready': False, 'error': 'mcp_not_ready'}

    def runtime_identity(self):
        config = self.configuration
        if not isinstance(config, dict) or set(config) != {'node', 'server', 'node_sha256', 'server_sha256'}:
            raise AgentError('mcp_not_ready')
        if any(not isinstance(config[name], str) or not config[name] for name in config):
            raise AgentError('mcp_not_ready')
        for name in ('node', 'server'):
            path = Path(config[name])
            if not path.is_absolute() or path.is_symlink() or not path.is_file():
                raise AgentError('mcp_not_ready')
            if hashlib.sha256(path.read_bytes()).hexdigest() != config[name + '_sha256']:
                raise AgentError('mcp_changed')
        package = Path(config['server'])
        if (len(package.parents) < 4 or package.name != 'index.js' or package.parent.name != 'dist'
                or package.parents[1].name != 'server-filesystem' or package.parents[3].name != 'node_modules'):
            raise AgentError('mcp_not_ready')
        service_root = package.parents[3]
        contents = []
        for path in sorted(service_root.rglob('*')):
            safe_path(service_root, path)
            if path.is_file():
                contents.append([path.relative_to(service_root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest()])
        return identity([config, contents])

    @asynccontextmanager
    async def session(self, workspace):
        runtime = self.runtime_identity()
        workspace = safe_path(self.root, workspace)
        if not workspace.is_dir():
            raise AgentError('mcp_workspace_missing')
        from langchain.mcp import MCPAdapter
        from langchain_core.utils.function_calling import convert_to_openai_tool
        env = {key: value for key, value in os.environ.items()
               if key.upper() in {'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT'}}
        env.update(LANGSMITH_TRACING='false', LANGCHAIN_TRACING_V2='false',
                   TEMP=str(workspace), TMP=str(workspace))
        config = {'mcpServers': {'filesystem': {'command': self.configuration['node'],
                  'args': [self.configuration['server'], str(workspace)], 'env': env}}}
        factory = self.adapter_factory or MCPAdapter
        async with factory(config) as adapter:
            tools = {tool.name: tool for tool in await adapter.list_tools() if tool.name in FILE_TOOLS}
            if set(tools) != FILE_TOOLS:
                raise AgentError('mcp_changed')
            definitions = [convert_to_openai_tool(tools[name]) for name in sorted(tools)]
            yield tools, definitions, identity([runtime, definitions])

    async def definitions(self, workspace):
        async with self.session(workspace) as (_, definitions, signature):
            return definitions, signature

    def workspace(self, task):
        if any(not isinstance(task.get(key), str) or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', task[key]) is None
               for key in ('id', 'generation')):
            raise AgentError('source_denied')
        return safe_path(self.root, self.root / task['id'][:16] / task['generation'][:16])

    def prepare_workspace(self, task):
        workspace = self.workspace(task)
        owner = safe_path(self.root, workspace.with_name(workspace.name + '.identity.json'))
        expected = canonical({'task_id': task['id'], 'generation': task['generation']})
        if workspace.exists() and not owner.exists():
            raise AgentError('mcp_workspace_conflict')
        owner.parent.mkdir(parents=True, exist_ok=True)
        try:
            with owner.open('x', encoding='utf-8') as stream:
                stream.write(expected)
        except FileExistsError:
            if owner.read_text(encoding='utf-8') != expected:
                raise AgentError('mcp_workspace_conflict') from None
        workspace.mkdir(exist_ok=True)
        return workspace

    @staticmethod
    def files(workspace, paths):
        result = {}
        for name in paths:
            path = safe_path(workspace, Path(workspace) / name)
            if path.exists():
                try:
                    result[name] = path.read_bytes().decode('utf-8')
                except (OSError, UnicodeError):
                    raise AgentError('mcp_io_failed') from None
        return result

    async def invoke(self, archive, task, operation, name, arguments):
        workspace = self.prepare_workspace(task)
        signature = identity([task['id'], task['binding'], name, arguments])
        prior = await archive.get('mcp-operations', operation)
        if prior and prior['signature'] != signature:
            raise AgentError('operation_conflict')
        if prior and prior['status'] == 'complete':
            return prior['result']
        pending = self.pending.get(operation)
        if prior and not pending:
            raise AgentError('mcp_operation_uncertain')
        if pending is None:
            if name not in FILE_TOOLS or not isinstance(arguments, dict) or not isinstance(arguments.get('path'), str):
                raise AgentError('tool_denied')
            path = safe_path(workspace, arguments['path'])
            if path != workspace and str(path.relative_to(workspace)) not in task['paths']:
                raise AgentError('source_denied')
            if path == workspace and name != 'list_directory' or path != workspace and name == 'list_directory':
                raise AgentError('source_denied')
            if name == 'edit_file':
                try:
                    current = path.read_bytes().decode('utf-8')
                except (OSError, UnicodeError):
                    raise AgentError('mcp_io_failed') from None
                for index, edit in enumerate(arguments.get('edits', [])):
                    old = edit.get('oldText')
                    if not isinstance(old, str) or not old or current.count(old) != 1:
                        raise AgentError('mcp_edit_ambiguous', details=[{'path': ['edits', index, 'oldText'],
                            'type': 'unique_match', 'expected': '提供在当前正文中精确出现一次的完整上下文。'}])
                    current = current.replace(old, edit['newText'], 1)
            await archive.put('mcp-operations', operation, {'status': 'started', 'signature': signature,
                'task_id': task['id'], 'tool': name, 'before': self.files(workspace, task['paths'])})
            self.pending[operation] = {'signature': signature, 'status': 'started'}
            try:
                async with self.session(workspace) as (tools, _, binding):
                    if binding != task['binding']:
                        raise AgentError('mcp_changed')
                    result = await tools[name].ainvoke({'name': name, 'args': arguments, 'id': operation, 'type': 'tool_call'})
                    pending = {'signature': signature, 'status': 'complete', 'task_id': task['id'], 'tool': name,
                               'result': {'status': result.status, 'content': result.content},
                               'files': self.files(workspace, task['paths'])}
                    self.pending[operation] = pending
            except BaseException as error:
                if self.pending[operation].get('status') == 'complete':
                    raise AgentError('mcp_close_failed') from None
                uncertain = {'signature': signature, 'status': 'uncertain', 'task_id': task['id'], 'tool': name,
                             'files': self.files(workspace, task['paths'])}
                await archive.put('mcp-operations', operation, uncertain)
                self.pending.pop(operation, None)
                if isinstance(error, (AgentError, CancelledError, KeyboardInterrupt, SystemExit)):
                    raise
                raise AgentError('mcp_operation_uncertain') from None
        await archive.put('mcp-operations', operation, pending)
        self.pending.pop(operation, None)
        return pending['result']

    async def close(self):
        if self.pending:
            raise AgentError('save_failed')
