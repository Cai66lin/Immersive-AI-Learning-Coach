"""按原请求与生成代次保存完整阶段，不用挂起线程冒充断点续跑。"""
import copy
import hashlib
import json
import uuid
from pathlib import Path
from bilinote_runtime.note_repository.binding import current_run, storage_enabled
from bilinote_runtime.note_repository.stages import StageLedger

from app.services import task_queue
from app.services.queue_runtime import context
from app.services.task_control_state import CheckpointInvalid, TaskCancelled
from app.services.task_files import output_dir


def _file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class StageCheckpoint:
    def __init__(self, task_id):
        self.task_id = task_id
        self.repository_run = current_run()
        if storage_enabled() and self.repository_run is None:
            current_run(required=True)
        if self.repository_run is not None:
            self.ledger = StageLedger(self.repository_run)
            self.generation = self.repository_run.repository.run(self.repository_run.run_id)["generation"]
            self.enabled = True
            self.path = None
            return
        self.generation = task_queue.current_generation(task_id)
        self.enabled = self.generation is not None and self.generation > 0
        self.path = None
        self.data = {"version": 1, "task_id": task_id, "generation": self.generation,
                     "stages": {}, "artifacts": []}
        if not self.enabled:
            return
        job = context.job
        encoded = json.dumps(job["payload"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.data["signature"] = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        key = hashlib.sha256(task_id.encode("utf-8")).hexdigest()
        self.path = output_dir() / ".task_checkpoints" / f"{key}_g{self.generation}.json"
        task_queue.control_checkpoint(task_id)
        if not self.path.exists():
            stored_job = context.repository.get_job(task_id, self.generation)
            if stored_job and stored_job.get("checkpoint_saved"):
                raise CheckpointInvalid("已登记的完整生成检查点缺失，不能静默重做或重复计费；请明确重新生成")
            return
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if any(stored.get(key) != self.data[key] for key in ("version", "task_id", "generation", "signature")):
                raise ValueError("检查点与原请求不符")
            if not isinstance(stored.get("stages"), dict) or not isinstance(stored.get("artifacts"), list):
                raise ValueError("检查点结构不完整")
            for artifact in stored["artifacts"]:
                if artifact.get("until") in stored["stages"]:
                    continue
                path = Path(artifact["path"])
                if not path.is_file() or path.stat().st_size != artifact["size"] or _file_digest(path) != artifact["sha256"]:
                    raise ValueError("已完成阶段的产物缺失或变化")
            self.data = stored
        except (OSError, ValueError, TypeError, KeyError) as error:
            raise CheckpointInvalid("生成检查点无法验证，不能静默重新计费；请确认后明确重新生成") from error

    def run(self, stage, callback, artifacts=None):
        """阶段完整提交之后检查暂停，恢复只读取同代次的完整阶段。"""
        task_queue.control_checkpoint(self.task_id)
        if self.repository_run is not None:
            value = self.ledger.run(stage, callback, artifacts)
            task_queue.control_checkpoint(self.task_id)
            return value
        if self.enabled and stage in self.data["stages"]:
            return copy.deepcopy(self.data["stages"][stage])
        task_queue.set_phase({"subtitles": "字幕准备", "media": "下载与视频理解",
                              "transcript": "音频转写", "summary": "模型总结",
                              "postprocess": "截图与链接后处理"}.get(stage, stage))
        value = callback()
        if not self.enabled:
            return value
        # 大视频哈希在提交锁外计算，控制请求不必等完整文件扫描。
        stages = {**self.data["stages"], stage: copy.deepcopy(value)}
        records = [entry for entry in self.data["artifacts"] if entry.get("until") not in stages]
        for item in artifacts() if artifacts else []:
            path, until = item if isinstance(item, tuple) else (item, None)
            if not path or until in stages:
                continue
            path = Path(path)
            if not path.is_file():
                raise CheckpointInvalid("阶段返回的必要产物不存在，不能登记完整进度")
            record = {"path": str(path.resolve()), "size": path.stat().st_size,
                      "sha256": _file_digest(path), "until": until}
            records = [entry for entry in records if entry["path"] != record["path"]]
            records.append(record)
        with task_queue.current_guard(self.task_id) as current:
            if not current or task_queue.current_generation(self.task_id) != self.generation:
                raise TaskCancelled("任务已取消或代次失效，阶段结果未提交")
            self.data["stages"], self.data["artifacts"] = stages, records
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
        # 登记使用独立短事务，不能在已有SQLite写事务内再开启第二个写事务。
        context.repository.mark_checkpoint_saved(context.job["id"])
        task_queue.control_checkpoint(self.task_id)
        return value
