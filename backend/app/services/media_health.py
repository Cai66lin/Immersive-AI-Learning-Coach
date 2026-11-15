"""媒体工具健康：读取只取快照，验证只由启动、用户或故障事件触发。"""

import copy
import logging
import os
import shutil
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from app.services.runtime_activity import activity_guard
from app.services.runtime_path import merge_path
from app.utils.logger import get_logger


def _now():
    return datetime.now(timezone.utc).isoformat()


class MediaEnvironmentError(RuntimeError):
    """可确认的媒体工具环境异常，不允许自动重跑整条生成。"""

    def __init__(self, kind, message, tool="ffmpeg", returncode=None):
        super().__init__(message)
        self.kind = kind
        self.tool = tool
        self.returncode = returncode

    def as_dict(self):
        return {
            "kind": self.kind,
            "message": str(self),
            "tool": self.tool,
            "returncode": self.returncode,
        }


def _warn_unusable_path(candidate, error):
    """记录被操作系统拒绝访问的候选，不绕过目录权限或联接保护。"""
    get_logger(__name__).warning(
        "跳过无法访问的媒体工具候选路径 %s（%s，winerror=%s）：%s",
        candidate, type(error).__name__, getattr(error, "winerror", None), error,
    )


def _resolve_tool_candidate(candidate):
    """候选查询和规范化都可能因无权限、不可信联接或目录变化失败。"""
    try:
        return str(candidate.resolve()) if candidate.is_file() else None
    except OSError as error:
        _warn_unusable_path(candidate, error)
        return None


def resolve_tools(path=None):
    """只解析文件位置，不修改环境，不运行外部程序。"""
    configured = (os.getenv("FFMPEG_BIN_PATH") or "").strip().strip('"')
    suffix = ".exe" if os.name == "nt" else ""
    directory = None
    if configured:
        configured_path = Path(configured).expanduser()
        try:
            directory = configured_path if configured_path.is_dir() else configured_path.parent
        except OSError as error:
            _warn_unusable_path(configured_path, error)
    resolved = {}
    for tool in ("ffmpeg", "ffprobe"):
        candidate = directory / f"{tool}{suffix}" if directory else None
        found = _resolve_tool_candidate(candidate) if candidate else None
        if not found:
            # Windows 仅按有序 PATH 查找；某项不可访问时继续，不让无关目录中断启动。
            if os.name == "nt":
                search = os.environ.get("PATH", "") if path is None else path
                for entry in search.split(os.pathsep):
                    entry = entry.strip().strip('"')
                    if not entry:
                        continue
                    found = _resolve_tool_candidate(Path(entry) / f"{tool}.exe")
                    if found:
                        break
            else:
                candidate = shutil.which(tool, path=path)
                found = _resolve_tool_candidate(Path(candidate)) if candidate else None
        resolved[tool] = found
    return resolved


def normalize_process_path(tools):
    """给必须依赖 PATH 的第三方做进程内去重；不写系统环境。"""
    directories = [str(Path(path).parent) for path in tools.values() if path]
    inherited = os.environ.get("PATH", "")
    # 显式配置只提升其有效目录，普通发现的工具目录不抢占继承路径。
    if os.getenv("FFMPEG_BIN_PATH"):
        value = merge_path(os.pathsep.join(directories), inherited.split(os.pathsep))
    else:
        value = merge_path(inherited, directories)
    if os.environ.get("PATH", "") != value:
        os.environ["PATH"] = value


class MediaHealth:
    def __init__(self, resolver=resolve_tools, runner=None):
        self._resolver = resolver
        self._runner = runner
        self._condition = threading.Condition(threading.RLock())
        self._revision = 0
        self._checking = False
        self._refresh_error = None
        self._refresh = None
        self._listeners = []
        self._tools = {
            tool: {"path": None, "status": "unknown", "verified_at": None, "error": None}
            for tool in ("ffmpeg", "ffprobe")
        }

    def snapshot(self):
        with self._condition:
            errors = [value["error"] for value in self._tools.values() if value["error"]]
            all_ok = all(value["status"] == "ok" for value in self._tools.values())
            error = self._refresh_error or (errors[-1] if errors else None)
            status = "checking" if self._checking else "error" if error else "ok" if all_ok else "unknown"
            verified = [value["verified_at"] for value in self._tools.values() if value["verified_at"]]
            return copy.deepcopy({
                "status": status,
                "checking": self._checking,
                "revision": self._revision,
                "verified_at": min(verified) if all_ok and verified and not error else None,
                "error": error,
                "tools": self._tools,
                "refresh": self._refresh,
            })

    def subscribe(self, listener: Callable):
        with self._condition:
            self._listeners.append(listener)
        return lambda: self._unsubscribe(listener)

    def _unsubscribe(self, listener):
        with self._condition:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self):
        snapshot = self.snapshot()
        with self._condition:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(snapshot)
            except Exception:
                logging.getLogger(__name__).exception("媒体健康订阅更新失败")

    def begin_operation(self, tool):
        with self._condition:
            return {"tool": tool, "revision": self._revision}

    def report_success(self, ticket):
        with self._condition:
            if ticket["revision"] != self._revision or self._refresh_error or self._checking and self._refresh and self._refresh["status"] == "checking":
                return False
            value = self._tools[ticket["tool"]]
            value.update(status="ok", error=None, verified_at=_now())
        self._notify()
        return True

    def report_failure(self, tool, error: MediaEnvironmentError):
        detail = error.as_dict()
        detail.update(tool=tool, occurred_at=_now())
        with self._condition:
            self._revision += 1
            self._tools[tool].update(status="error", error=detail)
        self._notify()

    @staticmethod
    def classify_start_error(tool, error):
        if isinstance(error, FileNotFoundError):
            return MediaEnvironmentError("missing", f"未找到 {tool} 程序", tool)
        if isinstance(error, PermissionError):
            return MediaEnvironmentError("permission", f"没有权限启动 {tool}：{error}", tool)
        code = getattr(error, "winerror", None)
        if code in (8, 14, 1450, 1455):
            return MediaEnvironmentError("resources", f"启动 {tool} 时系统资源不足：{error}", tool)
        return MediaEnvironmentError("start_failed", f"无法启动 {tool}：{error}", tool)

    @staticmethod
    def classify_exit(tool, returncode):
        unsigned = returncode & 0xFFFFFFFF
        if unsigned == 0xC0000017:
            return MediaEnvironmentError("resources", f"{tool} 启动失败：系统内存或提交资源不足", tool, returncode)
        if unsigned in (0xC000007B, 0xC0000135, 0xC0000142):
            return MediaEnvironmentError("load_failed", f"{tool} 的程序或运行库无法加载／初始化", tool, returncode)
        if unsigned in (0xC0000409, 0xC0000005):
            return MediaEnvironmentError("native_crash", f"{tool} 原生进程异常退出（{hex(unsigned)}）", tool, returncode)
        return None

    @activity_guard("媒体路径解析")
    def resolved_tools(self):
        tools = self._resolver()
        with self._condition:
            for tool, path in tools.items():
                self._tools[tool]["path"] = path
        return tools

    @activity_guard("媒体验证")
    def verify(self):
        with self._condition:
            if self._refresh_error:
                return self.snapshot()
            if self._checking:
                self._condition.wait_for(lambda: not self._checking, timeout=12)
                return self.snapshot()
            self._checking = True
        self._notify()
        try:
            tools = self.resolved_tools()
            for tool in ("ffmpeg", "ffprobe"):
                ticket = self.begin_operation(tool)
                if not tools.get(tool):
                    self.report_failure(tool, MediaEnvironmentError("missing", f"未找到 {tool} 程序", tool))
                    continue
                try:
                    result = (self._runner or subprocess.run)(
                        [tools[tool], "-version"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        timeout=5,
                        check=False,
                        **self._windows_options(),
                    )
                    if result.returncode:
                        error = self.classify_exit(tool, result.returncode)
                        self.report_failure(tool, error or MediaEnvironmentError(
                            "probe_failed", f"{tool} 验证失败，退出码 {result.returncode}", tool, result.returncode
                        ))
                    else:
                        self.report_success(ticket)
                except subprocess.TimeoutExpired:
                    self.report_failure(tool, MediaEnvironmentError("probe_timeout", f"{tool} 验证超过五秒", tool))
                except OSError as error:
                    self.report_failure(tool, self.classify_start_error(tool, error))
        except Exception as error:
            self.report_failure("ffmpeg", MediaEnvironmentError("resolve_failed", f"工具路径解析失败：{error}"))
        finally:
            with self._condition:
                self._checking = False
                self._condition.notify_all()
            self._notify()
        return self.snapshot()

    def begin_refresh(self):
        """由已取得刷新独占的协调器调用，阻止旧成功覆盖本轮结果。"""
        with self._condition:
            self._revision += 1
            self._checking = True
            self._refresh = {"status": "checking", "applied": False, "candidate_tools": None}
        self._notify()

    def probe_candidate(self, tools, environ):
        """仅探测候选，不改变生效路径或进程环境。"""
        result = {}
        for tool in ("ffmpeg", "ffprobe"):
            path, error = tools.get(tool), None
            if not path:
                error = MediaEnvironmentError("missing", f"最新配置中未找到 {tool} 程序", tool)
            else:
                try:
                    process = (self._runner or subprocess.run)(
                        [path, "-version"], env=environ, stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE, timeout=5, check=False, **self._windows_options(),
                    )
                    if process.returncode:
                        error = self.classify_exit(tool, process.returncode) or MediaEnvironmentError(
                            "probe_failed", f"{tool} 验证失败，退出码 {process.returncode}", tool, process.returncode,
                        )
                except subprocess.TimeoutExpired:
                    error = MediaEnvironmentError("probe_timeout", f"{tool} 验证超过五秒", tool)
                except OSError as cause:
                    error = self.classify_start_error(tool, cause)
            result[tool] = {"path": path, "status": "error" if error else "ok",
                "error": error.as_dict() if error else None, "verified_at": None if error else _now()}
        return result

    def finish_refresh(self, receipt, candidates=None, error=None):
        with self._condition:
            self._revision += 1
            self._checking = False
            self._refresh = {**receipt, "candidate_tools": candidates}
            self._refresh_error = error
            if receipt["applied"]:
                self._tools = copy.deepcopy(candidates)
            self._condition.notify_all()
        self._notify()
        return self.snapshot()

    def start_verification(self):
        thread = threading.Thread(target=self.verify, name="media-verify", daemon=True)
        thread.start()
        return thread

    @staticmethod
    def _windows_options():
        return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}

    @activity_guard("媒体执行")
    def run(self, command, **kwargs):
        tool = Path(str(command[0])).stem.lower()
        if tool not in self._tools:
            raise ValueError("媒体适配器仅执行 FFmpeg 或 FFprobe")
        with self._condition:
            if self._refresh_error:
                detail = self._refresh_error
                raise MediaEnvironmentError(detail["kind"], detail["message"], detail.get("tool", tool), detail.get("returncode"))
        tools = self.resolved_tools()
        if not tools.get(tool):
            error = MediaEnvironmentError("missing", f"未找到 {tool} 程序", tool)
            self.report_failure(tool, error)
            raise error
        current = self.snapshot()["tools"][tool]
        if current["status"] == "error":
            detail = current["error"]
            raise MediaEnvironmentError(detail["kind"], detail["message"], tool, detail["returncode"])
        ticket = self.begin_operation(tool)
        actual = [tools[tool], *command[1:]]
        check = kwargs.pop("check", False)
        for key, value in self._windows_options().items():
            kwargs.setdefault(key, value)
        try:
            result = (self._runner or subprocess.run)(actual, check=False, **kwargs)
        except OSError as cause:
            error = self.classify_start_error(tool, cause)
            self.report_failure(tool, error)
            raise error from cause
        if result.returncode:
            error = self.classify_exit(tool, result.returncode)
            if error:
                self.report_failure(tool, error)
                raise error
            if check:
                raise subprocess.CalledProcessError(result.returncode, actual, result.stdout, result.stderr)
        else:
            self.report_success(ticket)
        return result


_health = MediaHealth()


def get_media_health():
    return _health


def run_media(command, **kwargs):
    return _health.run(command, **kwargs)
