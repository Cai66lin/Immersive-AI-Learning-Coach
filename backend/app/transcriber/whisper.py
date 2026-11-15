from faster_whisper import WhisperModel

from app.decorators.timeit import timeit
from app.models.transcriber_model import TranscriptSegment, TranscriptResult
from app.transcriber.base import Transcriber
from app.transcriber.whisper_models import (
    resolve_whisper_model,
    is_local_target,
    hf_cache_dirname,
)
from app.utils.env_checker import is_cuda_available, is_torch_installed
from app.utils.logger import get_logger
from app.utils.path_helper import get_model_dir

from events import transcription_finished
from pathlib import Path
import os
import shutil
import threading


'''
 Size of the model to use (tiny, tiny.en, base, base.en, small, small.en, distil-small.en, medium, medium.en, distil-medium.en, large-v1, large-v2, large-v3, large, distil-large-v2, distil-large-v3, large-v3-turbo, or turbo
'''
logger=get_logger(__name__)

# 历史遗留：之前用 modelscope 下载到自定义目录然后把路径传给 WhisperModel。
# 但 faster-whisper 1.1.1 的 download_model（utils.py:76）逻辑是：
# 只要 size_or_id 里含 "/" 就当 HF repo_id 处理，没有「本地目录直接返回」分支。
# 我们传 /app/models/whisper/whisper-tiny 进去 → 被当成不存在的 HF repo →
# 在线请求失败 → fallback local_files_only=True → HF cache 找不到（因为是
# modelscope 目录布局不是 HF）→ LocalEntryNotFoundError，误导说"离线模式"。
# 解法：彻底让 faster-whisper 自己处理下载——传 size name，配 download_root
# 作为 HF cache 根目录，HF_ENDPOINT 已经在 Dockerfile 里指到 hf-mirror.com，
# 国内能用。删掉 modelscope 那一套，避免布局不匹配。
class WhisperTranscriber(Transcriber):
    def __init__(
            self,
            model_size: str = "base",
            device: str = 'cpu',
            compute_type: str = None,
            cpu_threads: int = 1,
    ):
        if device == 'cpu' or device is None:
            self.device = 'cpu'
        else:
            self.device = "cuda" if self.is_cuda() else "cpu"
            if device == 'cuda' and self.device == 'cpu':
                print('没有 cuda 使用 cpu进行计算')

        self.compute_type = compute_type or ("float16" if self.device == "cuda" else "int8")
        self.model_size = model_size

        # 转写并发闸门：同一模型实例一次只放一路转写（见 transcript() 注释）。
        # 值可用环境变量 TASK_TRANSCRIBE_CONCURRENCY 调（默认 1）。GPU 推理快，串行可接受。
        self._transcribe_semaphore = threading.Semaphore(
            max(1, int(os.getenv("TASK_TRANSCRIBE_CONCURRENCY", "1")))
        )

        model_dir = get_model_dir("whisper")
        try:
            self.model = self._build_model(model_size, model_dir)
        except Exception as e:
            if self.device == "cuda":
                # GPU 运行时异常（缺 cuDNN / 驱动 / 显存等）时回退 CPU，避免整条任务失败
                logger.warning(f"GPU 模式加载 whisper-{model_size} 失败：{e}；回退 CPU 重试")
                self.device = "cpu"
                self.compute_type = compute_type or "int8"
                try:
                    self.model = self._build_model(model_size, model_dir)
                    print("CUDA 加载失败，已回退使用 CPU")
                except Exception as e2:
                    logger.warning(f"CPU 模式加载 whisper-{model_size} 失败：{e2}；清理 cache 后重新下载")
                    self._purge_cache(model_dir, model_size)
                    self.model = self._build_model(model_size, model_dir)
            else:
                # 自愈：损坏 / 截断 / 半成品 cache → 删掉对应 HF cache 重下一次
                logger.warning(f"加载 whisper-{model_size} 失败：{e}；清理 cache 后重新下载")
                self._purge_cache(model_dir, model_size)
                self.model = self._build_model(model_size, model_dir)

        # 显式记录实际设备，便于确认是否真正走了 GPU（cuda/float16）还是 CPU（int8）
        logger.info(
            f"Whisper 加载完成 → device={self.device}, compute_type={self.compute_type}"
        )

    def _build_model(self, model_size: str, model_dir: str) -> WhisperModel:
        # resolve 把模型名映射成可加载标识：内置 size→Systran repo_id、自定义映射、
        # 直通的 repo_id 或本地路径。faster-whisper 对本地目录走 os.path.isdir 分支，
        # 对 repo_id 走 download_model(cache_dir=download_root)，两者都吃 model_size_or_path。
        target = resolve_whisper_model(model_size)
        return WhisperModel(
            model_size_or_path=target,
            device=self.device,
            compute_type=self.compute_type,
            download_root=model_dir,
        )

    @staticmethod
    def _purge_cache(model_dir: str, model_size: str) -> None:
        """加载失败时清掉对应 HF cache 的 snapshot 目录，强制下次重下。

        关键：本地路径模型**绝不删**——那是用户自己的文件，删了就是数据丢失；
        只清 HF cache 布局 <model_dir>/models--{org}--{name}/（含历史 modelscope 目录）。
        """
        try:
            target = resolve_whisper_model(model_size)
        except Exception:
            target = model_size
        if is_local_target(target):
            logger.warning(
                f"模型 {model_size} 指向本地路径 {target}，加载失败，请检查该目录是否完整"
            )
            return
        candidates = [
            Path(model_dir) / hf_cache_dirname(target),       # HF cache: models--org--name
            Path(model_dir) / f"whisper-{model_size}",        # 历史 modelscope 目录，顺手清掉
        ]
        for path in candidates:
            if path.exists():
                logger.info(f"清理损坏 cache: {path}")
                shutil.rmtree(path, ignore_errors=True)
    @staticmethod
    def is_torch_installed() -> bool:
        try:
            import torch
            return True
        except ImportError:
            return False

    @staticmethod
    def is_cuda() -> bool:
        try:
            if is_cuda_available():
                print(" CUDA 可用，使用 GPU")
                return True
            elif is_torch_installed():
                print(" 只装了 torch，但没有 CUDA，用 CPU")
                return False
            else:
                print(" 还没有安装 torch，请先安装")
                return False

        except ImportError:
            return False

    @timeit
    def transcript(self, file_path: str) -> TranscriptResult:
        # 同一 WhisperModel 实例一次只放一路转写：TASK_MAX_WORKERS(默认 4) 个 worker 若同时
        # 调用同一个 large-v3-turbo，会把 6GB 显存挤爆 / 触发 ctranslate2 原生层并发崩溃
        # （曾表现为后端进程退出 code=-1073740791/0xC0000409）。下载、抽帧、LLM 仍并发，
        # 仅本地 GPU/CPU 转写在此排队串行。
        with self._transcribe_semaphore:
            try:

                segments_raw, info = self.model.transcribe(file_path)

                segments = []
                full_text = ""

                for seg in segments_raw:
                    text = seg.text.strip()
                    full_text += text + " "
                    segments.append(TranscriptSegment(
                        start=seg.start,
                        end=seg.end,
                        text=text
                    ))

                result= TranscriptResult(
                    language=info.language,
                    full_text=full_text.strip(),
                    segments=segments,
                    raw=info
                )
                # self.on_finish(file_path, result)
                return result
            except Exception as e:
                print(f"转写失败：{e}")


    def on_finish(self,video_path:str,result: TranscriptResult)->None:
        print("转写完成")
        transcription_finished.send({
            "file_path": video_path,
        })

