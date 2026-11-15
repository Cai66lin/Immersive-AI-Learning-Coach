"""截图缺失不得变成虚假图片引用，重复时间戳仍有独立修复位置。"""

from app.services.media_health import MediaEnvironmentError
from app.services.screenshot_completion import process_screenshots


def test_partial_keeps_text_successful_image_and_unique_missing_positions(tmp_path):
    def screenshotter(video, directory, timestamp, index):
        if index > 0:
            raise ValueError("坏帧")
        target = tmp_path / "image.jpg"
        target.write_bytes(b"test-image")
        return str(target)

    text, completion = process_screenshots(
        "文字 *Screenshot-00:01* 中段 Screenshot-[00:01] 后段 Screenshot-00:01",
        "video.mp4", tmp_path, "/static/screenshots", screenshotter, duration_reader=lambda _: 10,
    )
    assert "文字" in text and "中段" in text and "后段" in text
    assert "![](/static/screenshots/image.jpg)" in text
    assert completion["succeeded"] == 1 and completion["failed"] == 2
    assert completion["items"][1]["token"] != completion["items"][2]["token"]
    assert "截图暂缺" in text


def test_nonexistent_output_is_not_a_successful_image(tmp_path):
    text, completion = process_screenshots(
        "内容 Screenshot-01:00", "video", tmp_path, "/images",
        lambda *args: str(tmp_path / "missing.jpg"),
        duration_reader=lambda _: 120,
    )
    assert completion["status"] == "partial"
    assert "![](" not in text


def test_environment_failure_does_not_launch_remaining_screenshots(tmp_path):
    calls = []

    def screenshotter(*args):
        calls.append(args)
        raise MediaEnvironmentError("resources", "系统内存不足")

    text, completion = process_screenshots(
        "Screenshot-00:01 Screenshot-00:02 Screenshot-00:03", "video", tmp_path, "/images", screenshotter,
        duration_reader=lambda _: 10,
    )
    assert len(calls) == 1
    assert completion["failed"] == 3
    assert text.count("截图暂缺") == 3


def test_no_marker_is_complete_without_inventing_missing_images(tmp_path):
    text, completion = process_screenshots("没有截图标记的文字", "video", tmp_path, "/images", lambda *args: None)
    assert completion["status"] == "complete"
    assert completion["total"] == 0
