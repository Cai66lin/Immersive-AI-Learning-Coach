"""回收站测试只装载纯服务包，不执行真实应用初始化。"""
import importlib.util
import sys
import types
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
ROOT = BACKEND.parent
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
for name, folder in (("app", BACKEND / "app"), ("app.services", BACKEND / "app/services")):
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.__path__ = [str(folder)]
        sys.modules[name] = module


def inventory_module():
    name = "isolated_task_storage_inventory"
    spec = importlib.util.spec_from_file_location(
        name, BACKEND / "app/services/task_trash/inventory.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sample(task_id="note-a", status="SUCCESS"):
    return {
        "operation_id": "archive-" + task_id,
        "task": {"id": task_id, "generation": 1, "status": status,
                 "markdown": [{"ver_id": "v1", "content": "旧版内容"},
                              {"ver_id": "v2", "content": "新版内容"}],
                 "audioMeta": {"title": "合成笔记", "video_id": "BVsynthetic_p1"},
                 "formData": {"video_url": "https://example.test/video"}},
        "context": {"group_id": "group-a", "assignment": "group-a",
                    "group": {"id": "group-a", "kind": "manual", "name": "合成分组"},
                    "order": [task_id, "note-b"], "was_current": True},
        "reading": [{"key": '["' + task_id + '","markdown","v1"]',
                     "value": {"schema": 1, "ratio": 0.4}}],
        "chat": {"messages": [{"role": "user", "content": "合成提问"}], "draft": "未发送草稿"},
        "references": {"complete": True, "revision": "synthetic-1",
                       "tasks": [{"id": task_id, "images": [], "video_ids": ["BVsynthetic_p1"]}]},
    }


def references(tasks=()):
    return {"complete": True, "revision": "synthetic-current", "tasks": list(tasks)}


if __name__ == "__main__":
    # 旧兼容测试也显式隔离：不执行app初始化、不搜索.env、不连接网络。
    import os
    import socket
    import logging
    import tempfile
    from unittest.mock import patch
    import dotenv
    import pytest
    paths = [str(BACKEND / "tests" / name) for name in sys.argv[1:]]
    if any(not Path(name).name.startswith("test_") or not Path(name).is_file() for name in paths):
        raise SystemExit("只允许明确列出的既有测试文件")
    # Chroma的原生句柄可能保持到解释器退出；只允许保留此自建临时目录，父进程退出后再清理。
    with tempfile.TemporaryDirectory(prefix="compat-", dir=os.environ["TEMP"], ignore_cleanup_errors=True) as temporary:
        old = Path.cwd()
        attempts = []
        self_pipes = []
        original_connect = socket.socket.connect
        def forbidden(*args, **kwargs):
            caller = sys._getframe(1)
            # Windows的asyncio自唤醒管道由标准库socketpair建立本机成对连接，不是HTTP或模型请求。
            if caller.f_code.co_filename == socket.__file__ and caller.f_code.co_name == "socketpair":
                address = args[1] if len(args) > 1 else None
                if isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
                    self_pipes.append(True)
                    return original_connect(*args, **kwargs)
            attempts.append(True)
            raise AssertionError("隔离回归禁止真实网络连接")
        try:
            os.chdir(temporary)
            with patch.object(dotenv, "load_dotenv", return_value=False), \
                 patch.object(socket.socket, "connect", forbidden), \
                 patch.dict(os.environ, {"BILINOTE_PROFILE": "production", "DATABASE_URL": "sqlite:///synthetic.sqlite3",
                     "NOTE_OUTPUT_DIR": str(Path(temporary) / "note_results"), "VECTOR_DB_DIR": str(Path(temporary) / "vector_db"),
                     "HF_HUB_OFFLINE": "1", "ANONYMIZED_TELEMETRY": "False", "LANGSMITH_TRACING": "false"}):
                result = pytest.main([*paths, "--basetemp", str(Path(temporary) / "pytest"), "-q", "-p", "no:cacheprovider"])
            print("隔离网络连接尝试：" + str(len(attempts)))
            print("标准库本机自唤醒管道：" + str(len(self_pipes)))
        finally:
            logging.shutdown()
            if "app.db.engine" in sys.modules:
                sys.modules["app.db.engine"].engine.dispose()
            os.chdir(old)
    raise SystemExit(result or int(bool(attempts)))
