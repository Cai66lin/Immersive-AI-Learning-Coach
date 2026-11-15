"""新教学闭环仅使用本批临时资料和阻断网络的合成依赖。"""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import socket
import os
import sys
import tempfile
import unittest
from unittest.mock import patch


LEARNING = Path(__file__).resolve().parents[1] / 'app/services/learning'
if str(LEARNING) not in sys.path:
    sys.path.insert(0, str(LEARNING))
TEST_ROOT = Path(os.environ['BILINOTE_SYNTHETIC_ROOT']).resolve()


class Store:
    def __init__(self):
        self.data = {}
        self.fail = None

    async def aget(self, namespace, key):
        value = self.data.get((tuple(namespace), key))
        return SimpleNamespace(value=deepcopy(value)) if value is not None else None

    async def aput(self, namespace, key, value):
        if self.fail and self.fail(tuple(namespace), key, value):
            raise OSError('合成保存失败')
        self.data[(tuple(namespace), key)] = deepcopy(value)

    async def asearch(self, namespace, *, limit=30, offset=0):
        rows = [SimpleNamespace(key=key, value=deepcopy(value))
                for (ns, key), value in sorted(self.data.items()) if ns == tuple(namespace)]
        return rows[offset:offset + limit]


class SyntheticMCP:
    """图回归注入合成文件执行；真实SDK路径由专门stdio用例验证。"""
    def __init__(self, root):
        import json
        self.root = Path(root)
        fixture = Path(__file__).resolve().parents[2] / '.planning/learning-agent-implementation-20261019-001/learning-teaching-acceptance-20261031-001/fixtures/mcp-integration-synthetic-001/mcp-file-definitions.json'
        self.tools = json.loads(fixture.read_text(encoding='utf-8'))
        self.pending = {}

    def status(self):
        return {'ready': True, 'error': None}

    def workspace(self, task):
        from agent.mcp_tools import MCPFiles
        return MCPFiles.workspace(self, task)

    def prepare_workspace(self, task):
        from agent.mcp_tools import MCPFiles
        return MCPFiles.prepare_workspace(self, task)

    async def definitions(self, workspace):
        from agent.contracts import identity
        return deepcopy(self.tools), identity(self.tools)

    async def invoke(self, archive, task, operation, name, arguments):
        from agent.mcp_tools import safe_path, MCPFiles
        from agent.contracts import AgentError
        workspace = self.workspace(task)
        path = safe_path(workspace, arguments['path'])
        if name == 'write_file':
            path.write_bytes(arguments['content'].encode('utf-8'))
            result = {'status': 'success', 'content': '合成文件已保存'}
        elif name == 'read_text_file':
            result = {'status': 'success', 'content': path.read_text(encoding='utf-8')}
        elif name == 'list_directory':
            result = {'status': 'success', 'content': '\n'.join(task['paths'])}
        else:
            raise AgentError('tool_denied')
        await archive.put('mcp-operations', operation, {'status': 'complete', 'result': result,
            'files': MCPFiles.files(workspace, task['paths'])})
        return result

    async def close(self):
        pass


class Index:
    def __init__(self):
        self.rows = {}
        self.fail = False

    def memory_upsert(self, row):
        if self.fail:
            raise OSError('合成索引失败')
        self.rows[row['id']] = deepcopy(row)

    def memory_delete(self, identifier):
        if self.fail:
            raise OSError('合成索引失败')
        self.rows.pop(identifier, None)

    def memory_search(self, query, count, *, allowed=None):
        return [{'memory_id': key, 'revision': row['revision']}
                for key, row in self.rows.items() if allowed is None or key in allowed][:count]


class SyntheticNotes:
    """合成HTTP替身后仍使用真实笔记事务，不复制一套发布算法。"""
    def __init__(self, root, catalogue=None):
        from bilinote_runtime.note_repository import NoteRepository
        from bilinote_runtime.note_repository.knowledge import KnowledgeNotes
        self.repository = NoteRepository(root, free_bytes=lambda: 20 * 1024 ** 3)
        self.core = KnowledgeNotes(self.repository)
        self.catalogue = catalogue
        self.source_bodies = {}

    def repository_sources(self, sources):
        from agent.contracts import identity
        result = {}
        for source in sources:
            catalogue = self.catalogue() if callable(self.catalogue) else self.catalogue
            body = catalogue.read(source) if catalogue is not None else self.source_bodies[source['id']]
            identifier = 'synthetic-source-' + identity(source['id'])
            self.repository.create_note(note_id=identifier)
            detail = self.repository.get(identifier)
            operation = 'freeze-' + identity([source['id'], source['revision']])
            prior = next((row for row in detail['revisions'] if row['id'] == 'revision:' + operation), None)
            if prior:
                if prior['payload']['markdown'] != body:
                    raise AssertionError('同修订合成来源正文变化')
                result[source['id']] = {'note_id': identifier, 'revision_id': prior['id']}
                continue
            head = detail['head']
            revision = self.repository.revise(identifier, body, expected_head=head,
                operation_id=operation)
            result[source['id']] = {'note_id': identifier, 'revision_id': revision['revision_id']}
        return result

    def knowledge_notes(self, course_id):
        return self.core.listing(course_id)

    def knowledge_note(self, note_id):
        from contextlib import closing
        from agent.contracts import AgentError
        with closing(self.repository.database.connect()) as connection:
            row = self.core.heads(connection).get(note_id)
            if row is None:
                raise AgentError('knowledge_reference_changed')
            return {'note_id': note_id, **row}

    def knowledge_receipt(self, course_id, operation_id):
        return self.core.receipt(course_id, operation_id)

    def publish_proposal(self, course, view, operation_id, edits=None):
        bindings = self.repository_sources(course['sources'])
        documents = [{'module_id': row['module_id'], 'note_id': row['note_id'], 'expected_head': row['expected_head'],
            'markdown': (edits or {}).get(row['module_id'], row['markdown']), 'bindings': row['bindings'],
            'sources': [bindings[key] for key in row['source_refs'] if key in bindings]}
            for row in view['documents']]
        return self.core.publish(course['id'], documents, operation_id=operation_id,
            allowed_sources={row['note_id']: row['revision_id'] for row in bindings.values()},
            context={'proposal_revision': view['revision'],
                     'proposals': {row['module_id']: row['revision'] for row in view['documents']}})


class TeachingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=TEST_ROOT)
        self.root = Path(self.temporary.name)
        from _socket import socket as system_socket
        pair_code = getattr(socket.socketpair, '__code__', None)
        def connecting(client, address):
            frame = sys._getframe(1)
            listener = frame.f_locals.get('lsock')
            if (pair_code and frame.f_code is pair_code and listener is not None
                    and address == listener.getsockname()[:2] and address[0] in ('127.0.0.1', '::1')):
                # 多层测试护栏只为标准库事件循环的已核本机配对使用系统连接。
                return system_socket.connect(client, address)
            raise AssertionError('合成验收禁止网络')
        self.network = patch.object(socket.socket, 'connect', new=connecting)
        self.network.start()
        self.addCleanup(self.network.stop)
        self.addCleanup(self.temporary.cleanup)
        self.store = Store()


def policy(**values):
    from agent.resource_budget import validate_policy
    return {'learning_tools': validate_policy({'enabled': True, 'web': True, 'memory': True,
        'search_provider_id': 'synthetic-deepseek', **values})}


def memory_record(**extra):
    return {'kind': 'method', 'body': '先核对输入和适用版本，再检查结果。', 'origin_course_id': 'synthetic-course-a',
            'evidence': [{'attempt_id': 'synthetic-answer', 'text': '用户实际归纳'}],
            'sources': [{'id': 'synthetic-note', 'version': 'v1'}], **extra}


def gateway_module():
    import importlib.util
    import types
    for name, relative in (('app', 'app'), ('app.services', 'app/services')):
        if name not in sys.modules:
            module = types.ModuleType(name)
            module.__path__ = [str(LEARNING.parents[2] / relative)]
            sys.modules[name] = module
    spec = importlib.util.spec_from_file_location('teaching_gateway', LEARNING.parents[1] / 'routers/learning_agent.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KnowledgeFixture(TeachingTest):
    """共享MD权威与Store整理状态的合成装配。"""
    async def asyncSetUp(self):
        await super().asyncSetUp()
        from agent.archive import Archive
        from agent.contracts import identity
        from agent.knowledge_summary import KnowledgeSummary
        from agent.memory import Memory
        from datetime import datetime, timezone, timedelta
        self.archive = Archive(self.store, 'synthetic-summary')
        self.notes = SyntheticNotes(self.root / 'notes')
        self.notes.source_bodies['s'] = '# 原资料\n读取等待约束两次数据之间的间隔。'
        self.memory = Memory(Index())
        self.memory.notes = self.notes
        self.summary = KnowledgeSummary(self.archive, self.memory)
        self.unit = {'title': '读取等待', 'theme': '等待与恢复', 'concept_ids': ['k'], 'source_ids': ['s']}
        self.unit_id = identity(self.unit)
        self.course = {'id': 'synthetic-summary', 'unit_index': 0, 'unit_refs': [self.unit_id],
            'sources': [{'id': 's', 'title': '原资料', 'revision': 'v1'}],
            'knowledge_environment': {'python': '3.12'}, 'learning_tools': {'enabled': True, 'memory': True, 'web': True},
            'review_refs': [], 'evidence_refs': []}
        self.concepts = [{'id': 'k', 'title': '读取等待', 'explanation': '区分读取间隔与任务总时长。'}]
        self.day = datetime(2026, 1, 1, 10, tzinfo=timezone(timedelta(hours=8)))
        await self.archive.put('units', self.unit_id, self.unit)

    async def proposal(self, body='读取等待约束两次数据之间的间隔。', **changes):
        view = await self.summary.preview(self.course)
        plan = view['outline'][0]
        old = next(iter(view['published']), None)
        pending = next(iter(view['documents']), None)
        row = {'module_id': plan['module_id'], 'note_id': plan['note_id'],
            'expected_head': old['revision_id'] if old else None,
            'expected_proposal': pending['revision'] if pending else None,
            'markdown': '# 等待与恢复\n\n## 目录\n- [读取等待](#k-wait)\n\n## 1 读取等待\n\n<a id="k-wait"></a>\n### 1.1 读取间隔\n' + body + '\n',
            'bindings': [{'knowledge_id': 'k', 'anchor': 'k-wait'}], 'source_refs': ['s'],
            'changes': ['在1.1补齐读取等待的适用条件'], 'examples': [], 'personal_errors': [], **changes}
        return row

    async def draft(self, reference='response-one', **changes):
        row = await self.proposal(**changes)
        await self.summary.draft(self.course, self.unit, self.concepts, [row], reference)
        return await self.summary.preview(self.course)

    async def command(self, request_id='confirm-one', *, draft_if_empty=True):
        view = await self.summary.preview(self.course)
        if not view['documents'] and draft_if_empty:
            view = await self.draft()
        self.notes.publish_proposal(self.course, view, request_id)
        return {'request_id': request_id, 'receipt_id': request_id, 'proposal_revision': view['revision']}
