"""第三方下载器的媒体后处理事件适配，不替换全局子进程调用。"""
from contextlib import contextmanager
from pathlib import Path
import yt_dlp
from app.services.media_health import get_media_health, MediaEnvironmentError

_MEDIA_PROCESSORS = {"ExtractAudio", "Merger", "VideoConvertor", "VideoRemuxer", "FixupM4a", "FixupM3u8", "FixupTimestamp", "FixupDuration", "FixupDuplicateMoov", "EmbedSubtitle", "Metadata", "ThumbnailsConvertor"}


@contextmanager
def media_download(options):
    health = get_media_health()
    adapted = dict(options)
    paths = health.resolved_tools()
    if paths.get("ffmpeg"):
        adapted["ffmpeg_location"] = str(Path(paths["ffmpeg"]).parent)
    active = {}

    def hook(event):
        name = event.get("postprocessor", "")
        if name not in _MEDIA_PROCESSORS and not name.startswith("FFmpeg"):
            return
        if event.get("status") == "started":
            snapshot = health.snapshot()
            if snapshot["error"]:
                detail = snapshot["error"]
                raise MediaEnvironmentError(detail["kind"], detail["message"], detail["tool"], detail["returncode"])
            active[name] = health.begin_operation("ffmpeg")
        elif event.get("status") == "finished":
            ticket = active.pop(name, None)
            if ticket:
                health.report_success(ticket)

    adapted["postprocessor_hooks"] = [*options.get("postprocessor_hooks", []), hook]
    try:
        with yt_dlp.YoutubeDL(adapted) as downloader:
            yield downloader
    except MediaEnvironmentError:
        raise
    except Exception as cause:
        # 仅已进入媒体后处理的错误触发一次验证；网络与平台错误不探测也不全局暂停。
        if active:
            snapshot = health.verify()
            if snapshot["error"]:
                detail = snapshot["error"]
                raise MediaEnvironmentError(detail["kind"], detail["message"], detail["tool"], detail["returncode"]) from cause
        raise
