"""索引协调及真实Chroma临时库回归，使用确定性Embedding，不联网。"""

import importlib.util
import json
import logging
import sys
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.chat_result_snapshot import ChatKnowledgeError, read_result_snapshot


def load_index_modules():
    """隔离项目日志初始化，避免测试创建真实应用日志或配置。"""
    # 先完成依赖导入；patch.dict退出会移除块内新导入模块，不能让同名异常来自两份模块。
    import chromadb
    with patch.dict(sys.modules, {"app.utils.logger": SimpleNamespace(get_logger=logging.getLogger)}):
        from app.services import vector_store, chat_index_service
    return vector_store, chat_index_service


def test_requests_coalesce_latest_wins_and_failed_target_requires_retry():
    _, module = load_index_modules()
    tasks = []
    current = {"token": "v1:a"}
    writes = []
    ready = set()

    def reader(task_id):
        token = current["token"]
        def ensure():
            if current["token"] != token:
                raise ChatKnowledgeError()
        return SimpleNamespace(task_id=task_id, knowledge_token=token, ensure_current=ensure)

    def index(task_id, snapshot):
        writes.append(snapshot.knowledge_token)
        if snapshot.knowledge_token == "v1:a":
            current["token"] = "v1:b"
            service.request(task_id)
            service.request(task_id)
        else:
            ready.add(snapshot.knowledge_token)

    store = SimpleNamespace(index_state=lambda _, snap: "indexed" if snap.knowledge_token in ready else "idle",
                            index_task=index)
    service = module.ChatIndexService(reader, lambda: store, lambda fn, *args: tasks.append((fn, args)))
    for _ in range(5):
        assert service.request("synthetic")["status"] == "indexing"
    assert len(tasks) == 1
    tasks[0][0](*tasks[0][1])
    assert writes == ["v1:a", "v1:b"]
    assert service.status("synthetic")["status"] == "indexed"
    assert not service._scheduled
    current["token"] = "v1:failure"
    store.index_task = lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("合成写入失败"))
    service.request("synthetic")
    tasks[-1][0](*tasks[-1][1])
    count = len(tasks)
    assert service.status("synthetic")["status"] == "failed"
    assert service.request("synthetic")["status"] == "failed"
    assert len(tasks) == count
    assert service.request("synthetic", retry=True)["status"] == "indexing"
    assert len(tasks) == count + 1


def test_submission_failure_and_status_failure_cannot_be_success():
    _, module = load_index_modules()
    snapshot = SimpleNamespace(task_id="synthetic", knowledge_token="v1:a", ensure_current=lambda: None)
    store = SimpleNamespace(index_state=lambda *_: "idle")
    def fail(*_):
        raise RuntimeError("合成提交失败")
    service = module.ChatIndexService(lambda _: snapshot, lambda: store, fail)
    assert service.request("synthetic")["status"] == "failed"
    assert not service._scheduled
    broken = module.ChatIndexService(lambda _: snapshot, fail, fail)
    assert broken.status("synthetic")["status"] == "failed"


def test_late_request_cannot_overwrite_newer_pending_target():
    _, module = load_index_modules()
    target = {"value": "v1:old"}
    scheduled = []
    def reader(task_id):
        token = target["value"]
        def ensure():
            if target["value"] != token:
                raise ChatKnowledgeError()
        return SimpleNamespace(task_id=task_id, knowledge_token=token, ensure_current=ensure)
    def state(task_id, snapshot):
        if snapshot.knowledge_token == "v1:old":
            target["value"] = "v1:new"
            service.request(task_id)
        return "idle"
    service = module.ChatIndexService(reader, lambda: SimpleNamespace(index_state=state),
                                      lambda fn, *args: scheduled.append((fn, args)))
    assert service.request("synthetic")["status"] == "stale"
    assert service._jobs["synthetic"]["token"] == "v1:new"
    assert len(scheduled) == 1


def test_concurrent_manual_and_automatic_requests_create_only_one_build():
    _, module = load_index_modules()
    entered, release = threading.Event(), threading.Event()
    built = []
    futures = []
    snapshot = SimpleNamespace(task_id="synthetic", knowledge_token="v1:one", ensure_current=lambda: None)
    def index(task_id, snapshot):
        built.append(task_id)
        entered.set()
        assert release.wait(3)
    store = SimpleNamespace(index_state=lambda *_: "indexed" if release.is_set() else "idle", index_task=index)
    # 此池只属于本测试；生产仍复用task_queue的原单线程索引池。
    with ThreadPoolExecutor(max_workers=1) as pool:
        def submit(fn, *args):
            future = pool.submit(fn, *args)
            futures.append(future)
            return future
        service = module.ChatIndexService(lambda _: snapshot, lambda: store, submit)
        try:
            service.request("synthetic")
            assert entered.wait(1)
            threads = [threading.Thread(target=lambda: service.request("synthetic", retry=True)) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(2)
            assert not any(thread.is_alive() for thread in threads)
            assert len(futures) == 1
        finally:
            release.set()
        for future in futures:
            future.result(timeout=3)
    assert built == ["synthetic"]
    assert service.status("synthetic")["status"] == "indexed"


@pytest.fixture
def real_store(tmp_path):
    vector, _ = load_index_modules()
    import chromadb
    from chromadb.config import Settings
    class SyntheticEmbedding:
        def __call__(self, input):
            return [[float(len(text) % 7 + 1), 1., 2.] for text in input]
        def name(self):
            return "synthetic-offline"
        def get_config(self):
            return {}
        def embed_query(self, input):
            return self(input)
    client = chromadb.PersistentClient(path=str(tmp_path / "db"),
                                       settings=Settings(anonymized_telemetry=False))
    embedding = SyntheticEmbedding()
    store = vector.VectorStoreManager(client=client, embedding_function=embedding)
    directory = tmp_path / "results"
    directory.mkdir()
    def save(**changes):
        data = {"markdown": "## 合成标题\n" + "这里是合成内容，供离线验证。" * 12,
                "transcript": {"segments": [{"start": 0, "end": 5, "text": "合成转录"}]},
                "audio_meta": {"title": "合成元信息"}}
        data.update(changes)
        (directory / "synthetic-task.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return read_result_snapshot("synthetic-task", directory, lambda _: None)
    return store, save, client, embedding


def test_native_chroma_complete_marker_roundtrip_restart_and_old_revision(real_store):
    store, save, client, embedding = real_store
    snapshot = save()
    assert store.index_state(snapshot.task_id, snapshot) == "idle"
    store.index_task(snapshot.task_id, snapshot)
    assert store.is_indexed(snapshot.task_id, snapshot)
    assert len(store.query(snapshot.task_id, "合成问题", snapshot=snapshot)) == 3
    vector, _ = load_index_modules()
    restarted = vector.VectorStoreManager(client=client, embedding_function=embedding)
    assert restarted.index_state(snapshot.task_id, snapshot) == "indexed"
    newer = save(result_revision=2)
    assert restarted.index_state(snapshot.task_id, newer) == "stale"
    with pytest.raises(ChatKnowledgeError):
        restarted.query(snapshot.task_id, "合成问题", snapshot=newer)


def test_native_chroma_legacy_incomplete_count_mismatch_and_metadata_only(real_store):
    store, save, client, embedding = real_store
    snapshot = save()
    old = client.create_collection(name=snapshot.task_id, embedding_function=embedding)
    old.add(ids=["legacy"], documents=["旧集合"], metadatas=[{"source_type": "meta"}])
    assert not store.is_indexed(snapshot.task_id, snapshot)
    store.index_task(snapshot.task_id, snapshot)
    collection = store._collection(snapshot.task_id)
    metadata = dict(collection.metadata)
    collection.modify(metadata={**metadata, "complete": False})
    assert not store.is_indexed(snapshot.task_id, snapshot)
    collection.modify(metadata={**metadata, "expected_chunks": 100})
    assert not store.is_indexed(snapshot.task_id, snapshot)
    metadata_only = save(markdown="", transcript={}, audio_meta={"title": "只有元信息也可索引"})
    store.index_task(snapshot.task_id, metadata_only)
    assert store.is_indexed(snapshot.task_id, metadata_only)
    empty = save(markdown="", transcript={}, audio_meta={})
    with pytest.raises(ChatKnowledgeError):
        store.index_task(snapshot.task_id, empty)


def test_coordinator_never_reports_missing_or_empty_results_complete(real_store, tmp_path):
    store, save, _, _ = real_store
    _, module = load_index_modules()
    def missing(task_id):
        return read_result_snapshot(task_id, tmp_path / "missing", lambda _: None)
    factory = SimpleNamespace(calls=0)
    def forbidden_store():
        factory.calls += 1
        raise AssertionError("缺结果时不应创建向量客户端")
    service = module.ChatIndexService(missing, forbidden_store)
    assert service.status("synthetic-task")["status"] == "unavailable"
    assert service.request("synthetic-task")["indexed"] is False
    assert factory.calls == 0
    empty = save(markdown="", transcript={}, audio_meta={})
    jobs = []
    service = module.ChatIndexService(lambda _: empty, lambda: store,
                                      lambda fn, *args: jobs.append((fn, args)))
    assert service.request(empty.task_id)["status"] == "indexing"
    jobs[0][0](*jobs[0][1])
    assert service.status(empty.task_id)["status"] == "failed"
    assert service.status(empty.task_id)["indexed"] is False


@pytest.mark.parametrize("failure", ["add", "count", "modify", "version", "delete"])
def test_partial_write_publish_and_delete_errors_do_not_mark_complete(real_store, monkeypatch, failure):
    store, save, _, _ = real_store
    snapshot = save()
    collection = SimpleNamespace(metadata={}, count=lambda: 0)
    collection.add = lambda **_: None
    collection.modify = lambda **_: None
    published = []
    def fail(**_):
        raise RuntimeError("合成写入失败")
    if failure == "add":
        collection.add = fail
    if failure in ("modify", "version"):
        collection.count = lambda: 3
    if failure == "modify":
        collection.modify = fail
    else:
        collection.modify = lambda **kwargs: published.append(kwargs)
    if failure == "version":
        collection.add = lambda **_: save(result_revision=2)
    if failure == "delete":
        monkeypatch.setattr(store, "_delete", lambda _: fail())
    else:
        monkeypatch.setattr(store, "_delete", lambda _: None)
    monkeypatch.setattr(store._client, "create_collection", lambda **_: collection)
    with pytest.raises((RuntimeError, ChatKnowledgeError)):
        store.index_task(snapshot.task_id, snapshot)
    assert not published
    assert store.index_state(snapshot.task_id, snapshot) != "indexing"


def test_same_task_guard_shared_across_managers_and_released_after_error(real_store):
    store, save, client, embedding = real_store
    vector, _ = load_index_modules()
    snapshot = save()
    entered, release = threading.Event(), threading.Event()
    def hold():
        with vector._task_guard(snapshot.task_id):
            entered.set()
            release.wait(3)
    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert entered.wait(1)
        other = vector.VectorStoreManager(client, embedding)
        assert other.index_state(snapshot.task_id, snapshot) == "indexing"
        with pytest.raises(ChatKnowledgeError):
            other.query(snapshot.task_id, "合成问题", snapshot=snapshot)
    finally:
        release.set()
        thread.join(3)
    assert store.index_state(snapshot.task_id, snapshot) == "idle"


def test_native_chroma_completion_survives_new_python_process(real_store, tmp_path):
    store, save, client, _ = real_store
    snapshot = save()
    store.index_task(snapshot.task_id, snapshot)
    # 子进程只读取此临时库；禁用默认Embedding，不调用模型或项目初始化。
    script = '''import json, sys
import chromadb
from chromadb.config import Settings
client = chromadb.PersistentClient(path=sys.argv[1], settings=Settings(anonymized_telemetry=False))
collection = client.get_collection(name="synthetic-task", embedding_function=None)
metadata = collection.metadata
print(json.dumps({"complete": metadata.get("complete"), "matches": metadata.get("knowledge_token") == sys.argv[2],
                  "count": collection.count(), "expected": metadata.get("expected_chunks")}))
'''
    process = subprocess.run([sys.executable, "-X", "utf8", "-c", script,
        client.get_settings().persist_directory, snapshot.knowledge_token], cwd=tmp_path,
        env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "HF_HUB_OFFLINE": "1",
             "ANONYMIZED_TELEMETRY": "False"}, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert process.returncode == 0
    assert json.loads(process.stdout.strip()) == {"complete": True, "matches": True, "count": 3, "expected": 3}


def test_trash_cleanup_deletes_only_one_index_and_keeps_other_jobs():
    _, module = load_index_modules()
    deleted = []
    store = SimpleNamespace(delete_index=lambda task_id: deleted.append(task_id))
    service = module.ChatIndexService(store_factory=lambda: store)
    service._jobs = {"a": {"token": "one", "state": "indexed"}, "b": {"token": "two", "state": "indexed"}}
    service.forget_for_trash("a")
    assert deleted == ["a"]
    assert service._jobs["a"]["state"] == "unavailable"
    assert service._jobs["b"] == {"token": "two", "state": "indexed"}


def test_trash_empty_index_does_not_initialize_embedding_or_database(tmp_path, monkeypatch):
    vector, module = load_index_modules()
    monkeypatch.setattr(vector, "VECTOR_DB_DIR", str(tmp_path / "absent-index"))
    service = module.ChatIndexService()
    with patch.object(vector.VectorStoreManager, "__init__", side_effect=AssertionError("空索引不应初始化客户端")):
        service.forget_for_trash("a")
    assert not (tmp_path / "absent-index").exists()


def test_repository_cleanup_uses_new_root_not_legacy_vector_directory(tmp_path, monkeypatch):
    vector, module = load_index_modules()
    from bilinote_runtime.note_repository import binding
    legacy = tmp_path / 'legacy-vector'
    legacy.mkdir()
    (legacy / 'unknown-file').write_bytes(b'synthetic-legacy-do-not-touch')
    monkeypatch.setattr(vector, 'VECTOR_DB_DIR', str(legacy))
    monkeypatch.setattr(binding, 'storage_enabled', lambda: True)
    runtime = SimpleNamespace(repository=SimpleNamespace(root=tmp_path / 'new-repository'))
    service = module.ChatIndexService()
    with patch.dict(sys.modules, {'app.services.note_repository': SimpleNamespace(get_runtime=lambda **_: runtime)}), \
         patch.object(vector.VectorStoreManager, '__init__', side_effect=AssertionError('新索引为空不得初始化客户端或旧索引')):
        service.forget_for_trash('synthetic-note')
    assert (legacy / 'unknown-file').read_bytes() == b'synthetic-legacy-do-not-touch'
    assert not runtime.repository.root.exists()
