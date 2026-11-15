"""问答唯一知识快照：不回调HTTP、不改原结果，只接受当前代有效结果。"""

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


class ChatKnowledgeError(ValueError):
    """对客户端公开固定原因，不携带路径、正文或底层异常。"""

    def __init__(self, reason="knowledge_changed", status="stale"):
        self.reason = reason
        self.status = status
        super().__init__({
            "knowledge_changed": "知识版本已变化，请等待索引就绪后手动重问",
            "index_not_ready": "当前知识索引尚未就绪，请稍后重试",
            "index_failed": "当前知识索引失败，请重新索引",
            "result_unavailable": "本代尚无有效结果，不能使用上一代笔记问答",
            "result_invalid": "结果不可读取或格式无效，请先检查笔记状态",
            "invalid_task": "任务标识无效",
        }.get(reason, "问答知识不可用，请刷新后重试"))


def _integer(value, minimum):
    if type(value) is not int or value < minimum:
        raise ChatKnowledgeError("result_invalid", "failed")
    return value


def _queue_identity(queue):
    if queue is None:
        return None
    return (_integer(queue.get("generation"), 0), queue.get("state"), queue.get("cancelled"))


def _knowledge_data(result):
    """仅保存索引与现有三个工具所用的材料，调用方拿到独立副本。"""
    markdown = result.get("markdown", "")
    if isinstance(markdown, list):
        if any(not isinstance(item, dict) or not isinstance(item.get("content"), str) for item in markdown):
            raise ChatKnowledgeError("result_invalid", "failed")
        markdown = markdown[-1]["content"] if markdown else ""
    transcript = result.get("transcript", {})
    audio = result.get("audio_meta", {})
    if not isinstance(markdown, str) or not isinstance(transcript, dict) or not isinstance(audio, dict):
        raise ChatKnowledgeError("result_invalid", "failed")
    segments = transcript.get("segments", [])
    if not isinstance(segments, list):
        raise ChatKnowledgeError("result_invalid", "failed")
    cleaned = []
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("text", ""), str):
            raise ChatKnowledgeError("result_invalid", "failed")
        times = [segment.get("start", 0), segment.get("end", 0)]
        if any(type(value) not in (int, float) or not math.isfinite(value) for value in times):
            raise ChatKnowledgeError("result_invalid", "failed")
        cleaned.append({"start": times[0], "end": times[1], "text": segment.get("text", "")})
    raw = audio.get("raw_info", {}) or {}
    if not isinstance(raw, dict):
        raise ChatKnowledgeError("result_invalid", "failed")
    meta = {key: audio[key] for key in ("title", "duration", "platform", "video_id") if key in audio}
    meta["raw_info"] = {key: raw[key] for key in (
        "title", "uploader", "description", "tags", "webpage_url", "view_count", "like_count", "comment_count",
    ) if key in raw}
    return {"markdown": markdown, "transcript": {"segments": cleaned,
            "full_text": transcript.get("full_text", ""), "language": transcript.get("language", "")},
            "audio_meta": meta}


@dataclass(frozen=True)
class ResultSnapshot:
    task_id: str
    generation: int
    result_revision: int
    knowledge_token: str
    _json: str = field(repr=False)
    _directory: Path = field(repr=False, compare=False)
    _queue_reader: Callable = field(repr=False, compare=False)
    _repository: object = field(default=None, repr=False, compare=False)
    _revision_id: Optional[str] = field(default=None, repr=False, compare=False)

    @property
    def data(self):
        return json.loads(self._json)

    def ensure_current(self):
        current = read_result_snapshot(self.task_id, self._directory, self._queue_reader,
                                       repository=self._repository, revision_id=self._revision_id)
        if current.knowledge_token != self.knowledge_token:
            raise ChatKnowledgeError()
        return current


def read_result_snapshot(task_id: str, directory: Optional[Path] = None,
                         queue_reader: Optional[Callable] = None, *, repository=None, revision_id=None) -> ResultSnapshot:
    if not task_id or task_id in (".", "..") or any(char in task_id for char in '/\\:\x00'):
        raise ChatKnowledgeError("invalid_task", "unavailable")
    from bilinote_runtime.note_repository.binding import storage_enabled
    if repository is not None or storage_enabled():
        if repository is None:
            from app.services.note_repository import get_runtime
            repository = get_runtime(required=True).repository
        from bilinote_runtime.note_repository.contracts import RepositoryError
        try:
            note = repository.get(task_id)
            selected = revision_id if revision_id is not None else note["head"]
            revision = next((row for row in note["revisions"] if row["id"] == selected), None)
            if revision is None:
                raise ChatKnowledgeError("result_unavailable", "unavailable")
            generation = repository.run(revision["run_id"])["generation"] if revision["run_id"] else 0
            encoded = json.dumps(_knowledge_data(revision["payload"]), ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False)
            checksum = hashlib.sha256((revision["id"] + "\n" + encoded).encode("utf-8")).hexdigest()
            return ResultSnapshot(task_id, generation, revision["ordinal"], "nr1:" + revision["id"] + ":" + checksum,
                                  encoded, repository.root, queue_reader, repository, revision_id)
        except RepositoryError as error:
            raise ChatKnowledgeError("result_unavailable" if error.code == "note_unavailable" else "result_invalid",
                                     "unavailable" if error.code == "note_unavailable" else "failed") from None
    if queue_reader is None:
        from app.services.task_queue import task_snapshot
        queue_reader = task_snapshot
    directory = Path(directory if directory is not None else os.getenv("NOTE_OUTPUT_DIR", "note_results"))
    before = _queue_identity(queue_reader(task_id))
    if before is not None and (before[1] != "succeeded" or before[2]):
        raise ChatKnowledgeError("result_unavailable", "unavailable")
    try:
        path = directory / f"{task_id}.json"
        stat_before = path.stat()
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict) or not result:
            raise ChatKnowledgeError("result_invalid", "failed")
        generation = _integer(result.get("generation", 0), 0)
        revision = _integer(result.get("result_revision", 1), 1)
        if before is not None:
            if generation != before[0]:
                raise ChatKnowledgeError("result_unavailable", "unavailable")
        else:
            # 历史无队列记录时沿用完整状态接口的兼容规则，不补写原文件。
            status_path = directory / f"{task_id}.status.json"
            if status_path.exists():
                status = json.loads(status_path.read_text(encoding="utf-8"))
                if not isinstance(status, dict) or status.get("status", "SUCCESS") != "SUCCESS":
                    raise ChatKnowledgeError("result_unavailable", "unavailable")
        encoded = json.dumps(_knowledge_data(result), ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False)
        stat_after = path.stat()
        if (stat_before.st_mtime_ns, stat_before.st_size, stat_before.st_ino) != (
                stat_after.st_mtime_ns, stat_after.st_size, stat_after.st_ino):
            raise ChatKnowledgeError()
    except FileNotFoundError:
        raise ChatKnowledgeError("result_unavailable", "unavailable") from None
    except (OSError, TypeError, ValueError) as error:
        if isinstance(error, ChatKnowledgeError):
            raise
        raise ChatKnowledgeError("result_invalid", "failed") from None
    after = _queue_identity(queue_reader(task_id))
    if after != before:
        raise ChatKnowledgeError()
    digest = hashlib.sha256(f"{task_id}\n{generation}\n{revision}\n{encoded}".encode("utf-8")).hexdigest()
    return ResultSnapshot(task_id, generation, revision, f"v1:{digest}", encoded, directory, queue_reader)
