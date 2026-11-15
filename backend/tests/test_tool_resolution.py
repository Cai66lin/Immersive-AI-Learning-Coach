"""媒体候选路径访问异常回归，不运行本机工具或改变系统环境。"""

import os
import logging
from pathlib import Path

import pytest

from app.services.media_health import MediaHealth, resolve_tools
from app.services import media_health as health_module


def make_tools(directory):
    directory.mkdir()
    suffix = ".exe" if os.name == "nt" else ""
    tools = {}
    for tool in ("ffmpeg", "ffprobe"):
        file = directory / f"{tool}{suffix}"
        file.touch()
        file.chmod(0o755)
        tools[tool] = str(file.resolve())
    return tools


def access_error(code):
    error = OSError(f"模拟 Windows 访问异常 {code}")
    error.winerror = code
    return error


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 的有序 PATH 扫描")
@pytest.mark.parametrize("error", [access_error(448), PermissionError("模拟无权限")])
def test_bad_path_entry_does_not_hide_later_tools(monkeypatch, tmp_path, caplog, error):
    blocked = tmp_path / "不可访问的联接"
    expected = make_tools(tmp_path / "真实工具")
    original = Path.is_file

    def is_file(file):
        if file.parent == blocked:
            raise error
        return original(file)

    monkeypatch.delenv("FFMPEG_BIN_PATH", raising=False)
    # 其他旧测试会替换全局日志模块，这里只注入本模块的标准日志入口。
    monkeypatch.setattr(health_module, "get_logger", logging.getLogger)
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(Path, "is_file", is_file)
    monkeypatch.setenv("PATH", os.pathsep.join((str(blocked), str(tmp_path / "真实工具"))))
    assert resolve_tools() == expected
    assert str(blocked) in caplog.text


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 的有序 PATH 扫描")
def test_failed_canonicalization_continues_to_next_directory(monkeypatch, tmp_path):
    first = tmp_path / "规范化失败"
    make_tools(first)
    expected = make_tools(tmp_path / "后续工具")
    original = Path.resolve

    def resolve(file, *args, **kwargs):
        if file.parent == first:
            raise access_error(448)
        return original(file, *args, **kwargs)

    monkeypatch.delenv("FFMPEG_BIN_PATH", raising=False)
    monkeypatch.setattr(Path, "resolve", resolve)
    assert resolve_tools(path=os.pathsep.join((str(first), str(tmp_path / "后续工具")))) == expected


@pytest.mark.parametrize("operation", ["is_dir", "is_file", "resolve"])
def test_bad_configured_directory_falls_back_to_path(monkeypatch, tmp_path, operation):
    configured = tmp_path / "显式目录"
    make_tools(configured)
    expected = make_tools(tmp_path / "备用目录")
    original = getattr(Path, operation)

    def probe(file, *args, **kwargs):
        if file == configured or file.parent == configured:
            raise access_error(448)
        return original(file, *args, **kwargs)

    monkeypatch.setenv("FFMPEG_BIN_PATH", str(configured))
    monkeypatch.setattr(Path, operation, probe)
    assert resolve_tools(path=str(tmp_path / "备用目录")) == expected


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 的有序 PATH 扫描")
def test_all_inaccessible_paths_report_health_error_without_executing(monkeypatch, tmp_path):
    monkeypatch.delenv("FFMPEG_BIN_PATH", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "不可访问"))
    monkeypatch.setattr(Path, "is_file", lambda file: (_ for _ in ()).throw(access_error(448)))
    calls = []
    health = MediaHealth(runner=lambda *args, **kwargs: calls.append(args))
    assert health.resolved_tools() == {"ffmpeg": None, "ffprobe": None}
    assert health.verify()["status"] == "error"
    assert calls == []


def test_configured_tools_keep_priority_and_do_not_mutate_path(monkeypatch, tmp_path):
    expected = make_tools(tmp_path / "显式目录")
    make_tools(tmp_path / "普通目录")
    inherited = str(tmp_path / "普通目录")
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(tmp_path / "显式目录"))
    monkeypatch.setenv("PATH", inherited)
    assert resolve_tools() == expected
    assert os.environ["PATH"] == inherited
