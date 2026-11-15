"""项目记忆以Store版本为准；派生索引完成后才发布可用正文。"""

import asyncio
import re
from copy import deepcopy
from types import SimpleNamespace

from .archive import utc
from .contracts import AgentError, identity, text


NAMESPACE = ('bilinote-learning-v4', 'project-memory')
KINDS = frozenset(('experience', 'method', 'knowledge', 'inference'))


def environment(value):
    if (not isinstance(value, dict) or any(not isinstance(key, str) or not key.strip()
            or not isinstance(item, str) or not item.strip() for key, item in value.items())):
        raise AgentError('memory_scope_invalid')
    result = {key.strip().casefold(): item.strip() for key, item in value.items()}
    if len(result) != len(value) or set(result) & {'__proto__', 'constructor', 'prototype'}:
        raise AgentError('memory_scope_invalid')
    return result


def memory_scope(record):
    value = record.get('scope')
    if value is None:
        return {'kind': 'general' if record['kind'] in ('experience', 'method') and not record.get('version')
                else 'pending', 'versions': {}}
    if not isinstance(value, dict) or set(value) != {'kind', 'versions'}:
        raise AgentError('memory_scope_invalid')
    versions = environment(value['versions'])
    if value['kind'] not in ('general', 'versions', 'pending') or bool(versions) != (value['kind'] == 'versions'):
        raise AgentError('memory_scope_invalid')
    return {'kind': value['kind'], 'versions': versions}


def applicable(record, versions):
    scope = memory_scope(record)
    return scope['kind'] == 'general' or scope['kind'] == 'versions' and all(
        versions.get(key) == value for key, value in scope['versions'].items())


class RemoteStore:
    """附加HTTP接口通过同实例Store REST访问固定命名空间。"""
    def __init__(self, client, prefix=NAMESPACE):
        self.client, self.prefix = client, tuple(prefix)

    def namespace(self, namespace):
        permitted = tuple(namespace)[:len(self.prefix)] == self.prefix or tuple(namespace)[:len(NAMESPACE)] == NAMESPACE
        if not permitted or any(not isinstance(item, str) or '.' in item for item in namespace):
            raise AgentError('source_denied')
        return list(namespace)

    async def aget(self, namespace, key):
        labels = self.namespace(namespace)
        response = await self.client.get('/store/items', params={'namespace': '.'.join(labels), 'key': key})
        if response.status_code == 404:
            return None
        response.raise_for_status()
        value = response.json()
        return SimpleNamespace(value=value['value']) if value else None

    async def aput(self, namespace, key, value):
        response = await self.client.put('/store/items', json={
            'namespace': self.namespace(namespace), 'key': key, 'value': value})
        response.raise_for_status()

    async def asearch(self, namespace, *, limit=30, offset=0):
        response = await self.client.post('/store/items/search', json={
            'namespace_prefix': self.namespace(namespace), 'limit': limit, 'offset': offset})
        response.raise_for_status()
        return [SimpleNamespace(value=row['value']) for row in response.json()['items']]


class Memory:
    def __init__(self, retrieval, notes=None):
        self.retrieval = retrieval
        self.notes = notes
        self.lock = asyncio.Lock()

    @staticmethod
    async def get(store, identifier):
        item = await store.aget((*NAMESPACE, 'records'), identifier)
        return deepcopy(item.value) if item else None

    @staticmethod
    async def put(store, kind, identifier, value):
        try:
            await store.aput((*NAMESPACE, kind), identifier, deepcopy(value))
        except Exception:
            raise AgentError('save_failed') from None

    async def list(self, store, offset=0, limit=30):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise AgentError('invalid_input')
        items = await store.asearch((*NAMESPACE, 'records'), limit=limit, offset=offset)
        return {'items': [deepcopy(item.value) for item in items if item.value['status'] != 'deleted'],
                'next_offset': offset + len(items) if len(items) == limit else None}

    async def change(self, store, operation_id, *, record=None, memory_id=None,
                     expected_revision=None, body=None, delete=False, scope=None, summary_ref=None):
        request = {'record': record, 'memory_id': memory_id, 'expected_revision': expected_revision,
                   'body': body, 'delete': delete}
        if scope is not None:
            request['scope'] = scope
        if summary_ref is not None:
            request['summary_ref'] = deepcopy(summary_ref)
        fingerprint = identity(request)
        if not isinstance(operation_id, str) or not operation_id:
            raise AgentError('invalid_input')
        async with self.lock:
            item = await store.aget((*NAMESPACE, 'operations'), operation_id)
            previous = deepcopy(item.value) if item else None
            if previous and previous['fingerprint'] != fingerprint:
                raise AgentError('operation_conflict')
            if previous and previous['status'] == 'complete':
                return deepcopy(previous['result'])
            if previous:
                target = previous['target']
                current = await self.get(store, target['id'])
                if current and current['revision'] != target['revision']:
                    raise AgentError('stale_revision')
            elif record is not None:
                if (not isinstance(record, dict) or record.get('kind') not in KINDS
                        or not isinstance(record.get('origin_course_id'), str)
                        or not isinstance(record.get('evidence'), list) or not record['evidence']
                        or not isinstance(record.get('sources', []), list)
                        or any(not isinstance(row, dict) for row in record.get('evidence', []) + record.get('sources', []))
                        or record.get('version') is not None and not isinstance(record['version'], str)
                        or record.get('knowledge_key') is not None and
                            (not isinstance(record['knowledge_key'], str) or not record['knowledge_key'])
                        or set(record) - {'kind', 'body', 'origin_course_id', 'evidence', 'sources', 'version', 'scope', 'knowledge_key', 'summary_ref'}):
                    raise AgentError('memory_evidence_required')
                text(record.get('body'), 'invalid_input')
                identifier = identity(record)
                existing = await self.get(store, identifier)
                if existing:
                    if existing['status'] in ('indexing', 'deleting', 'deleted'):
                        raise AgentError('memory_update_pending')
                    return existing
                target = {**deepcopy(record), 'id': identifier, 'revision': 1,
                          'created_at': utc(), 'updated_at': utc(),
                          'status': 'pending_confirmation' if record['kind'] == 'inference' else 'ready'}
                target['scope'] = memory_scope(record)
                if target['scope']['kind'] == 'pending':
                    target['status'] = 'pending_confirmation'
            else:
                current = await self.get(store, memory_id)
                if not current or current['status'] in ('indexing', 'deleting', 'deleted'):
                    raise AgentError('memory_unavailable')
                if type(expected_revision) is not int or current['revision'] != expected_revision:
                    raise AgentError('stale_revision')
                if not delete:
                    text(body, 'invalid_input')
                target = {**current, 'revision': current['revision'] + 1, 'updated_at': utc(),
                          'body': '' if delete else body,
                          'status': 'deleted' if delete else current['status']}
                target['scope'] = memory_scope({**current, **({'scope': scope} if scope is not None else {})})
                if summary_ref is not None:
                    target['summary_ref'] = deepcopy(summary_ref)
                if not delete:
                    target['status'] = 'pending_confirmation' if target['kind'] == 'inference' or target['scope']['kind'] == 'pending' else 'ready'
            reference = target.get('summary_ref')
            if reference is not None and (not isinstance(reference, dict)
                    or set(reference) != {'course_id', 'note_id', 'revision', 'knowledge_id', 'anchor'}
                    or any(not isinstance(item, str) or not item for item in reference.values())
                    or reference['course_id'] != target['origin_course_id']):
                raise AgentError('memory_evidence_required')
            intent = {'fingerprint': fingerprint, 'status': 'pending', 'target': target, 'request': request}
            await self.put(store, 'operations', operation_id, intent)
            await self.put(store, 'versions', identity(target), target)
            await self.put(store, 'records', target['id'],
                           {**target, 'status': 'deleting' if delete or target['status'] == 'deleted' else 'indexing',
                            'pending_operation_id': operation_id})
            try:
                if target['status'] == 'ready':
                    await asyncio.to_thread(self.retrieval.memory_upsert, target)
                else:
                    await asyncio.to_thread(self.retrieval.memory_delete, target['id'])
            except Exception:
                raise AgentError('memory_index_failed') from None
            await self.put(store, 'records', target['id'], target)
            await self.put(store, 'operations', operation_id,
                           {**intent, 'status': 'complete', 'result': target})
            return deepcopy(target)

    async def resume(self, store, operation_id):
        item = await store.aget((*NAMESPACE, 'operations'), operation_id)
        if item is None:
            raise AgentError('memory_operation_missing')
        return await self.change(store, operation_id, **deepcopy(item.value['request']))

    async def valid(self, store, identifier, revision):
        row = await self.get(store, identifier)
        return (row is not None and row['status'] == 'ready' and row['revision'] == revision
                and await self.summary_valid(store, row))

    async def summary_valid(self, store, row):
        reference = row.get('summary_ref')
        if not reference:
            return True
        if self.notes is None:
            return False
        try:
            document = await asyncio.to_thread(self.notes.knowledge_note, reference['note_id'])
        except AgentError as error:
            if error.category in ('knowledge_reference_changed', 'source_denied'):
                return False
            raise
        return bool(document['course_id'] == reference['course_id']
                    and document['revision_id'] == reference['revision']
                    and any(binding['knowledge_id'] == reference['knowledge_id']
                            and binding['anchor'] == reference['anchor'] for binding in document.get('bindings', [])))

    async def refresh_notes(self, store):
        offset = 0
        while True:
            page = await store.asearch((*NAMESPACE, 'records'), limit=100, offset=offset)
            for item in page:
                row, reference = item.value, item.value.get('summary_ref')
                if not reference or row['status'] not in ('ready', 'pending_confirmation'):
                    continue
                if self.notes is None:
                    raise AgentError('knowledge_repository_unavailable')
                try:
                    document = await asyncio.to_thread(self.notes.knowledge_note, reference['note_id'])
                except AgentError as error:
                    if error.category in ('knowledge_reference_changed', 'source_denied'):
                        continue
                    raise
                if document['revision_id'] == reference['revision']:
                    continue
                if not any(binding['knowledge_id'] == reference['knowledge_id'] and binding['anchor'] == reference['anchor']
                           for binding in document.get('bindings', [])):
                    continue
                from .knowledge_summary import KnowledgeSummary
                body = KnowledgeSummary.fragment(document, reference['anchor'])
                await self.change(store, identity(['knowledge-note-refresh', row['id'], row['revision'], document['revision_id']]),
                    memory_id=row['id'], expected_revision=row['revision'], body=body,
                    summary_ref={**reference, 'revision': document['revision_id']})
            if len(page) < 100:
                break
            offset += len(page)

    async def search(self, store, query, *, version=None, count=6):
        text(query, 'invalid_input')
        await self.refresh_notes(store)
        if type(count) is not int or not 1 <= count <= 30:
            raise AgentError('invalid_input')
        versions = environment({} if version is None else version)
        eligible, offset = {}, 0
        # shortcut: 单机先按Store筛适用范围；记忆分页成为交互瓶颈时下推筛选与关键词索引。
        while True:
            page = await store.asearch((*NAMESPACE, 'records'), limit=100, offset=offset)
            for item in page:
                row = item.value
                if row['status'] == 'ready' and applicable(row, versions) and await self.summary_valid(store, row):
                    eligible[row['id']] = row
            if len(page) < 100:
                break
            offset += len(page)
        if not eligible:
            return []
        candidates = await asyncio.to_thread(self.retrieval.memory_search, query, count * 4, allowed=list(eligible))
        semantic = list(dict.fromkeys(row['memory_id'] for row in candidates
            if row['memory_id'] in eligible and row['revision'] == eligible[row['memory_id']]['revision']))
        words = set(re.findall(r'[\w.]+', query.casefold()))
        scores = {key: sum(word in row['body'].casefold() for word in words)
                  + 2 * (query.casefold() in row['body'].casefold()) for key, row in eligible.items()}
        keyword = sorted((key for key, score in scores.items() if score), key=lambda key: (-scores[key], key))
        ranks = {}
        for rows in (semantic, keyword):
            for rank, key in enumerate(rows):
                ranks[key] = ranks.get(key, 0) + 1 / (60 + rank)
        result = []
        for identifier in sorted(ranks, key=lambda key: (-ranks[key], key)):
            row = await self.get(store, identifier)
            if (not row or row['status'] != 'ready' or row['revision'] != eligible[identifier]['revision']
                    or not applicable(row, versions) or not await self.summary_valid(store, row)):
                continue
            result.append(row)
            if len(result) == count:
                break
        return result
