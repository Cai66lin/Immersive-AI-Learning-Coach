import shutil
from pathlib import Path

from bilinote_runtime.profile import load_environment
import subprocess
import os
import uuid
load_environment()
api_path = os.getenv("API_BASE_URL", "http://localhost")
BACKEND_PORT= os.getenv("BACKEND_PORT", 8483)

BACKEND_BASE_URL = f"{api_path}:{BACKEND_PORT}"

from typing import Optional
from app.services.media_health import run_media
def read_video_duration(video_path):
    """只探测已就位的本地原片，不读取远端地址或猜测时长。"""
    import json
    from app.services.screenshot_timeline import valid_duration
    if not video_path or not Path(video_path).is_file():
        raise ValueError("screenshot_duration_unverified")
    result = run_media([
        "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
        "-show_entries", "format=duration", "-of", "json", str(video_path),
    ], capture_output=True, text=True, check=True, timeout=30)
    try:
        duration = valid_duration(json.loads(result.stdout).get("format", {}).get("duration"))
    except (TypeError, ValueError, AttributeError):
        duration = None
    if duration is None:
        raise ValueError("screenshot_duration_unverified")
    return duration


def generate_screenshot(video_path: str, output_dir: str, timestamp: int, index: int) -> str:
    """
    使用 ffmpeg 生成截图，返回生成图片路径
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    filename = f"screenshot_{index:03}_{uuid.uuid4()}.jpg"
    output_path = output_dir / filename

    command = [
        "ffmpeg",
        "-ss", str(timestamp),
        "-i", str(video_path),
        "-frames:v", "1",
        "-q:v", "2",
        str(output_path),
        "-y"
    ]

    run_media(command, capture_output=True, check=True)
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise ValueError("FFmpeg 未生成有效截图")
    from PIL import Image
    with Image.open(output_path) as image:
        image.verify()
    return str(output_path)



def save_cover_to_static(local_cover_path: str, subfolder: Optional[str] = "cover") -> str:
    """
    将封面图片保存到 static 目录下，并返回前端可访问的路径
    :param local_cover_path: 本地原封面路径（比如提取出来的jpg）
    :param subfolder: 子目录，默认是 cover，可以自定义
    :return: 前端访问路径，例如 /static/cover/xxx.jpg
    """
    from bilinote_runtime.note_repository.binding import current_run
    binding = current_run()
    if binding is not None:
        from bilinote_runtime.note_repository.paths import safe_path
        path = Path(local_cover_path).absolute()
        safe_path(path.parent, path.name)
        with path.open('rb') as stream:
            resource = binding.repository.resources.put(stream, mime='image/jpeg', owner=('run', binding.run_id))
        return '/api/note-repository/resources/' + resource['id']
    # 项目根目录
    project_root = os.getcwd()

    # static目录
    static_dir = os.path.join(project_root, "static")

    # 确定目标子目录
    target_dir = os.path.join(static_dir, subfolder or "cover")
    os.makedirs(target_dir, exist_ok=True)

    # 拷贝文件
    file_name = os.path.basename(local_cover_path)
    target_path = os.path.join(target_dir, file_name)
    shutil.copy2(local_cover_path, target_path)  # 保留原时间戳、权限
    image_relative_path = f"/static/{subfolder}/{file_name}".replace("\\", "/")
    url_path = f"{BACKEND_BASE_URL.rstrip('/')}/{image_relative_path.lstrip('/')}"
    # 返回前端可访问的路径
    return url_path
