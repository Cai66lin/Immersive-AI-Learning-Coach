import os
import sys
from dotenv import load_dotenv
from bilinote_runtime.profile import is_desktop

from app.utils.logger import get_logger
logger = get_logger(__name__)


def _load_dotenv_from_multiple_paths():
    """尝试多个位置加载 .env，适配源码运行和 PyInstaller 打包场景。

    PyInstaller 打包后当前工作目录是 EXE 所在目录，而源码运行时 .env
    通常在项目根目录或 backend/ 同级。遍历常见候选路径确保能命中。
    """
    if is_desktop():
        return
    candidates = []
    # 1. 当前工作目录（EXE 所在目录）
    candidates.append(os.path.join(os.getcwd(), '.env'))
    # 2. 本脚本所在目录（backend/）
    script_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(script_dir, '.env'))
    # 3. 项目根目录（backend/../.env）
    candidates.append(os.path.join(script_dir, '..', '.env'))
    # 4. PyInstaller 打包后的 _internal/ 子目录
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, '_internal', '.env'))

    for path in candidates:
        normalized = os.path.normpath(path)
        if os.path.isfile(normalized):
            load_dotenv(normalized)
            return
    # 都没找到，fallback 到默认行为（从 CWD 找）
    load_dotenv()


_load_dotenv_from_multiple_paths()
def check_ffmpeg_exists() -> bool:
    """兼容显式使用入口；健康接口不得调用此方法触发验证。"""
    from app.services.media_health import get_media_health

    health = get_media_health()
    snapshot = health.snapshot()
    if snapshot["status"] in ("unknown", "checking"):
        snapshot = health.verify()
    return snapshot["status"] == "ok"


def ensure_ffmpeg_or_raise():
    """显式使用时返回真实故障类别，不能将全部问题误报为未安装。"""
    if not check_ffmpeg_exists():
        from app.services.media_health import MediaEnvironmentError, get_media_health

        detail = get_media_health().snapshot()["error"] or {}
        raise MediaEnvironmentError(
            detail.get("kind", "checking"),
            detail.get("message", "媒体工具尚未验证完成"),
            detail.get("tool", "ffmpeg"),
            detail.get("returncode"),
        )
