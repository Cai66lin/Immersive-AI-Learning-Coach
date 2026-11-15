import os
import faulthandler
import asyncio
from contextlib import asynccontextmanager
from bilinote_runtime.profile import bootstrap, load_environment, is_desktop, is_project

# 先隔离可写目录和环境，再导入会创建数据库、日志或缓存的业务模块。
bootstrap()

import uvicorn
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

from app.db.init_db import init_db
from app.db.provider_dao import seed_default_providers
from app.exceptions.exception_handlers import register_exception_handlers
# from app.db.model_dao import init_model_table
# from app.db.provider_dao import init_provider_table
from app.utils.logger import get_logger
from app import create_app
from app.services.transcriber_config_manager import TranscriberConfigManager
from events import register_handler
from ffmpeg_helper import ensure_ffmpeg_or_raise
from app.services import task_queue
from app.services.media_health import get_media_health, normalize_process_path

logger = get_logger(__name__)
from bilinote_runtime.desktop_diagnostics import emit as desktop_diagnostic, failure as diagnostic_failure
load_environment()

# 进程级原生崩溃（如 ctranslate2/PyAV 并发导致的 fastfail）Python 拦不住，faulthandler
# 能在崩溃前尽量把各线程栈 dump 到 stderr（PyInstaller sidecar 的 stderr 由桌面端转发到日志），
# 便于定位崩溃位置。
faulthandler.enable()

# 读取 .env 中的路径
static_path = os.getenv('STATIC', '/static')
out_dir = os.getenv('OUT_DIR', './static/screenshots')

# 自动创建本地目录（static 和 static/screenshots）
static_dir = "static"
uploads_dir = "uploads"
if not os.path.exists(static_dir):
    os.makedirs(static_dir)
if not os.path.exists(uploads_dir):
    os.makedirs(uploads_dir)

if not os.path.exists(out_dir):
    os.makedirs(out_dir)

@asynccontextmanager
async def lifespan(app: FastAPI):
    desktop_diagnostic('starting')
    # 启动序列拆成 5 步、每步独立日志 + 异常时打明确的 [startup N/5 FAILED] 标记。
    # 目的：用户 docker logs 一眼能看出后端死在哪一步，避免「容器一直重启但看不出原因」。
    try:
        logger.info("[startup 1/5] register_handler() — 注册事件处理器")
        register_handler()

        logger.info("[startup 2/5] init_db() — 初始化 SQLite 数据库")
        init_db()

        logger.info("[startup 3/5] TranscriberConfigManager — 读取转写器配置")
        # 转写器不再在启动时强制初始化，而是在首次生成笔记时按需创建。
        # 如果配置了不可用的类型（如 mlx-whisper 未安装），会在使用时报错而非静默回退。
        _cfg = TranscriberConfigManager().get_config()
        logger.info(
            f"           当前转写器: type={_cfg['transcriber_type']}, "
            f"model_size={_cfg['whisper_model_size']}"
        )

        logger.info("[startup 4/5] seed_default_providers() — 初始化默认 LLM 供应商")
        seed_default_providers()

        # 把已配置的代理 export 到环境变量，让 huggingface_hub（whisper 模型下载）
        # 也能走代理——含转写时的按需下载（issue #417）。
        from app.services.proxy_config_manager import ProxyConfigManager
        _proxy = ProxyConfigManager().apply_to_env()
        if _proxy:
            logger.info(f"           已应用全局代理到环境变量: {_proxy}")

        from app.routers.note import execute_queued_generation
        from app.services.screenshot_repair import execute_screenshot_repair
        from app.services.note_repository import create_runtime, register_runtime
        app.state.note_repository_runtime = create_runtime()
        register_runtime(app.state.note_repository_runtime)
        normalize_process_path(get_media_health().resolved_tools())
        interrupted = task_queue.initialize(execute_queued_generation, execute_screenshot_repair)
        if app.state.note_repository_runtime is not None:
            app.state.note_repository_runtime.queue_snapshots = task_queue.get_repository().task_snapshots
        if interrupted:
            logger.warning("上次中断的完整生成共 %s 项，等待用户手动重试", len(interrupted))
        get_media_health().start_verification()
        if is_desktop():
            from app.routers.learning_agent import Bridge
            app.state.bridge = Bridge('development' if is_project() else 'production')
            from app.services.desktop_exit import register_project_bridge
            register_project_bridge(app.state.bridge, asyncio.get_running_loop())
        logger.info("[startup 5/5] 启动完成，媒体工具验证中；未开始任务暂留队列")
        desktop_diagnostic('ready')
    except Exception as error:
        desktop_diagnostic('request_failed', diagnostic_failure(error))
        if getattr(app.state, 'note_repository_runtime', None) is not None:
            app.state.note_repository_runtime.close()
        logger.exception("[startup FAILED] 后端启动期异常，详见堆栈；容器会退出并由 restart 策略决定是否重试")
        raise

    try:
        yield
    finally:
        desktop_diagnostic('stopping')
        task_queue.shutdown()
        if getattr(app.state, 'note_repository_runtime', None) is not None:
            app.state.note_repository_runtime.close()
        if is_desktop() and hasattr(app.state, 'bridge'):
            await app.state.bridge.close()

app = create_app(lifespan=lifespan)

# 允许的源：本地 web 端 + Tauri 桌面端 + 浏览器扩展（chrome/edge/firefox）
# 用 regex 是因为 chrome-extension://<id> 的 id 在每次开发版加载时不固定
# Tauri 2 不同平台 webview origin 不一样，必须全列：
#   - macOS:   tauri://localhost  （自定义协议）
#   - Windows: https://tauri.localhost  （Edge WebView2）
#   - Linux:   http://tauri.localhost   （WebKitGTK）
# 漏掉哪个都会导致桌面端 fetch 返回 200 但 browser 因为 CORS 拒绝读响应，
# 表现为前端「连不上后端」但后端日志一片 200 OK。
CORS_ORIGIN_REGEX = (
    r"^chrome-extension://[a-z]+$"
    r"|^moz-extension://.+$"
    r"|^http://(localhost|127\.0\.0\.1)(:\d+)?$"
    r"|^tauri://localhost$"
    r"|^https?://tauri\.localhost$"
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(GZipMiddleware, minimum_size=1000)
register_exception_handlers(app)
app.mount(static_path, StaticFiles(directory=static_dir), name="static")
app.mount("/uploads", StaticFiles(directory=uploads_dir), name="uploads")









if __name__ == "__main__":
    port = int(os.getenv("BACKEND_PORT", 8483))
    host = os.getenv("BACKEND_HOST", "0.0.0.0")
    logger.info(f"Starting server on {host}:{port}")
    logger.info(
        f"任务并发配置: TASK_MAX_WORKERS={os.getenv('TASK_MAX_WORKERS', 4)}, "
        f"TASK_TRANSCRIBE_CONCURRENCY={os.getenv('TASK_TRANSCRIBE_CONCURRENCY', 1)}"
    )
    uvicorn.run(app, host=host, port=port, reload=False)
