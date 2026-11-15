"""问答索引入口与生成提交顺序回归；仅执行真实函数及合成替身。"""

import ast
import threading
import importlib.util
import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_function(relative, name, namespace):
    """跳过有副作用的模块初始化，保留待测函数的实际函数体。"""
    path = ROOT / relative
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    nodes = list(tree.body)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            nodes.extend(node.body)
    function = next(node for node in nodes if isinstance(node, ast.FunctionDef) and node.name == name)
    function.decorator_list = []
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


def test_auto_index_is_dispatched_after_generation_commit():
    """索引接纳前必须已登记本代成功，而不只是写了SUCCESS状态文件。"""
    events = []
    state = {"value": "running"}
    logger = Mock()
    signal = type("SyntheticSignal", (Exception,), {})
    queue = SimpleNamespace(control_checkpoint=lambda *_: None, is_current=lambda *_: True)
    index = lambda *_: events.append(("index", state["value"]))
    note_namespace = {
        "DownloadQuality": object, "task_queue": queue, "logger": logger,
        "NoteGenerator": lambda: SimpleNamespace(generate=lambda **_: SimpleNamespace(
            markdown="合成笔记", generation=1, completion={})),
        "save_note_to_file": lambda *_: True,
        "update_status": lambda *_: events.append(("status_file", state["value"])),
        "TaskStatus": SimpleNamespace(SUCCESS="SUCCESS", FAILED="FAILED"),
        "_enqueue_index": index,
        "MediaEnvironmentError": signal, "TaskControlSignal": signal, "CheckpointInvalid": signal,
    }
    generate = load_function("app/routers/note.py", "_run_note_task_once", note_namespace)

    def run(_job):
        ok, error = generate("synthetic-task", "synthetic-video", "bilibili", "fast",
                             False, False, "synthetic-model", "synthetic-provider", [],
                             "详细", "", False, 0, [])
        return {"state": "succeeded" if ok else "failed", "message": error or ""}

    def finish(_job_id, value, *_args):
        state["value"] = value
        events.append(("commit", value))

    runtime_namespace = {
        "context": SimpleNamespace(), "logger": logger,
        "TaskPaused": signal, "TaskCancelled": signal, "TaskInterrupted": signal,
        "MediaEnvironmentError": signal,
    }
    execute = load_function("app/services/queue_runtime.py", "_execute_leased", runtime_namespace)
    runtime = SimpleNamespace(
        repository=SimpleNamespace(is_current=lambda *_: True, finish=finish),
        handlers={"generate": run}, _condition=threading.Condition(), _active=1,
        _notification_revision=0, _stopped=False, on_success=index,
    )
    with patch.dict("sys.modules", {"app.services.task_queue": queue}):
        execute(runtime, {"id": 1, "task_id": "synthetic-task", "generation": 1, "kind": "generate"})
    assert ("commit", "succeeded") in events
    assert ("index", "succeeded") in events, "自动索引在生成成功提交前已被调度"


@pytest.mark.parametrize("outcome,current,notify_error,expected", [
    ("succeeded", True, False, 1), ("succeeded", False, False, 0),
    ("failed", True, False, 0), ("cancelled", True, False, 0),
    ("succeeded", True, True, 1),
    ("succeeded", RuntimeError("合成提交后身份校验失败"), False, 0),
])
def test_success_notification_never_changes_committed_outcome(outcome, current, notify_error, expected):
    signal = type("SyntheticSignal", (Exception,), {})
    callback = Mock(side_effect=RuntimeError("合成通知失败") if notify_error else None)
    finish = Mock()
    queue = SimpleNamespace(control_checkpoint=lambda *_: None)
    namespace = {"context": SimpleNamespace(), "logger": Mock(), "TaskPaused": signal,
                 "TaskCancelled": signal, "TaskInterrupted": signal, "MediaEnvironmentError": signal}
    execute = load_function("app/services/queue_runtime.py", "_execute_leased", namespace)
    # 第一次判断允许执行，第二次模拟提交后代次被替换或取消。
    validity = iter([True, current])
    def is_current(*_):
        value = next(validity)
        if isinstance(value, Exception):
            raise value
        return value
    runtime = SimpleNamespace(repository=SimpleNamespace(is_current=is_current, finish=finish),
        handlers={"generate": lambda _: {"state": outcome}}, on_success=callback,
        _condition=threading.Condition(), _active=1, _notification_revision=0, _stopped=False)
    with patch.dict("sys.modules", {"app.services.task_queue": queue}):
        execute(runtime, {"id": 1, "task_id": "synthetic", "generation": 1, "kind": "generate"})
    assert callback.call_count == expected
    finish.assert_called_once_with(1, outcome, "", None)


def test_queue_success_adapter_uses_shared_index_entry_only_for_current_success():
    request = Mock()
    state = {"generation": 1, "state": "succeeded", "cancelled": False}
    namespace = {"task_snapshot": lambda _: state,
                 "get_repository": lambda: SimpleNamespace(note_repository=None)}
    adapter = load_function("app/services/task_queue.py", "_after_generation_success", namespace)
    with patch.dict("sys.modules", {"app.services.chat_index_service": SimpleNamespace(
            get_chat_index_service=lambda: SimpleNamespace(request=request))}):
        job = {"task_id": "synthetic", "generation": 1, "kind": "generate"}
        adapter(job)
        for changed in ({"generation": 2}, {"state": "running"}, {"cancelled": True}):
            previous = dict(state)
            state.update(changed)
            adapter(job)
            state.clear()
            state.update(previous)
        adapter({**job, "kind": "repair"})
    request.assert_called_once_with("synthetic")


def isolated_router(service, model):
    path = ROOT / "app/routers/chat.py"
    spec = importlib.util.spec_from_file_location("isolated_chat_routes", path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", {"app.services.chat_service": SimpleNamespace(chat=model),
            "app.utils.logger": SimpleNamespace(get_logger=logging.getLogger)}):
        spec.loader.exec_module(module)
    module.get_chat_index_service = lambda: service
    return module


def test_routes_share_coordinator_and_do_not_accept_memory_only_completion():
    service = SimpleNamespace(request=Mock(return_value={"status": "indexing", "indexed": False,
                                                        "knowledge_token": "v1:synthetic"}),
                              status=Mock(return_value={"status": "stale", "indexed": False,
                                                       "knowledge_token": "v1:synthetic"}))
    router = isolated_router(service, Mock())
    assert json.loads(router.index_task(router.IndexRequest(task_id="synthetic", retry=True)).body)["data"]["status"] == "indexing"
    service.request.assert_called_once_with("synthetic", retry=True)
    assert json.loads(router.chat_status("synthetic").body)["data"]["status"] == "stale"
    service.status.assert_called_once_with("synthetic")


def test_route_without_token_rejected_and_errors_do_not_disclose_original():
    model = Mock(side_effect=RuntimeError("合成私有路径或参数，不得回传"))
    router = isolated_router(SimpleNamespace(), model)
    data = dict(task_id="synthetic", question="合成问题", provider_id="synthetic", model_name="synthetic")
    response = json.loads(router.ask_question(router.AskRequest(**data)).body)
    assert response["code"] == 409
    model.assert_not_called()
    response = json.loads(router.ask_question(router.AskRequest(**data, knowledge_token="v1:synthetic")).body)
    assert response["code"] != 0
    assert "合成私有" not in json.dumps(response, ensure_ascii=False)


def test_existing_submit_index_pool_stays_globally_serial():
    """执行实际submit_index，测试自有线程池不占用生产全局池。"""
    namespace = {"_index_pool": None, "_lock": threading.RLock(), "ThreadPoolExecutor": ThreadPoolExecutor,
                 "Future": Future, "_execute_index": lambda fn, args, kwargs: fn(*args, **kwargs)}
    submit = load_function("app/services/task_queue.py", "submit_index", namespace)
    entered, release = threading.Event(), threading.Event()
    active = {"value": 0, "peak": 0}
    lock = threading.Lock()
    def work(wait=False):
        with lock:
            active["value"] += 1
            active["peak"] = max(active["peak"], active["value"])
        try:
            if wait:
                entered.set()
                assert release.wait(2)
        finally:
            with lock:
                active["value"] -= 1
    try:
        first = submit(work, True)
        assert entered.wait(1)
        second = submit(work)
        assert not second.running()
        release.set()
        first.result(timeout=3)
        second.result(timeout=3)
        assert active["peak"] == 1
    finally:
        release.set()
        if namespace["_index_pool"] is not None:
            namespace["_index_pool"].shutdown(wait=True)
