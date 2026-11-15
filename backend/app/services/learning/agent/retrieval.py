"""本机Embedding、独立Chroma与关键词融合；索引不是课程权威状态。"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re
from threading import RLock

from .contracts import AgentError, identity
from .sources import Catalogue, token_fragments


MODEL_REVISION = '614241f622f53c4eeff9890bdc4f31cfecc418b3'


def keywords(value: str) -> list[str]:
    result = re.findall(r'[a-z0-9_]+', value.lower())
    for block in re.findall(r'[\u3400-\u9fff]+', value):
        result.extend(block)
        result.extend(block[index:index + 2] for index in range(len(block) - 1))
    return result


class E5Embedding:
    def __init__(self, root: Path, cache_dir: Path | None = None):
        self.root = Path(root)
        self.cache_dir = Path(cache_dir) if cache_dir is not None else self.root.parents[1] / 'cache' / 'fastembed'
        self.model = None
        self.tokenizer = None
        self.lock = RLock()

    def load(self):
        with self.lock:
            if self.model is not None:
                return
            lock = json.loads((self.root / 'source-lock.json').read_text(encoding='utf-8'))
            if not lock.get('verified') or lock.get('revision') != MODEL_REVISION:
                raise AgentError('embedding_not_ready')
            for item in lock['files']:
                filename = self.root / item['file']
                filename.resolve().relative_to(self.root.resolve())
                hasher = hashlib.sha256()
                with filename.open('rb') as source:
                    for block in iter(lambda: source.read(1024 * 1024), b''):
                        hasher.update(block)
                if hasher.hexdigest() != item['sha256']:
                    raise AgentError('embedding_revision')
            from fastembed import TextEmbedding
            from fastembed.common.model_description import ModelSource, PoolingType
            from tokenizers import Tokenizer
            name = 'intfloat/multilingual-e5-small'
            if not any(item['model'] == name for item in TextEmbedding.list_supported_models()):
                TextEmbedding.add_custom_model(
                    model=name, pooling=PoolingType.MEAN, normalization=True,
                    sources=ModelSource(hf=name), dim=384, model_file='onnx/model.onnx')
            self.model = TextEmbedding(
                name, cache_dir=str(self.cache_dir),
                specific_model_path=str(self.root), local_files_only=True,
                providers=['CPUExecutionProvider'], threads=1,
            )
            self.tokenizer = Tokenizer.from_file(str(self.root / 'tokenizer.json'))

    def documents(self, values: list[str]) -> list[list[float]]:
        self.load()
        with self.lock:
            return [item.tolist() for item in self.model.embed(['passage: ' + value for value in values])]

    def query(self, value: str) -> list[float]:
        self.load()
        with self.lock:
            return next(self.model.embed(['query: ' + value])).tolist()

    def fragments(self, body: str) -> list[dict]:
        self.load()
        with self.lock:
            return token_fragments(body, self.tokenizer)


class Retrieval:
    def __init__(self, root: Path, catalogue: Catalogue, embedding):
        self.root, self.catalogue, self.embedding = Path(root), catalogue, embedding
        self.client = None
        self.lock = RLock()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        with self.lock:
            if self.client is not None:
                self.client.close()
                self.client = None

    def _client(self):
        if self.client is None:
            import chromadb
            from chromadb.config import Settings
            self.client = chromadb.PersistentClient(
                path=str(self.root), settings=Settings(anonymized_telemetry=False))
        return self.client

    def _collection(self, snapshot: list[dict], create=False):
        key = identity(snapshot)
        name = 'course_' + key[:32]
        if create:
            return self._client().get_or_create_collection(name, embedding_function=None,
                                                          metadata={'snapshot': key, 'complete': False})
        try:
            collection = self._client().get_collection(name, embedding_function=None)
        except Exception:
            raise AgentError('index_not_ready') from None
        if (not collection.metadata.get('complete') or collection.metadata.get('snapshot') != key
                or collection.metadata.get('embedding_revision') != MODEL_REVISION):
            raise AgentError('index_not_ready')
        return collection

    def prepare(self, snapshot: list[dict], progress=None) -> dict:
        """仅在图准备节点显式调用；部分索引不发布为可检索证据。"""
        with self.lock:
            self.catalogue.ensure(snapshot)
            collection = self._collection(snapshot, create=True)
            if (collection.metadata.get('complete') and
                    collection.metadata.get('embedding_revision') == MODEL_REVISION):
                return {'chunks': collection.count(), 'snapshot': identity(snapshot)}
            total = 0
            for source_index, source in enumerate(snapshot):
                fragments = self.embedding.fragments(self.catalogue.read(source))
                # 本机推理分批只控制工作集，不删片段或压缩课程知识。
                for start in range(0, len(fragments), 16):
                    page = fragments[start:start + 16]
                    ids = [identity([source['id'], source['revision'], item['start'], item['end']]) for item in page]
                    documents = [item['text'] for item in page]
                    metadata = [{'source_id': source['id'], 'revision': source['revision'],
                                 'start': item['start'], 'end': item['end'],
                                 'line_start': item['line_start'], 'title': source['title']} for item in page]
                    collection.upsert(ids=ids, documents=documents,
                                      embeddings=self.embedding.documents(documents), metadatas=metadata)
                    total += len(page)
                if progress:
                    progress(source_index + 1, len(snapshot))
            self.catalogue.ensure(snapshot)
            if collection.count() != total:
                raise AgentError('source_coverage')
            collection.modify(metadata={'snapshot': identity(snapshot), 'complete': True,
                                        'embedding_revision': MODEL_REVISION})
            return {'chunks': total, 'snapshot': identity(snapshot)}

    def search(self, snapshot: list[dict], query: str, source_ids: list[str], count: int = 6) -> list[dict]:
        if not isinstance(query, str) or not query.strip() or type(count) is not int or count <= 0:
            raise AgentError('invalid_input')
        self.catalogue.ensure(snapshot)
        permitted = {item['id']: item['revision'] for item in snapshot}
        if not source_ids or set(source_ids) - permitted.keys():
            raise AgentError('source_denied')
        with self.lock:
            collection = self._collection(snapshot)
            records = collection.get(where={'source_id': {'$in': source_ids}}, include=['documents', 'metadatas'])
            if not records['ids']:
                return []
            rows = {identifier: {'id': identifier, 'text': body, **meta}
                    for identifier, body, meta in zip(records['ids'], records['documents'], records['metadatas'])}
            if any(item['revision'] != permitted[item['source_id']] for item in rows.values()):
                raise AgentError('source_changed')
            sizes = [len(keywords(item['text'])) for item in rows.values()]
            mean = sum(sizes) / max(1, len(sizes))
            query_terms = set(keywords(query))
            frequencies = [Counter(keywords(item['text'])) for item in rows.values()]
            document_frequency = Counter(term for terms in frequencies for term in query_terms if term in terms)
            lexical = {}
            for (identifier, _), terms, length in zip(rows.items(), frequencies, sizes):
                lexical[identifier] = sum(
                    math.log(1 + (len(rows) - document_frequency[term] + .5) / (document_frequency[term] + .5))
                    * terms[term] * 2.2 / (terms[term] + 1.2 * (.25 + .75 * length / max(1, mean)))
                    for term in query_terms if terms[term])
            dense = collection.query(query_embeddings=[self.embedding.query(query)],
                                     n_results=min(max(count * 3, count), collection.count()),
                                     where={'source_id': {'$in': source_ids}}, include=['distances'])
            score = Counter()
            for ranking in (dense['ids'][0], sorted((key for key in rows if lexical[key] > 0),
                                                    key=lambda key: lexical[key], reverse=True)):
                for rank, identifier in enumerate(ranking):
                    if identifier in rows:
                        score[identifier] += 1 / (60 + rank + 1)
            result = [{**rows[key], 'fusion_score': value, 'keyword_score': lexical[key]}
                      for key, value in score.most_common(count)]
            self.catalogue.ensure(snapshot)
            return result

    def _memory_collection(self):
        collection = self._client().get_or_create_collection('project_learning_memory', embedding_function=None,
            metadata={'embedding_revision': MODEL_REVISION})
        if collection.metadata.get('embedding_revision') != MODEL_REVISION:
            raise AgentError('embedding_revision')
        return collection

    def memory_upsert(self, record):
        with self.lock:
            collection = self._memory_collection()
            fragments = self.embedding.fragments(record['body'])
            if not fragments:
                raise AgentError('memory_index_failed')
            collection.delete(where={'memory_id': record['id']})
            for start in range(0, len(fragments), 16):
                page = fragments[start:start + 16]
                documents = [row['text'] for row in page]
                collection.upsert(ids=[identity([record['id'], record['revision'], row['start'], row['end']]) for row in page],
                    documents=documents, embeddings=self.embedding.documents(documents),
                    metadatas=[{'memory_id': record['id'], 'revision': record['revision'],
                                'start': row['start'], 'end': row['end']} for row in page])
            saved = collection.get(where={'memory_id': record['id']})
            if len(saved['ids']) != len(fragments):
                raise AgentError('memory_index_failed')

    def memory_delete(self, identifier):
        with self.lock:
            self._memory_collection().delete(where={'memory_id': identifier})

    def memory_search(self, query, count=24, *, allowed=None):
        with self.lock:
            collection = self._memory_collection()
            if collection.count() == 0 or allowed == []:
                return []
            result = collection.query(query_embeddings=[self.embedding.query(query)],
                **({'where': {'memory_id': {'$in': allowed}}} if allowed is not None else {}),
                n_results=min(count, collection.count()), include=['metadatas', 'distances'])
            return result['metadatas'][0]
