from dataclasses import dataclass
from typing import Optional

from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult


@dataclass
class NoteResult:
    markdown: str                  # GPT 总结的 Markdown 内容
    transcript: TranscriptResult                # Whisper 转写结果
    audio_meta: AudioDownloadResult  # 音频下载的元信息（title、duration、封面等）
    completion: Optional[dict] = None  # 截图完整性及可恢复的缺图清单
    generation: int = 0  # 对应持久化队列代次，旧结果缺省为零
    result_revision: int = 1  # 补图改变结果时递增，避免前端重复制造版本
