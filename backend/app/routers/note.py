# app/routers/note.py
import json
import os
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, UploadFile, File
from pydantic import BaseModel, ConfigDict, StrictBool, StrictStr, validator, field_validator, model_validator
from dataclasses import asdict

from app.db.video_task_dao import get_task_by_video
from app.enmus.exception import NoteErrorEnum
from app.enmus.note_enums import DownloadQuality
from app.exceptions.note import NoteError
from app.services.note import NoteGenerator, logger
from app.services import task_queue
from app.services.media_health import MediaEnvironmentError
from app.services.task_files import write_json, update_status
from app.utils.response import ResponseWrapper as R
from app.utils.url_parser import extract_video_id, normalize_video_url
from app.validators.video_url_validator import is_supported_video_url
from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse
import httpx
from app.enmus.task_status_enums import TaskStatus

# from app.services.downloader import download_raw_audio
# from app.services.whisperer import transcribe_audio

from app.services.task_control_state import TaskControlSignal, CheckpointInvalid

router = APIRouter()


class RecordRequest(BaseModel):
    task_id: Optional[str] = None
    video_id: Optional[str] = None
    platform: Optional[str] = None
    generation: Optional[int] = None


class TaskControlRequest(BaseModel):
    action: str
    tasks: list[RecordRequest]


class QueueControlRequest(BaseModel):
    paused: bool


class TaskSnapshotsRequest(BaseModel):
    tasks: list[RecordRequest]


class UncertainRestartRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: StrictStr
    operation_id: StrictStr
    confirmed: StrictBool


class VideoRequest(BaseModel):
    video_url: str
    platform: str
    quality: DownloadQuality
    screenshot: Optional[bool] = False
    link: Optional[bool] = False
    model_name: str
    provider_id: str
    task_id: Optional[str] = None
    format: Optional[list] = []
    style: str = None
    extras: Optional[str]=None
    video_understanding: Optional[bool] = False
    archive_media: bool = False
    video_interval: Optional[int] = 0
    grid_size: Optional[list] = []
    restart_confirmation: Optional[UncertainRestartRequest] = None
    # 客户端（如浏览器插件）已经在用户浏览器里抓到字幕，直接传给后端复用，
    # 跳过 download_subtitles 和音频转写。形如：
    #   {"language": "zh", "full_text": "...", "segments": [{"start","end","text"}, ...]}
    prefetched_transcript: Optional[dict] = None

    @model_validator(mode="before")
    @classmethod
    def normalize_url(cls, data):
        # 稍后再看/收藏夹/带追踪参数的 B 站链接先规范化成标准 /video/BVxxx 形式，
        # 后续校验和 yt-dlp 下载拿到的都是干净链接
        if isinstance(data, dict) and data.get("platform") == "bilibili" and data.get("video_url"):
            data["video_url"] = normalize_video_url(str(data["video_url"]))
        return data

    @field_validator("video_url")
    def validate_supported_url(cls, v):
        url = str(v)
        parsed = urlparse(url)
        if parsed.scheme in ("http", "https"):
            # 是网络链接，继续用原有平台校验
            if not is_supported_video_url(url):
                raise NoteError(code=NoteErrorEnum.PLATFORM_NOT_SUPPORTED.code,
                                message=NoteErrorEnum.PLATFORM_NOT_SUPPORTED.message)

        return v


NOTE_OUTPUT_DIR = os.getenv("NOTE_OUTPUT_DIR", "note_results")
UPLOAD_DIR = "uploads"


def save_note_to_file(task_id: str, note):
    return write_json(task_id, ".json", asdict(note))


def _persist_prefetched_transcript(task_id: str, transcript: dict) -> None:
    """把客户端预取的字幕写到 NoteGenerator 期望的转写缓存文件里。

    NoteGenerator.generate 会优先读 <task_id>_transcript.json，命中即跳过 download_subtitles
    与音频转写流程。要求字段：language(可空)/full_text/segments[{start,end,text}]
    """
    segments = transcript.get("segments") or []
    cleaned_segments = []
    for s in segments:
        text = (s.get("text") or "").strip()
        if not text:
            continue
        cleaned_segments.append({
            "start": float(s.get("start", 0)),
            "end": float(s.get("end", 0)),
            "text": text,
        })
    if not cleaned_segments:
        raise ValueError("prefetched_transcript 没有可用的 segments")

    full_text = transcript.get("full_text") or " ".join(s["text"] for s in cleaned_segments)
    payload = {
        "language": transcript.get("language") or "zh",
        "full_text": full_text,
        "segments": cleaned_segments,
    }

    target = os.path.join(NOTE_OUTPUT_DIR, f"{task_id}_transcript.json")
    write_json(task_id, "_transcript.json", payload)
    logger.info(f"已写入客户端预取字幕缓存: {target} ({len(cleaned_segments)} 段)")


def _run_note_task_once(task_id: str, video_url: str, platform: str, quality: DownloadQuality,
                        link: bool, screenshot: bool, model_name: str, provider_id: str,
                        _format: list, style: str, extras: str, video_understanding: bool,
                        video_interval, grid_size):
    """单个任务的完整生命周期：生成（内部含下载/字幕或转写/总结/截图/保存）→ 结果落盘 → 触发向量索引。

    返回 (ok, err)：作为队列原子单元，同一时刻不同任务互不干扰。
    """
    try:
        task_queue.control_checkpoint(task_id)
        if not model_name or not provider_id:
            return False, "未选择模型和提供者"

        note = NoteGenerator().generate(
            video_url=video_url,
            platform=platform,
            quality=quality,
            task_id=task_id,
            model_name=model_name,
            provider_id=provider_id,
            link=link,
            _format=_format,
            style=style,
            extras=extras,
            screenshot=screenshot,
            video_understanding=video_understanding,
            video_interval=video_interval,
            grid_size=grid_size,
        )
        if not note or not note.markdown:
            return False, "生成结果为空"
        if not save_note_to_file(task_id, note):
            return False, "任务已取消或已被新的生成代次替代"
        update_status(task_id, TaskStatus.SUCCESS)
        if (note.completion or {}).get("status") == "partial":
            task_queue.submit_repair(task_id, note.generation, {})
        return True, None
    except (MediaEnvironmentError, TaskControlSignal, CheckpointInvalid):
        raise
    except Exception as e:
        return False, str(e)


def run_note_task(task_id: str, video_url: str, platform: str, quality: DownloadQuality,
                  link: bool = False, screenshot: bool = False, model_name: str = None, provider_id: str = None,
                  _format: list = None, style: str = None, extras: str = None, video_understanding: bool = False,
                  video_interval=0, grid_size=[]
                  ):
    """队列 worker：整任务作为原子单元执行一次；失败自动重试一次（偶发 416 / WinError / 瞬时网络）。"""
    logger.info(f"任务进入执行队列 (task_id={task_id})")
    if not task_queue.is_current(task_id):
        return {"state": "cancelled"}
    ok, err = _run_note_task_once(
        task_id, video_url, platform, quality, link, screenshot,
        model_name, provider_id, _format, style, extras,
        video_understanding, video_interval, grid_size,
    )
    if ok:
        logger.info(f"任务成功 (task_id={task_id})")
        return {"state": "succeeded"}

    # 自动重试一次：大批量/网络波动下的偶发失败重跑通常可成功（状态先回 PENDING）
    if not task_queue.is_current(task_id):
        return {"state": "cancelled"}
    logger.warning(f"任务 {task_id} 首次失败，自动重试：{err}")
    try:
        update_status(task_id, TaskStatus.PENDING)
    except Exception:
        pass
    ok2, err2 = _run_note_task_once(
        task_id, video_url, platform, quality, link, screenshot,
        model_name, provider_id, _format, style, extras,
        video_understanding, video_interval, grid_size,
    )
    if not ok2:
        logger.warning(f"任务 {task_id} 重试后仍失败：{err2}")
        update_status(task_id, TaskStatus.FAILED, err2)
    return {"state": "succeeded" if ok2 else "failed", "message": err2 or ""}


def execute_queued_generation(job):
    """持久请求恢复后使用相同入口，不在接口线程加载模型。"""
    if "_transcriber_config" not in job["payload"]:
        from app.services.transcriber_config_manager import TranscriberConfigManager
        job["payload"] = task_queue.get_repository().freeze_runtime_config(job["id"], TranscriberConfigManager().get_config())
    payload = dict(job["payload"])
    from bilinote_runtime.profile import is_project
    from bilinote_runtime.note_repository.binding import current_run
    if is_project() and current_run() is None:
        from bilinote_runtime.history_transfer.checkpoints import runtime_payload
        from bilinote_runtime.model_registry import ModelRegistry
        payload = runtime_payload(task_queue.get_repository(), job, ModelRegistry())
    payload.pop("_transcriber_config", None)
    payload.pop("archive_media", None)
    payload.pop("task_id", None)
    transcript = payload.pop("prefetched_transcript", None)
    if transcript:
        _persist_prefetched_transcript(job["task_id"], transcript)
    payload["_format"] = payload.pop("format", [])
    payload["quality"] = DownloadQuality(payload["quality"])
    try:
        return run_note_task(task_id=job["task_id"], **payload)
    except MediaEnvironmentError as error:
        update_status(job["task_id"], TaskStatus.FAILED, str(error))
        raise


@router.post('/delete_task')
def delete_task(data: RecordRequest):
    try:
        if not data.task_id:
            return R.error(msg="删除排队任务必须提供精确 task_id；不能按视频链接取消整个合集")
        task_queue.cancel_task(data.task_id, data.generation)
        return R.success(msg='删除成功')
    except Exception as e:
        return R.error(msg=str(e))


@router.post('/tasks/control')
def control_tasks(data: TaskControlRequest):
    if data.action not in ("pause", "resume", "cancel") or not 1 <= len(data.tasks) <= 1000:
        return R.error(msg="无效操作或目标数量；仅支持1至1000个精确任务")
    results, seen = [], set()
    for target in data.tasks:
        if not target.task_id:
            result = {"task_id": "", "status": "failed", "message": "缺少精确任务标识"}
        elif target.task_id in seen:
            result = {"task_id": target.task_id, "status": "skipped", "message": "重复目标已跳过"}
        else:
            seen.add(target.task_id)
            try:
                result = task_queue.control_task(target.task_id, data.action, target.generation)
                snapshot = result.get("queue")
                if snapshot and snapshot.get("repair"):
                    snapshot["repair"] = {key: snapshot["repair"][key] for key in ("state", "automatic_attempts", "manual", "message")}
            except Exception as error:
                result = {"task_id": target.task_id, "status": "failed", "message": str(error)}
        results.append(result)
    counts = {state: sum(row["status"] == state for row in results) for state in ("success", "failed", "skipped")}
    return R.success({"action": data.action, "total": len(results), "counts": counts, "results": results})


@router.get('/queue_status')
def queue_status():
    return R.success(task_queue.queue_snapshot())


@router.post('/tasks/control_snapshot')
def task_control_snapshot(data: TaskSnapshotsRequest):
    if not 1 <= len(data.tasks) <= 1000 or any(not item.task_id for item in data.tasks):
        return R.error(msg="必须提供1至1000个精确任务标识")
    snapshots = task_queue.get_repository().task_snapshots([item.task_id for item in data.tasks])
    results = []
    for target in data.tasks:
        snapshot = snapshots[target.task_id]
        if snapshot and snapshot.get("repair"):
            snapshot["repair"] = {key: snapshot["repair"][key] for key in ("state", "automatic_attempts", "manual", "message")}
        results.append({"task_id": target.task_id, "generation": snapshot["generation"] if snapshot else 0, "queue": snapshot})
    return R.success({"results": results})


@router.post('/queue_control')
def control_queue(data: QueueControlRequest):
    return R.success(task_queue.control_queue(data.paused))


@router.post('/tasks/state_snapshot')
def task_state_snapshots(data: TaskSnapshotsRequest):
    if not 1 <= len(data.tasks) <= 100 or any(not item.task_id or any(char in item.task_id for char in ('/', '\\', ':', '\x00')) for item in data.tasks):
        return R.error(msg="必须提供1至100个精确任务标识")
    from app.services.task_state_snapshot import task_state_snapshot
    snapshots = task_queue.get_repository().task_snapshots([item.task_id for item in data.tasks])
    return R.success({"results": [task_state_snapshot(item.task_id, snapshots[item.task_id], NOTE_OUTPUT_DIR)
                                  for item in data.tasks]})


class DesktopExitRequest(BaseModel):
    action: str
    attempt: int


@router.post('/desktop/exit_gate', include_in_schema=False)
def desktop_exit_gate(data: DesktopExitRequest, request: Request):
    from app.services.desktop_exit import coordinate_exit
    return R.success(coordinate_exit(data.action, data.attempt, request.headers.get("x-bilinote-desktop-session")))


@router.post("/upload")
async def upload(file: UploadFile = File(...)):
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        from app.services.note_repository import get_runtime
        from bilinote_runtime.note_repository.contracts import RepositoryError
        from starlette.concurrency import run_in_threadpool
        runtime = get_runtime(required=True)
        if not runtime.accepting:
            raise HTTPException(409, detail='repository_closing')
        try:
            return R.success(await run_in_threadpool(runtime.uploads.create, file.file, file.filename, file.content_type))
        except RepositoryError as error:
            raise HTTPException(error.status, detail=error.code) from None
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    file_location = os.path.join(UPLOAD_DIR, file.filename)

    with open(file_location, "wb+") as f:
        f.write(await file.read())

    # 假设你静态目录挂载了 /uploads
    return R.success({"url": f"/uploads/{file.filename}"})


@router.get('/tasks/generation_submission/{operation_id}')
def generation_submission(operation_id: str, task_id: str):
    return R.success(task_queue.get_repository().generation_submission(task_id, operation_id))


@router.post("/generate_note")
def generate_note(data: VideoRequest):
    try:
        # 就绪门禁：本地转写引擎（fast-whisper / mlx-whisper）必须等模型下载完才能跑视频，
        # 否则任务会卡在首次下载（慢 / OOM / 截断），用户只看到一个静默失败的任务。
        # 客户端已抓好字幕（prefetched_transcript）则不需要转写，跳过检查。
        if not data.prefetched_transcript:
            from app.services.transcriber_config_manager import TranscriberConfigManager
            readiness = TranscriberConfigManager().is_model_ready()
            if not readiness["ready"]:
                logger.warning(f"拒绝 generate_note：{readiness['reason']}")
                return R.error(
                    msg=readiness["reason"],
                    code=300102,
                    data={
                        "reason": "transcriber_model_not_ready",
                        "transcriber_type": readiness["transcriber_type"],
                        "model_size": readiness["model_size"],
                        "downloading": readiness["downloading"],
                    },
                )

        video_id = extract_video_id(data.video_url, data.platform)
        # if not video_id:
        #     raise HTTPException(status_code=400, detail="无法提取视频 ID")
        # existing = get_task_by_video(video_id, data.platform)
        # if existing:
        #     return R.error(
        #         msg='笔记已生成，请勿重复发起',
        #
        #     )
        if data.task_id:
            # 如果传了task_id，说明是重试！
            task_id = data.task_id
            logger.info(f"重试模式，复用已有 task_id={task_id}")
        else:
            # 正常新建任务
            task_id = str(uuid.uuid4())

        payload = data.model_dump(mode="json")
        if data.prefetched_transcript and not any(str(s.get("text", "")).strip() for s in data.prefetched_transcript.get("segments", [])):
            return R.error(msg="预取字幕没有可用片段，未创建任务")
        job = task_queue.submit_generation(task_id, payload)
        return R.success({"task_id": task_id, "generation": job["generation"], "queue": task_queue.task_snapshot(task_id),
                          **({'run_id': job['run_id']} if job.get('run_id') else {})})
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/task_status/{task_id}")
def get_task_status(task_id: str):
    from bilinote_runtime.note_repository.binding import storage_enabled
    if storage_enabled():
        from app.services.note_repository import get_runtime
        from bilinote_runtime.note_repository.contracts import RepositoryError
        try:
            note = get_runtime(required=True).repository.get(task_id)
        except RepositoryError as error:
            raise HTTPException(status_code=error.status, detail=error.code) from None
        run = note["run"]
        queue = task_queue.task_snapshot(task_id)
        state = run["state"] if run else ("succeeded" if note["head"] else "paused")
        status = {"succeeded": "SUCCESS", "running": "RUNNING", "pausing": "PAUSING", "paused": "PAUSED",
                  "queued": "PAUSED" if queue and queue["paused"] else "PENDING", "cancelled": "CANCELLED",
                  "interrupted": "INTERRUPTED", "failed": "FAILED"}.get(state, "PAUSED")
        data = {"status": status, "task_id": task_id, "generation": run["generation"] if run else 0,
                "queue": queue, "note_id": task_id, "head_revision_id": note["head"],
                "saved": True, "message": "调用费用及结果不确定，未自动重发" if run and run["uncertain"] else ""}
        if note["head"]:
            revision = next(row for row in note["revisions"] if row["id"] == note["head"])
            payload = revision["payload"]
            source_generation = get_runtime(required=True).repository.run(revision["run_id"])["generation"] if revision["run_id"] else 0
            data["result"] = {"markdown": payload["markdown"], "transcript": payload["transcript"],
                              "audio_meta": payload["audio_meta"], "completion": payload["completion"],
                              "revision_id": revision["id"], "generation": source_generation,
                              "result_revision": revision["ordinal"]}
        return R.success(data)
    def read(suffix):
        try:
            return json.loads(Path(NOTE_OUTPUT_DIR, f"{task_id}{suffix}").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    queue = task_queue.task_snapshot(task_id)
    status_file, result = read(".status.json"), read(".json")
    status = status_file.get("status", "SUCCESS" if result else "PENDING")
    message = status_file.get("message", "")
    if queue:
        repair = queue.get("repair")
        queue["repair"] = ({key: repair[key] for key in ("state", "automatic_attempts", "manual", "message")}
                           if repair else None)
        if queue["cancelled"]:
            status, result, message = "CANCELLED", {}, "任务已取消"
        elif queue["state"] == "interrupted":
            status, result, message = "INTERRUPTED", {}, "上次生成已中断；继续仅复用完整检查点，未保存阶段可能重新执行（模型请求可能重复计费）"
        elif queue["state"] == "failed":
            status, result, message = "FAILED", {}, queue["message"] or "上次生成已中断，请手动重试"
        elif queue["state"] == "queued":
            status, result = ("PAUSED" if queue["paused"] else "PENDING"), {}
            message = "；".join(reason["message"] for reason in queue["pause_reasons"]) if queue["paused"] else "任务排队中"
        elif queue["state"] == "succeeded":
            status = "SUCCESS"
        elif queue["control_state"] == "pausing":
            status, message = "PAUSING", "当前阶段结束后安全暂停：" + "；".join(reason["message"] for reason in queue["pause_reasons"])
        elif status == "SUCCESS":
            status = "SAVING"
        if result and result.get("generation", 0) != queue["generation"]:
            result = {}
    data = {"status": status, "message": message, "task_id": task_id, "queue": queue,
            "generation": queue["generation"] if queue else status_file.get("generation", 0)}
    if status == "SUCCESS" and result:
        data.update(result=result, completion=result.get("completion"),
                    generation=result.get("generation", 0), result_revision=result.get("result_revision", 1),
                    repair=queue.get("repair") if queue else None)
    elif status == "SUCCESS":
        data.update(status="FAILED", message="已登记完成，但结果文件不可读取")
    return R.success(data)


@router.post("/repair_screenshots")
def repair_screenshots(data: RecordRequest):
    if not data.task_id:
        return R.error(msg="必须提供精确 task_id")
    snapshot = task_queue.task_snapshot(data.task_id)
    if not snapshot or snapshot["cancelled"] or snapshot["state"] != "succeeded":
        return R.error(msg="只有当前代次已有文字结果的笔记可补图")
    try:
        result = json.loads(Path(NOTE_OUTPUT_DIR, f"{data.task_id}.json").read_text(encoding="utf-8"))
        if result.get("generation") != snapshot["generation"] or (result.get("completion") or {}).get("status") != "partial":
            return R.error(msg="此代次没有待补图片")
        row = task_queue.submit_repair(data.task_id, snapshot["generation"], {}, manual=True)
        return R.success({"task_id": data.task_id, "repair": {key: row[key] for key in ("state", "automatic_attempts", "manual", "message")}})
    except (OSError, ValueError) as error:
        return R.error(msg=f"无法读取补图结果：{error}")


@router.get("/image_proxy")
async def image_proxy(request: Request, url: str):
    headers = {
        "Referer": "https://www.bilibili.com/",
        "User-Agent": request.headers.get("User-Agent", ""),
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url, headers=headers)

            if resp.status_code != 200:
                raise HTTPException(status_code=resp.status_code, detail="图片获取失败")

            content_type = resp.headers.get("Content-Type", "image/jpeg")
            return StreamingResponse(
                resp.aiter_bytes(),
                media_type=content_type,
                headers={
                    "Cache-Control": "public, max-age=86400",  #  缓存一天
                    "Content-Type": content_type,
                }
            )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
