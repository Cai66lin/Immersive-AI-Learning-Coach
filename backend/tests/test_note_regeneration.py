"""回归：重新生成笔记时，音频缓存命中不得跳过“视频下载/帧图”流程。

背景：NoteGenerator._download_media 此前在 audio_cache_file 命中时直接 return，
导致同一 task_id 的“重新生成”不再下载视频、self.video_path / self.video_img_urls 为空，
笔记退化成纯文字、无截图。本用例锁定该回归点。
"""
import json

import pytest

import app.services.note as note_mod
from app.services.note import NoteGenerator


# 简单可用的缓存 payload（与 AudioDownloadResult 字段一致）
CACHE_PAYLOAD = {
    "file_path": "audio.mp3",
    "title": "测试标题",
    "duration": 1.0,
    "cover_url": "",
    "platform": "bilibili",
    "video_id": "BVxxxx",
    "raw_info": {},
    "video_path": None,
}


def _make_gen():
    """用 __new__ 绕过 __init__（避免初始化转写器/模型下载），只测媒体下载逻辑。"""
    gen = object.__new__(NoteGenerator)
    gen.video_path = None
    gen.video_img_urls = []
    gen._update_status = lambda *args, **kwargs: None
    return gen


class _FakeDownloader:
    def __init__(self):
        self.video_dl_calls = 0
        self.audio_dl_calls = 0

    def download_video(self, video_url):
        self.video_dl_calls += 1
        return "C:/fake/video.mp4"

    def download(self, **kwargs):
        self.audio_dl_calls += 1
        return object()


class _FakeVideoReader:
    def __init__(self, *args, **kwargs):
        pass

    def run(self):
        return ["http://127.0.0.1:8483/static/frames/1.jpg"]


def _write_audio_cache(tmp_path) -> "json path":
    cache = tmp_path / "taskid_audio.json"
    cache.write_text(json.dumps(CACHE_PAYLOAD, ensure_ascii=False), encoding="utf-8")
    return cache


def test_need_video_still_downloads_video_even_if_audio_cache_exists(monkeypatch, tmp_path):
    """核心回归：音频缓存存在 + 需要截图 → 仍然下载视频并生成帧图（不再短路）。"""
    monkeypatch.setattr(note_mod, "VideoReader", _FakeVideoReader)
    cache = _write_audio_cache(tmp_path)
    dl = _FakeDownloader()
    gen = _make_gen()

    result = gen._download_media(
        downloader=dl,
        video_url="https://www.bilibili.com/video/BVxxxx",
        quality=None,
        audio_cache_file=cache,
        status_phase="DOWNLOADING",
        platform="bilibili",
        output_path=str(tmp_path),
        screenshot=True,
        video_understanding=False,
        video_interval=0,
        grid_size=None,
        skip_download=False,
    )

    assert dl.video_dl_calls == 1, "需要截图时应照常下载视频（音频缓存不应短路视频流程）"
    assert gen.video_path is not None
    assert str(gen.video_path).endswith("video.mp4")
    assert gen.video_img_urls == ["http://127.0.0.1:8483/static/frames/1.jpg"]
    # 音频本身仍复用缓存
    assert result is not None
    assert result.title == "测试标题"


def test_cache_hit_without_screenshot_does_not_download_video(monkeypatch, tmp_path):
    """无需截图/视频理解时，音频缓存命中应维持原有轻量行为（不下载视频）。"""
    monkeypatch.setattr(note_mod, "VideoReader", _FakeVideoReader)
    cache = _write_audio_cache(tmp_path)
    dl = _FakeDownloader()
    gen = _make_gen()

    result = gen._download_media(
        downloader=dl,
        video_url="https://www.bilibili.com/video/BVxxxx",
        quality=None,
        audio_cache_file=cache,
        status_phase="DOWNLOADING",
        platform="bilibili",
        output_path=str(tmp_path),
        screenshot=False,
        video_understanding=False,
        video_interval=0,
        grid_size=None,
        skip_download=False,
    )

    assert dl.video_dl_calls == 0
    assert gen.video_path is None
    assert result is not None
    assert result.title == "测试标题"


def test_insert_screenshots_single_failure_keeps_rest_of_markdown(monkeypatch, tmp_path):
    """单张截帧失败不应把整篇笔记置空，其余文本与占位要保留。"""
    def _boom(*args, **kwargs):
        raise RuntimeError("ffmpeg 截帧失败（模拟）")

    monkeypatch.setattr(note_mod, "generate_screenshot", _boom)
    gen = _make_gen()

    md = "# 第一节\n\n*Screenshot-[01:02]\n\n# 第二节\n\n正文内容\n"
    out = gen._insert_screenshots(md, tmp_path / "video.mp4")

    assert out is not None, "截帧失败不得返回 None（避免整篇笔记被吞）"
    assert "# 第一节" in out
    assert "# 第二节" in out
    assert "正文内容" in out
