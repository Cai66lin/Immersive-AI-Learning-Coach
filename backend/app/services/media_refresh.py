"""空闲独占下验证最新候选，再应用后端进程 Path。"""

import logging
import os

from app.services.media_health import get_media_health, resolve_tools
from app.services.runtime_activity import RuntimeBusyError, runtime_activity
from app.services.runtime_path import PathReadError, candidate_path


logger = logging.getLogger(__name__)


class MediaRefresher:
    def __init__(self, health, gate, path_provider=candidate_path, environ=None, resolver=resolve_tools):
        self.health = health
        self.gate = gate
        self.path_provider = path_provider
        self.environ = os.environ if environ is None else environ
        self.resolver = resolver

    def refresh(self):
        try:
            with self.gate.refresh():
                self.health.begin_refresh()
                candidates = None
                applied = False
                try:
                    path = self.path_provider()
                    candidate_env = {**self.environ, "PATH": path}
                    candidates = self.health.probe_candidate(self.resolver(path), candidate_env)
                    error = next((value["error"] for value in candidates.values() if value["error"]), None)
                    if error:
                        status = "validation_failed"
                        message = f"{error['message']}；未应用新 Path，媒体队列仍暂停"
                    else:
                        self.environ["PATH"] = path
                        applied = True
                        status = "applied"
                        message = ("已应用当前 Windows Path，媒体队列已恢复" if os.name == "nt"
                            else "当前环境验证通过，媒体队列已恢复（未读取 Windows 配置）")
                        logger.info("手动 Path 检测通过：目录数=%s，字符数=%s，工具=%s",
                            len(path.split(os.pathsep)), len(path), {key: value["path"] for key, value in candidates.items()})
                except Exception as cause:
                    status = "read_failed" if isinstance(cause, PathReadError) else "validation_failed"
                    message = f"{'读取最新 Path 失败' if status == 'read_failed' else '候选验证或应用失败'}：{cause}；未应用新 Path，媒体队列仍暂停"
                    error = {"kind": "path_read_failed" if status == "read_failed" else "refresh_failed",
                        "message": message, "tool": "ffmpeg", "returncode": None}
                receipt = {"status": status, "applied": applied, "message": message}
                snapshot = self.health.finish_refresh(receipt, candidates, error)
                return {"media_health": snapshot, "refresh": {**receipt, "candidate_tools": candidates}}
        except RuntimeBusyError as cause:
            receipt = {"status": cause.status, "applied": False, "message": str(cause) + "；空闲后请重新点击检测",
                "active": cause.active, "candidate_tools": None}
            return {"media_health": self.health.snapshot(), "refresh": receipt}


_refresher = MediaRefresher(get_media_health(), runtime_activity)


def get_media_refresher():
    return _refresher
