"""工具健康快照和故障代次的隔离回归，不运行本机 FFmpeg。"""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app.services.media_health import MediaEnvironmentError, MediaHealth


def make_health(runner):
    return MediaHealth(
        resolver=lambda: {"ffmpeg": "test-ffmpeg", "ffprobe": "test-ffprobe"},
        runner=runner,
    )


def test_snapshot_does_not_execute_and_verification_is_explicit():
    calls = []

    def runner(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, "版本", "")

    health = make_health(runner)
    for _ in range(100):
        assert health.snapshot()["status"] == "unknown"
    assert calls == []
    assert health.verify()["status"] == "ok"
    assert len(calls) == 2
    assert all(call[1]["timeout"] == 5 for call in calls)
    for _ in range(100):
        assert health.snapshot()["status"] == "ok"
    assert len(calls) == 2


def test_concurrent_verification_coalesces():
    entered, release, second_started = Event(), Event(), Event()
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        entered.set()
        assert release.wait(2)
        return subprocess.CompletedProcess(command, 0, "", "")

    health = make_health(runner)

    def second():
        second_started.set()
        return health.verify()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(health.verify)
        assert entered.wait(2)
        other = executor.submit(second)
        assert second_started.wait(2)
        release.set()
        assert first.result()["status"] == "ok"
        assert other.result()["status"] == "ok"
    assert len(calls) == 2


def test_timeout_and_missing_are_not_reported_as_a_success():
    def runner(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 5)

    health = make_health(runner)
    result = health.verify()
    assert result["status"] == "error"
    assert result["error"]["kind"] == "probe_timeout"
    missing = MediaHealth(resolver=lambda: {"ffmpeg": None, "ffprobe": None})
    assert missing.verify()["error"]["kind"] == "missing"


def test_old_success_cannot_clear_new_environment_failure():
    health = make_health(lambda command, **kw: subprocess.CompletedProcess(command, 0))
    health.verify()
    old_operation = health.begin_operation("ffmpeg")
    health.report_failure("ffmpeg", MediaEnvironmentError("resources", "内存不足"))
    health.report_success(old_operation)
    assert health.snapshot()["status"] == "error"
    assert health.verify()["status"] == "ok"


def test_one_tool_success_does_not_hide_other_tool_failure():
    health = make_health(lambda command, **kw: subprocess.CompletedProcess(command, 0))
    health.verify()
    health.report_failure("ffprobe", MediaEnvironmentError("missing", "FFprobe 丢失"))
    health.report_success(health.begin_operation("ffmpeg"))
    assert health.snapshot()["status"] == "error"


def test_bad_media_does_not_pause_health_but_resource_exit_does():
    return_code = [0]
    health = make_health(
        lambda command, **kw: subprocess.CompletedProcess(command, return_code[0], "", "坏媒体")
    )
    health.verify()
    return_code[0] = 1
    with pytest.raises(subprocess.CalledProcessError):
        health.run(["ffmpeg", "-i", "bad.mp4"], check=True)
    assert health.snapshot()["status"] == "ok"
    return_code[0] = -1073741801
    with pytest.raises(MediaEnvironmentError):
        health.run(["ffmpeg", "-i", "normal.mp4"], check=True)
    assert health.snapshot()["error"]["kind"] == "resources"


def test_real_success_after_new_failure_can_recover():
    health = make_health(lambda command, **kw: subprocess.CompletedProcess(command, 0))
    health.verify()
    health.report_failure("ffmpeg", MediaEnvironmentError("resources", "内存不足"))
    health.report_success(health.begin_operation("ffmpeg"))
    assert health.snapshot()["status"] == "ok"


def test_resolving_repeatedly_does_not_grow_path(monkeypatch, tmp_path):
    from app.services.media_health import resolve_tools

    tool_dir = tmp_path / "bin"
    tool_dir.mkdir()
    (tool_dir / "ffmpeg.exe").touch()
    (tool_dir / "ffprobe.exe").touch()
    monkeypatch.setenv("FFMPEG_BIN_PATH", str(tool_dir))
    monkeypatch.setenv("PATH", str(tool_dir))
    for _ in range(100):
        tools = resolve_tools()
        assert tools["ffmpeg"] is not None
    import os

    assert os.environ["PATH"] == str(tool_dir)
