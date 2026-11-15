"""截图格式包装应被修复，真实代码与示例不得被误替换。"""

import pytest

from app.services.screenshot_format import prepare_screenshot_markers
from app.services.screenshot_completion import process_screenshots


@pytest.mark.parametrize("text", [
    "`*Screenshot-[00:05]`", "``Screenshot-00:05``", "` *Screenshot-[00:05] `",
    "> `*Screenshot-[00:05]`", "- `*Screenshot-[00:05]`",
    "`*Screenshot-[00:05]` (界面代码对比)",
])
def test_standalone_marker_unwraps_only_its_code_delimiters(text):
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert "`" not in normalized
    assert len(matches) == 1
    assert not warnings
    assert normalized == text.replace("`", "")


@pytest.mark.parametrize("text", [
    "```python\nvalue = 'Screenshot-00:05'\n```",
    "~~~markdown\n*Screenshot-[00:05]\n~~~",
    "> ```\n> Screenshot-00:05\n> ```",
    "    Screenshot-00:05\n",
    "示例：`*Screenshot-[00:05]`",
    "格式示例：\n\n`*Screenshot-[00:05]`",
    "`说明文字 Screenshot-00:05`",
    "<pre><code>Screenshot-00:05</code></pre>",
    "```python\nScreenshot-00:05\n",
    "- > ```python\n  > Screenshot-00:05\n  > ```",
    "> >     Screenshot-00:05",
    "格式示例： Screenshot-00:05",
    "截图标记格式：\nScreenshot-00:05",
    r"\*Screenshot-[00:05]",
])
def test_ambiguous_or_real_code_is_preserved_and_warned(text):
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert normalized == text
    assert matches == []
    assert warnings


def test_plain_markers_keep_original_order_and_duplicate_positions():
    text = "正文 Screenshot-00:05\n`*Screenshot-[00:06]`\nScreenshot-00:05"
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert [match.group(0) for match in matches] == ["Screenshot-00:05", "*Screenshot-[00:06]", "Screenshot-00:05"]
    assert not warnings
    assert normalized.count("Screenshot-00:05") == 2


def test_safe_unwrapping_is_idempotent():
    text = "# 说明\n\n`*Screenshot-[00:05]` (界面)\n\n`真实代码`"
    first, _, _ = prepare_screenshot_markers(text)
    second, _, _ = prepare_screenshot_markers(first)
    assert first == second
    assert "`真实代码`" in first


def test_real_code_with_internal_shorter_ticks_is_preserved():
    text = "``代码 ` 说明 Screenshot-00:05``\nScreenshot-00:06"
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert normalized == text
    assert [match.group(0) for match in matches] == ["Screenshot-00:06"]
    assert len(warnings) == 1


@pytest.mark.parametrize("text", [
    "*   客观题\n*   主观题\n    *   正文 Screenshot-00:05",
    "- 标题\n    正文 Screenshot-00:05",
    "> - 标题\n>     正文 Screenshot-00:05",
])
def test_list_continuation_is_not_misclassified_as_indented_code(text):
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert normalized == text
    assert len(matches) == 1 and not warnings


@pytest.mark.parametrize("text", [
    "    * 示例 Screenshot-00:05",
    "- 标题\n      print('Screenshot-00:05')",
    "-     Screenshot-00:05",
    "- 标题\n\n# 新节\n    Screenshot-00:05",
])
def test_real_indented_code_is_protected_despite_list_syntax(text):
    normalized, matches, warnings = prepare_screenshot_markers(text)
    assert normalized == text
    assert not matches and warnings


def test_actual_screenshot_is_not_left_inside_code(tmp_path):
    calls = []
    def screenshotter(*args):
        calls.append(args[2])
        image = tmp_path / "safe.jpg"
        image.write_bytes(b"fixture")
        return image
    text, completion = process_screenshots(
        "`*Screenshot-[00:05]`\n\n```python\nScreenshot-00:06\n```",
        "video", tmp_path, "/static/screenshots", screenshotter,
    )
    assert calls == [5]
    assert text.startswith("![](/static/screenshots/safe.jpg)")
    assert "```python\nScreenshot-00:06\n```" in text
    assert completion["total"] == 1


def test_failed_screenshot_placeholder_is_visible_outside_code(tmp_path):
    text, completion = process_screenshots(
        "`Screenshot-00:05`", "video", tmp_path, "/static/screenshots",
        lambda *args: tmp_path / "absent.jpg",
    )
    assert "`" not in text
    assert "截图暂缺" in text
    assert completion["failed"] == 1


def test_warning_does_not_log_entire_note_or_trigger_screenshot(caplog, tmp_path):
    secret = "仅测试的敏感正文不应写入日志"
    text = f"```python\n{secret}\nScreenshot-00:05\n```"
    result, completion = process_screenshots(text, "video", tmp_path, "/images", lambda *args: pytest.fail("不得截图代码示例"))
    assert result == text
    assert completion["total"] == 0
    assert "截图标记" in caplog.text
    assert secret not in caplog.text


def test_prompt_fixes_marker_format_without_restricting_image_captions():
    from app.gpt.prompt import SCREENSHOT, MERGE_PROMPT
    assert "格式为 *Screenshot-[mm:ss]" in SCREENSHOT
    assert "不能包在反引号" in SCREENSHOT
    assert "不能添加反引号" in MERGE_PROMPT
    assert "不额外添加独立图题" not in SCREENSHOT
