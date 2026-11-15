import json
import os
import re
import threading
import weakref
from contextlib import contextmanager

import chromadb
from chromadb.config import Settings

from app.utils.logger import get_logger
from app.services.runtime_activity import activity_guard
from app.services.chat_result_snapshot import ChatKnowledgeError, read_result_snapshot

logger = get_logger(__name__)

NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
VECTOR_DB_DIR = os.getenv("VECTOR_DB_DIR", "vector_db")

from bilinote_runtime.profile import is_desktop, is_project, runtime_component, runtime_paths
if is_desktop():
    # 同一默认嵌入器仅换缓存位置，不更换模型或检索算法。
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2
    ONNXMiniLM_L6_V2.DOWNLOAD_PATH = runtime_paths().path(
        'cache', 'chroma', 'onnx_models', ONNXMiniLM_L6_V2.MODEL_NAME) if is_project() else runtime_component('minilm')

_locks = weakref.WeakValueDictionary()
_locks_guard = threading.Lock()
_missing = tuple(error for error in (
    getattr(chromadb.errors, "NotFoundError", None),
    getattr(chromadb.errors, "InvalidCollectionException", None),
) if isinstance(error, type))


@contextmanager
def _task_guard(task_id):
    """所有管理器实例共用同任务保护；无活动引用时释放锁表条目。"""
    with _locks_guard:
        lock = _locks.get(task_id)
        if lock is None:
            lock = threading.RLock()
            _locks[task_id] = lock
    if not lock.acquire(blocking=False):
        raise ChatKnowledgeError("index_not_ready", "indexing")
    try:
        yield
    finally:
        lock.release()


def _chunk_markdown(markdown: str) -> list[dict]:
    """按 H2/H3 标题拆分 markdown 为语义块。"""
    sections = re.split(r'(?=^#{2,3}\s)', markdown, flags=re.MULTILINE)
    chunks = []
    for section in sections:
        section = section.strip()
        if not section or len(section) < 30:
            continue
        heading_match = re.match(r'^(#{2,3})\s+(.+)', section)
        title = heading_match.group(2).strip() if heading_match else "intro"
        chunks.append({
            "text": section,
            "metadata": {"source_type": "markdown", "section_title": title},
        })
    return chunks


def _chunk_transcript(segments: list[dict], window_size: int = 15, overlap: int = 3) -> list[dict]:
    """将转录 segments 按滑动窗口分组。"""
    if not segments:
        return []
    chunks = []
    step = max(window_size - overlap, 1)
    for i in range(0, len(segments), step):
        window = segments[i:i + window_size]
        if not window:
            break
        text = "\n".join(
            f"[{seg.get('start', 0):.0f}s] {seg.get('text', '')}" for seg in window
        )
        chunks.append({
            "text": text,
            "metadata": {
                "source_type": "transcript",
                "start_time": window[0].get("start", 0),
                "end_time": window[-1].get("end", 0),
            },
        })
    return chunks


def _build_meta_chunk(audio_meta: dict) -> list[dict]:
    """将视频元信息（标题、作者、描述、标签等）构建为可检索的 chunk。"""
    if not audio_meta:
        return []

    raw = audio_meta.get("raw_info", {}) or {}
    parts = []

    title = audio_meta.get("title") or raw.get("title", "")
    if title:
        parts.append(f"视频标题：{title}")

    uploader = raw.get("uploader", "")
    if uploader:
        parts.append(f"视频作者/UP主：{uploader}")

    desc = raw.get("description", "")
    if desc:
        parts.append(f"视频简介：{desc[:500]}")

    tags = raw.get("tags", [])
    if tags and isinstance(tags, list):
        parts.append(f"标签：{', '.join(str(t) for t in tags[:20])}")

    duration = audio_meta.get("duration", 0)
    if duration:
        m, s = divmod(int(duration), 60)
        parts.append(f"视频时长：{m}分{s}秒")

    platform = audio_meta.get("platform", "")
    if platform:
        parts.append(f"平台：{platform}")

    url = raw.get("webpage_url", "")
    if url:
        parts.append(f"链接：{url}")

    if not parts:
        return []

    return [{
        "text": "\n".join(parts),
        "metadata": {"source_type": "meta"},
    }]


class VectorStoreManager:
    """基于 ChromaDB 的笔记向量存储管理器。"""

    @activity_guard("向量客户端初始化")
    def __init__(self, client=None, embedding_function=None):
        self._embedding_function = embedding_function
        if client is None:
            directory = VECTOR_DB_DIR
            from bilinote_runtime.note_repository.binding import storage_enabled
            if storage_enabled():
                from app.services.note_repository import get_runtime
                from bilinote_runtime.note_repository.paths import safe_path
                directory = str(safe_path(get_runtime(required=True).repository.root, 'indexes', 'chat'))
            os.makedirs(directory, exist_ok=True)
            client = chromadb.PersistentClient(path=directory,
                settings=Settings(anonymized_telemetry=False))
        self._client = client

    def _collection(self, task_id):
        kwargs = {"embedding_function": self._embedding_function} if self._embedding_function is not None else {}
        return self._client.get_collection(name=self._collection_name(task_id), **kwargs)

    def _collection_name(self, task_id: str) -> str:
        """ChromaDB collection 名称：直接使用 task_id（UUID 格式合法）。"""
        return task_id

    @activity_guard("向量索引")
    def index_task(self, task_id: str, snapshot=None) -> None:
        """仅在全部块写入、数量与版本复核成功后发布持久完成标记。"""
        snapshot = snapshot or read_result_snapshot(task_id)
        if snapshot.task_id != task_id:
            raise ChatKnowledgeError()
        data = snapshot.data
        chunks = (_build_meta_chunk(data["audio_meta"]) + _chunk_markdown(data["markdown"])
                  + _chunk_transcript(data["transcript"]["segments"]))
        if not chunks:
            raise ChatKnowledgeError("index_failed", "failed")
        with _task_guard(task_id):
            snapshot.ensure_current()
            self._delete(task_id)
            metadata = {"hnsw:space": "cosine", "knowledge_schema": 1,
                        "knowledge_token": snapshot.knowledge_token,
                        "expected_chunks": len(chunks), "complete": False}
            kwargs = {"embedding_function": self._embedding_function} if self._embedding_function is not None else {}
            collection = self._client.create_collection(name=self._collection_name(task_id), metadata=metadata, **kwargs)
            collection.add(documents=[chunk["text"] for chunk in chunks],
                           metadatas=[chunk["metadata"] for chunk in chunks],
                           ids=[f"{task_id}_{i}" for i in range(len(chunks))])
            if collection.count() != len(chunks):
                raise ChatKnowledgeError("index_failed", "failed")
            snapshot.ensure_current()
            # 距离配置只在创建时设置；Chroma禁止modify再次携带hnsw:space。
            completed = {key: value for key, value in metadata.items() if key != "hnsw:space"}
            collection.modify(metadata={**completed, "complete": True})
        logger.info("向量索引完整写入，块数=%s", len(chunks))

    @staticmethod
    def _matches(collection, snapshot):
        meta = collection.metadata or {}
        expected = meta.get("expected_chunks")
        return (meta.get("knowledge_schema") == 1 and meta.get("complete") is True
                and meta.get("knowledge_token") == snapshot.knowledge_token
                and type(expected) is int and expected > 0 and collection.count() == expected)

    @activity_guard("持久索引状态检查")
    def index_state(self, task_id, snapshot):
        try:
            with _task_guard(task_id):
                try:
                    collection = self._collection(task_id)
                except _missing:
                    return "idle"
                return "indexed" if self._matches(collection, snapshot) else "stale"
        except ChatKnowledgeError as error:
            if error.status == "indexing":
                return "indexing"
            raise

    def _parse_results(self, results: dict) -> list[dict]:
        """将 ChromaDB query 结果转换为 chunk 列表。"""
        chunks = []
        if not results or not results.get("documents") or not results["documents"][0]:
            return chunks
        for i in range(len(results["documents"][0])):
            chunks.append({
                "text": results["documents"][0][i],
                "metadata": results["metadatas"][0][i] if results["metadatas"] else {},
                "distance": results["distances"][0][i] if results["distances"] else None,
            })
        return chunks

    @activity_guard("向量查询")
    def query(self, task_id: str, query_text: str, n_results: int = 6, snapshot=None) -> list[dict]:
        """
        按固定配额从各来源检索：meta 1 条、markdown 2 条、transcript 3 条，
        确保三种来源都被召回。
        """
        snapshot = snapshot or read_result_snapshot(task_id)
        with _task_guard(task_id):
            try:
                collection = self._collection(task_id)
            except _missing:
                raise ChatKnowledgeError("index_not_ready", "idle") from None
            if snapshot.task_id != task_id or not self._matches(collection, snapshot):
                raise ChatKnowledgeError()
            all_chunks = []
            # 保留原三来源配额；真实检索异常不能吞成成功的空列表。
            for source_type, quota in {"meta": 1, "markdown": 2, "transcript": 3}.items():
                results = collection.query(query_texts=[query_text], n_results=quota,
                                           where={"source_type": source_type})
                all_chunks.extend(self._parse_results(results))
            return all_chunks

    def _delete(self, task_id):
        try:
            self._client.delete_collection(self._collection_name(task_id))
        except _missing:
            pass

    @activity_guard("向量删除")
    def delete_index(self, task_id: str) -> None:
        """删除指定任务的向量索引。"""
        with _task_guard(task_id):
            self._delete(task_id)

    @activity_guard("持久索引状态检查")
    def is_indexed(self, task_id: str, snapshot=None) -> bool:
        """兼容入口仍须验证持久版本与完整性，不能仅凭集合非空。"""
        try:
            return self.index_state(task_id, snapshot or read_result_snapshot(task_id)) == "indexed"
        except ChatKnowledgeError:
            return False
