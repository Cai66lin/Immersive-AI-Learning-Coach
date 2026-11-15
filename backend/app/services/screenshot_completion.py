"""截图结果与稳定缺图位置；不调用转写或大模型。"""

import logging
import uuid
from pathlib import Path

from app.services.media_health import MediaEnvironmentError
from app.services.screenshot_format import SCREENSHOT_MARKER, prepare_screenshot_markers
from app.services.screenshot_timeline import timestamp_failure


_MARKER = SCREENSHOT_MARKER
logger = logging.getLogger(__name__)


def summarize_completion(items, source):
    failed = sum(not item.get("url") for item in items)
    return {
        "status": "partial" if failed else "complete", "total": len(items),
        "succeeded": len(items) - failed, "failed": failed, "items": items, "source": source,
    }


def process_screenshots(markdown, video_path, output_dir, image_base, screenshotter, source=None, duration_reader=None):
    markdown, markers, warnings = prepare_screenshot_markers(markdown)
    for line, kind in warnings:
        logger.warning("第 %s 行的截图标记位于%s，保留原文并跳过自动截图，请人工核对", line, kind)
    items, pieces, cursor = [], [], 0
    environment_error = None
    duration = None
    if markers and video_path:
        if duration_reader is None:
            from app.utils.video_helper import read_video_duration
            duration_reader = read_video_duration
        try:
            duration = duration_reader(video_path)
        except MediaEnvironmentError as error:
            environment_error = error
        except Exception:
            # 原始探测输出不进入笔记或诊断；未知时长不能当作已验证。
            duration = None
    for index, match in enumerate(markers):
        mm, ss = match.group(1) or match.group(3), match.group(2) or match.group(4)
        timestamp = int(mm) * 60 + int(ss)
        image_id = uuid.uuid4().hex
        token = f"<!--bilinote-missing:{image_id}-->[截图暂缺（{mm}:{ss}）]"
        item = {"id": image_id, "index": index, "timestamp": timestamp, "token": token, "url": None, "reason": None}
        replacement = token
        try:
            if environment_error:
                raise environment_error
            if not video_path:
                raise FileNotFoundError("缺少可用于截图的原片")
            failure = timestamp_failure(timestamp, duration)
            if failure:
                raise ValueError(failure)
            image_path = screenshotter(str(video_path), str(output_dir), timestamp, index)
            path = Path(image_path)
            if not path.is_file() or path.stat().st_size == 0:
                raise ValueError("截图命令没有生成有效图片文件")
            item["url"] = f"{image_base.rstrip('/')}/{path.name}"
            replacement = f"![]({item['url']})"
        except Exception as error:
            item["reason"] = str(error)
            if isinstance(error, MediaEnvironmentError):
                item["error_kind"] = error.kind
                environment_error = error
        pieces.extend((markdown[cursor:match.start()], replacement))
        cursor = match.end()
        items.append(item)
    pieces.append(markdown[cursor:])
    return "".join(pieces), summarize_completion(items, source or {})
