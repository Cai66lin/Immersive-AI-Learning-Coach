"""最新系统／用户 Path 的纯构造回归，不写 Windows 注册表。"""

import pytest

from app.services.runtime_path import PathReadError, build_windows_path, merge_path


def test_current_configuration_expands_variables_without_old_path():
    system = {"Path": r"%SystemRoot%\System32;C:\shared", "SystemRoot": r"C:\Windows"}
    user = {"pAtH": r"%TOOLS%\bin;C:\SHARED\;D:\中文 工具", "TOOLS": r"D:\software\ffmpeg"}
    result = build_windows_path(system, user, {"PATH": r"C:\old-ffmpeg", "TOOLS": r"C:\old"})
    assert result.split(";") == [r"C:\Windows\System32", r"C:\shared", r"D:\software\ffmpeg\bin", r"D:\中文 工具"]
    assert "old" not in result


def test_deleted_directory_is_not_reintroduced_and_fallback_is_last():
    latest = build_windows_path({"PATH": r"C:\Windows"}, {"Path": r"D:\new"}, {"PATH": r"D:\deleted"})
    merged = merge_path(latest, [r"C:\ffmpeg\bin", r"D:\NEW" + "\\"], windows=True)
    assert merged == r"C:\Windows;D:\new;C:\ffmpeg\bin"
    assert merge_path(merged, [r"C:\ffmpeg\bin"], windows=True) == merged


@pytest.mark.parametrize("value", ["%Path%", "%A%", "%UNKNOWN%"])
def test_unreliable_variable_expansion_is_reported(value):
    with pytest.raises(PathReadError):
        build_windows_path({"Path": value, "A": "%B%", "B": "%A%"}, {}, {"PATH": r"D:\old"})
