"""实际生成编排的隔离续跑回归，所有外部阶段均使用受控样例。"""
from collections import Counter
from unittest.mock import Mock

import pytest

from app.models.audio_model import AudioDownloadResult
from app.models.transcriber_model import TranscriptResult, TranscriptSegment
from app.services import note as note_service
from app.services.queue_runtime import context
from app.services.task_control_state import TaskPaused
from app.services.task_queue_repository import QueueRepository


@pytest.mark.parametrize("pause_stage", ["subtitles", "media", "transcript", "summary", "postprocess"])
def test_generation_resumes_each_complete_stage_once(tmp_path, monkeypatch, pause_stage):
    monkeypatch.setenv("NOTE_OUTPUT_DIR", str(tmp_path / "results"))
    monkeypatch.setattr(note_service, "NOTE_OUTPUT_DIR", tmp_path / "results")
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    job = repository.enqueue_generation("task", {"model_name": "原模型"})
    context.job, context.repository = job, repository
    calls = Counter()
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"audio")
    meta = AudioDownloadResult(str(audio), "标题", 10, None, "bilibili", "BV-test", {})
    transcript = TranscriptResult("zh", "字幕内容", [TranscriptSegment(0, 1, "字幕内容")])
    generator = note_service.NoteGenerator.__new__(note_service.NoteGenerator)
    generator.video_path, generator.video_img_urls = None, []
    generator._update_status = Mock()
    generator._save_metadata = Mock()

    def stage(name, result):
        calls[name] += 1
        if name == pause_stage:
            repository.control_task("task", "pause", job["generation"])
        return result

    downloader = Mock()
    downloader.download_subtitles.side_effect = lambda url: stage("subtitles", None)
    generator._get_downloader = Mock(return_value=downloader)
    generator._get_gpt = Mock(return_value=object())
    generator._download_media = Mock(side_effect=lambda **kwargs: stage("media", meta))
    generator._get_transcript = Mock(side_effect=lambda **kwargs: stage("transcript", transcript))
    generator._summarize_text = Mock(side_effect=lambda **kwargs: stage("summary", "笔记正文"))
    generator._post_process_markdown = Mock(side_effect=lambda **kwargs: stage("postprocess", "笔记正文"))
    parameters = dict(task_id="task", video_url="https://example.test/video", platform="bilibili",
                      model_name="原模型", provider_id="原提供者", _format=["link"])
    try:
        with pytest.raises(TaskPaused):
            generator.generate(**parameters)
        generator._save_metadata.assert_not_called()
        repository.control_task("task", "resume", job["generation"])
        result = generator.generate(**parameters)
        assert result and "笔记正文" in result.markdown
        assert calls == {name: 1 for name in ("subtitles", "media", "transcript", "summary", "postprocess")}
        generator._get_gpt.assert_called_once()
        generator._save_metadata.assert_called_once()
        assert result.generation == job["generation"]
    finally:
        context.job, context.repository = None, None


def test_pause_does_not_enter_automatic_generation_retry(monkeypatch):
    from app.routers import note
    run = Mock(side_effect=TaskPaused("手动暂停"))
    monkeypatch.setattr(note, "_run_note_task_once", run)
    with pytest.raises(TaskPaused):
        note.run_note_task("task", "视频", "bilibili", "medium")
    assert run.call_count == 1


def test_original_transcriber_choice_is_used_after_setting_changed(tmp_path, monkeypatch):
    from app.services import transcriber_config_manager
    repository = QueueRepository(tmp_path / "queue.sqlite3")
    job = repository.enqueue_generation("task", {"_transcriber_config": {
        "transcriber_type": "fast-whisper", "whisper_model_size": "large-v3-turbo"}})
    context.job, context.repository = job, repository
    manager = Mock()
    manager.get_transcriber_type.return_value = "groq"
    manager.get_whisper_model_size.return_value = "tiny"
    monkeypatch.setattr(transcriber_config_manager, "TranscriberConfigManager", lambda: manager)
    monkeypatch.setattr(note_service.NoteGenerator, "_init_transcriber", lambda self: Mock())
    try:
        generator = note_service.NoteGenerator()
        assert generator.transcriber_type == "fast-whisper"
        assert generator.model_size == "large-v3-turbo"
        manager.get_transcriber_type.assert_not_called()
        manager.get_whisper_model_size.assert_not_called()
    finally:
        context.job, context.repository = None, None
