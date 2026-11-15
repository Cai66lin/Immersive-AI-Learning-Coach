"""手动刷新事务回归，候选探测及环境使用替身。"""

import subprocess

from app.services.media_health import MediaHealth
from app.services.media_refresh import MediaRefresher
from app.services.runtime_activity import RuntimeActivity
from app.services.runtime_path import PathReadError


def make_refresh(code=0):
    calls = []
    env = {"PATH": "旧路径", "OTHER": "保留"}
    health = MediaHealth(
        resolver=lambda: {"ffmpeg": "旧工具", "ffprobe": "旧探测"},
        runner=lambda command, **kw: calls.append((command, kw)) or subprocess.CompletedProcess(command, code),
    )
    gate = RuntimeActivity()
    refresh = MediaRefresher(health, gate, lambda: "新路径", environ=env,
        resolver=lambda path: {"ffmpeg": "新工具", "ffprobe": "新探测"})
    return refresh, health, gate, env, calls


def test_both_probes_must_pass_before_applying_only_path():
    refresh, health, gate, env, calls = make_refresh()
    result = refresh.refresh()
    assert result["refresh"]["status"] == "applied"
    assert result["refresh"]["applied"]
    assert env == {"PATH": "新路径", "OTHER": "保留"}
    assert health.snapshot()["status"] == "ok"
    assert health.snapshot()["tools"]["ffmpeg"]["path"] == "新工具"
    assert len(calls) == 2
    assert all(options["env"]["PATH"] == "新路径" and options["timeout"] == 5 for _, options in calls)
    assert gate.snapshot() == {"refreshing": False, "active": {}}


def test_probe_failure_keeps_path_and_old_success_cannot_clear_failure():
    refresh, health, gate, env, calls = make_refresh(code=1)
    result = refresh.refresh()
    assert result["refresh"]["status"] == "validation_failed"
    assert not result["refresh"]["applied"]
    assert env["PATH"] == "旧路径"
    assert health.snapshot()["status"] == "error"
    health.report_success(health.begin_operation("ffmpeg"))
    health.verify()
    assert health.snapshot()["status"] == "error"
    assert len(calls) == 2
    assert not gate.snapshot()["refreshing"]


def test_busy_does_not_read_configuration_or_probe_or_change_health():
    refresh, health, gate, env, calls = make_refresh()
    refresh.path_provider = lambda: (_ for _ in ()).throw(AssertionError("不应读配置"))
    before = health.snapshot()
    lease = gate.try_acquire("索引")
    try:
        assert refresh.refresh()["refresh"]["status"] == "busy"
    finally:
        lease.release()
    assert calls == []
    assert health.snapshot() == before
    assert env["PATH"] == "旧路径"


def test_read_failure_is_not_disguised_as_using_old_configuration():
    refresh, health, gate, env, calls = make_refresh()
    refresh.path_provider = lambda: (_ for _ in ()).throw(PathReadError("读取失败"))
    assert refresh.refresh()["refresh"]["status"] == "read_failed"
    assert env["PATH"] == "旧路径"
    assert calls == []
    assert health.snapshot()["error"]["kind"] == "path_read_failed"
