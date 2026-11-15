"""统一笔记仓库仅使用明确注入的临时根，不初始化应用或加载配置。"""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bilinote_runtime.note_repository import NoteRepository, RepositoryError


class RepositoryCase(unittest.TestCase):
    def setUp(self):
        root = os.environ.get("NOTE_REPOSITORY_TEST_ROOT")
        if not root:
            raise RuntimeError("必须显式指定本批合成测试根")
        self.test_root = Path(root).resolve()
        self.test_root.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="synthetic-", dir=self.test_root)
        self.root = Path(self.temporary.name)
        self.network = patch("socket.socket.connect", side_effect=AssertionError("合成验收禁止联网"))
        self.network.start()
        self.repository = NoteRepository(self.root, free_bytes=lambda: 20 * 1024 ** 3)

    def tearDown(self):
        self.network.stop()
        self.root.resolve().relative_to(self.test_root)
        if self.root.is_symlink() or self.root.resolve() == self.test_root:
            raise RuntimeError("拒绝清理不安全测试路径")
        self.temporary.cleanup()

    def note_run(self, name="note-1", run_id="run-1"):
        self.repository.create_note(note_id=name)
        return self.repository.start_run(name, {"model_name": "synthetic"}, run_id=run_id)

    def resource(self, data=b"synthetic-resource"):
        return self.repository.resources.put(io.BytesIO(data))

    def publish(self, run_id="run-1", text="合成正文", resources=()):
        return self.repository.publish(run_id, {"markdown": text}, resources=resources)


__all__ = ["RepositoryCase", "RepositoryError"]


def run_legacy_regressions(names, *, real_application=False):
    """仅明确模块的既有回归：在任何app导入前隔离配置、数据库、目录和网络。"""
    import builtins
    import io as file_io
    import sqlite3
    import socket
    import inspect
    import sys
    import types
    from contextlib import ExitStack
    source = Path(__file__).resolve().parents[1]
    batch = Path(os.environ["NOTE_REPOSITORY_TEST_ROOT"]).resolve()
    batch.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="existing-isolated-", dir=batch))
    def package(name, path):
        value = types.ModuleType(name)
        value.__path__ = [str(path)]
        return value
    originals = {"open": builtins.open, "io_open": file_io.open, "sqlite": sqlite3.connect, "socket_connect": socket.socket.connect}
    def local_pipe_only(stream, address):
        caller = inspect.currentframe().f_back
        if caller.f_code is socket.socketpair.__code__ and isinstance(address, tuple) and address[0] in ("127.0.0.1", "::1"):
            return originals["socket_connect"](stream, address)
        raise AssertionError("既有回归禁止联网；仅标准库事件循环内部socketpair例外")
    def checked(file):
        if isinstance(file, (str, os.PathLike)):
            path = Path(file).absolute()
            if path.is_relative_to(root):
                return
            private = path.is_relative_to(source.parent / ".local-data") or path.is_relative_to(Path("D:/software/BiliNote"))
            if private or path.name == ".env" or path.suffix.lower() in (".db", ".sqlite", ".sqlite3", ".dpapi", ".pckl"):
                raise AssertionError("既有回归禁止读取真实配置或资料")
    def open_file(file, *args, **kwargs):
        checked(file)
        return originals["open"](file, *args, **kwargs)
    def io_open(file, *args, **kwargs):
        checked(file)
        return originals["io_open"](file, *args, **kwargs)
    def connect(database, *args, **kwargs):
        if str(database) != ":memory:" and not Path(database).absolute().is_relative_to(root):
            raise AssertionError("既有回归禁止连接真实数据库")
        return originals["sqlite"](database, *args, **kwargs)
    old_cwd = Path.cwd()
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"BILINOTE_PROFILE": "development", "BILINOTE_NOTE_STORAGE": "legacy",
            "NOTE_OUTPUT_DIR": str(root / "results"), "TEMP": str(root), "TMP": str(root),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}))
        if real_application and names not in (['test_project_application'], ['test_note_repository_application']):
            raise ValueError('真实主应用导入只允许独立的合成应用回归')
        packages = {} if real_application else {"app": package("app", source / "app")}
        if not real_application:
            for part in ("services", "models", "gpt", "utils"):
                packages["app." + part] = package("app." + part, source / "app" / part)
        stack.enter_context(patch.dict(sys.modules, packages))
        stack.enter_context(patch("socket.socket.connect", new=local_pipe_only))
        stack.enter_context(patch("builtins.open", side_effect=open_file))
        stack.enter_context(patch("io.open", side_effect=io_open))
        stack.enter_context(patch("sqlite3.connect", side_effect=connect))
        from bilinote_runtime import profile
        stack.enter_context(patch.object(profile, "PROJECT_ROOT", root))
        os.chdir(root)
        try:
            import pytest
            files = []
            for name in names:
                if not name.startswith("test_") or not name.replace("_", "").isalnum():
                    raise ValueError("仅允许明确测试模块")
                path = source / "tests" / (name + ".py")
                if not path.is_file():
                    raise ValueError("明确测试模块不存在")
                files.append(str(path))
            return pytest.main([*files, "--basetemp=" + str(root / "pytest"), "-p", "no:cacheprovider", "-o", "addopts=", "-q"])
        finally:
            os.chdir(old_cwd)
