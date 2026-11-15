"""时间轴边界与真实函数装配回归；只用合成文件及模拟探测／模型。"""

import ast
import json
import logging
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.services.screenshot_timeline import valid_duration, timestamp_failure
from app.services.screenshot_completion import process_screenshots
from app.utils.video_helper import read_video_duration
from app.gpt.prompt_builder import get_timeline_format, generate_base_prompt


@pytest.mark.parametrize("value", [None, True, False, 0, -1, float("nan"), float("inf"), "N/A", ""])
def test_invalid_duration_is_not_a_verified_boundary(value):
    assert valid_duration(value) is None
    assert timestamp_failure(1, value) == "screenshot_duration_unverified"


@pytest.mark.parametrize("timestamp", [-1, float("nan"), float("inf"), None, "1", True])
def test_invalid_timestamp_is_never_clamped(timestamp):
    assert timestamp_failure(timestamp, 10) == "screenshot_time_invalid"


def test_end_is_exclusive_and_fractional_last_second_is_valid():
    assert valid_duration("955.943") == 955.943
    assert timestamp_failure(0, 955.943) is None
    assert timestamp_failure(955, 955.943) is None
    assert timestamp_failure(955.943, 955.943) == "screenshot_time_out_of_range"
    assert timestamp_failure(1205, 955.943) == "screenshot_time_out_of_range"


def test_out_of_range_keeps_markers_and_successful_images_without_extra_probe(tmp_path):
    calls, probe = [], Mock(return_value=955.943)

    def screenshot(video, directory, timestamp, index):
        calls.append(timestamp)
        image = tmp_path / f"image-{index}.jpg"
        image.write_bytes(b"synthetic-image")
        return str(image)

    text, completion = process_screenshots(
        "前 Screenshot-[00:00] 中 Screenshot-[15:55] 后 Screenshot-[16:24] Screenshot-[20:05]",
        "synthetic.mp4", tmp_path, "/images", screenshot, duration_reader=probe,
    )
    probe.assert_called_once_with("synthetic.mp4")
    assert calls == [0, 955]
    assert completion["status"] == "partial"
    assert (completion["total"], completion["succeeded"], completion["failed"]) == (4, 2, 2)
    assert text.count("截图暂缺") == 2
    assert text.count("![](") == 2
    assert all(item["reason"] == "screenshot_time_out_of_range" for item in completion["items"][2:])


def test_failed_probe_never_trusts_unverified_source_or_discloses_output(tmp_path):
    screenshot = Mock()
    text, completion = process_screenshots(
        "正文 Screenshot-[00:01]", "synthetic.mp4", tmp_path, "/images", screenshot,
        source={"duration": 200}, duration_reader=Mock(side_effect=ValueError("合成私有探测输出")),
    )
    screenshot.assert_not_called()
    assert "正文" in text and "截图暂缺" in text
    assert completion["items"][0]["reason"] == "screenshot_duration_unverified"
    assert "合成私有" not in json.dumps(completion, ensure_ascii=False)


def test_probe_accepts_only_local_file_and_only_verified_finite_duration(tmp_path):
    video = tmp_path / "synthetic.mp4"
    video.write_bytes(b"synthetic-video")
    with patch("app.utils.video_helper.run_media") as media:
        media.return_value = SimpleNamespace(stdout='{"format":{"duration":"955.943"}}')
        assert read_video_duration(video) == 955.943
        command = media.call_args.args[0]
        assert command[0] == "ffprobe" and command[-1] == str(video)
        assert command[command.index("-protocol_whitelist") + 1] == "file,pipe"
        assert media.call_args.kwargs["timeout"] == 30
        media.return_value = SimpleNamespace(stdout='{"format":{"duration":"N/A"}}')
        with pytest.raises(ValueError, match="^screenshot_duration_unverified$"):
            read_video_duration(video)
        media.reset_mock()
        with pytest.raises(ValueError):
            read_video_duration("https://example.invalid/video.mp4")
        media.assert_not_called()


def test_prompt_keeps_global_time_even_in_long_video_and_after_extras():
    hint = get_timeline_format(3661.25)
    assert "61:01" in hint and "3661.250" in hint and "分块与汇总不得重置" in hint
    assert "0≤时间<视频总时长" in hint
    prompt = generate_base_prompt("合成", "00:01 - 合成转写", [], extras="合成备注", video_duration=955.943)
    assert prompt.index("955.943") > prompt.index("合成备注")
    assert get_timeline_format(None) == ""


def actual_function(relative, name, namespace):
    path = Path(__file__).resolve().parents[1] / relative
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = list(tree.body)
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            nodes.extend(node.body)
    node = next(node for node in nodes if isinstance(node, ast.FunctionDef) and node.name == name)
    node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
    return namespace[name]


def test_generation_probes_before_model_and_passes_actual_duration(tmp_path):
    model = Mock()
    model.summarize.return_value = "合成正文"
    instance = SimpleNamespace(video_path=tmp_path / "synthetic.mp4", _update_status=Mock(), _handle_exception=Mock())
    queue = SimpleNamespace(generation_cache_key=lambda _: "synthetic", current_guard=lambda _: nullcontext(True))
    summarize = actual_function("app/services/note.py", "_summarize_text", {
        "AudioDownloadResult": object, "TranscriptResult": object, "GPT": object, "Path": Path,
        "List": list, "Optional": __import__("typing").Optional, "GPTSource": SimpleNamespace,
        "TaskStatus": SimpleNamespace(SUMMARIZING="summarizing"), "task_queue": queue, "logger": logging.getLogger(__name__),
    })
    arguments = dict(audio_meta=SimpleNamespace(title="合成", raw_info={}, duration=1000),
        transcript=SimpleNamespace(segments=[]), gpt=model, markdown_cache_file=tmp_path / "synthetic_markdown.md",
        link=True, screenshot=True, formats=["screenshot"], style="detailed", extras=None, video_img_urls=["synthetic-grid"])
    with patch("app.utils.video_helper.read_video_duration", return_value=955.943) as probe:
        assert summarize(instance, **arguments) == "合成正文"
        probe.assert_called_once_with(instance.video_path)
        assert model.summarize.call_args.args[0].video_duration == 955.943
    model.reset_mock()
    with patch("app.utils.video_helper.read_video_duration", side_effect=ValueError("screenshot_duration_unverified")):
        with pytest.raises(ValueError):
            summarize(instance, **arguments)
    model.summarize.assert_not_called()


def test_successful_repository_repair_notifies_existing_index_once_and_stale_run_is_ignored():
    request = Mock()
    snapshot = {"state": "succeeded", "generation": 1, "cancelled": False}
    repository = SimpleNamespace(note_repository=object())
    callback = actual_function("app/services/task_queue.py", "_after_generation_success", {
        "get_repository": lambda: repository, "task_snapshot": lambda _: snapshot,
    })
    with patch.dict("sys.modules", {"app.services.chat_index_service": SimpleNamespace(
            get_chat_index_service=lambda: SimpleNamespace(request=request))}):
        callback({"kind": "repair", "task_id": "synthetic", "generation": 1})
        request.assert_called_once_with("synthetic")
        request.reset_mock()
        snapshot["generation"] = 2
        callback({"kind": "repair", "task_id": "synthetic", "generation": 1})
        request.assert_not_called()
        snapshot["generation"] = 1
        repository.note_repository = None
        callback({"kind": "repair", "task_id": "synthetic", "generation": 1})
        request.assert_not_called()
