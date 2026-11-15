"""实际生成方法与保存入口的合成闭环；隔离下载／转写／模型及应用导入。"""

import ast
import importlib.util
import json
import sys
import types
import typing
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch
import __future__

from note_repository_test_support import RepositoryCase
from bilinote_runtime.note_repository.binding import bind_run, current_run


class GenerationTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.source_root = Path(__file__).resolve().parents[1]
        self.modules = patch.dict(sys.modules, {
            "app": self.package("app", self.source_root / "app"),
            "app.services": self.package("app.services", self.source_root / "app" / "services"),
            "app.models": self.package("app.models", self.source_root / "app" / "models"),
        })
        self.modules.start()
        self.addCleanup(self.modules.stop)
        spec = importlib.util.spec_from_file_location("isolated_generation_queue", self.source_root / "app/services/task_queue_repository.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.queue = module.QueueRepository(self.repository.database.path, note_repository=self.repository)
        self.job = self.queue.enqueue_generation("note-1", {"model_name": "synthetic", "provider_id": "synthetic-provider",
                                                        "video_url": "https://synthetic.invalid/video", "platform": "synthetic"})
        self.job = self.queue.claim()
        self.run = self.queue.canonical_run("note-1", 1)
        queue = types.ModuleType("app.services.task_queue")
        queue.current_guard = lambda task: self.queue.current_guard(task, self.job["generation"])
        queue.current_generation = lambda *_: self.job["generation"]
        queue.control_checkpoint = Mock()
        queue.set_phase = lambda phase: self.queue.set_phase(self.job["id"], phase)
        queue.get_repository = lambda: self.queue
        self.fake_queue = queue
        runtime = types.ModuleType("app.services.queue_runtime")
        runtime.context = types.SimpleNamespace(job=self.job, repository=self.queue)
        sys.modules["app.services.task_queue"] = queue
        sys.modules["app.services.queue_runtime"] = runtime
        from app.services import task_files, stage_checkpoint, task_control_state
        from app.models.audio_model import AudioDownloadResult
        from app.models.transcriber_model import TranscriptResult, TranscriptSegment
        from app.models.notes_model import NoteResult
        self.files, self.StageCheckpoint = task_files, stage_checkpoint.StageCheckpoint
        self.Audio, self.Transcript, self.Segment = AudioDownloadResult, TranscriptResult, TranscriptSegment
        tree = ast.parse((self.source_root / "app/services/note.py").read_text(encoding="utf-8"))
        source = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "NoteGenerator")
        source.body = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in ("generate", "_update_status")]
        status = types.SimpleNamespace(**{value: value for value in ("PARSING", "DOWNLOADING", "TRANSCRIBING", "SUMMARIZING", "SAVING", "FAILED", "SUCCESS")})
        namespace = {"Path": Path, "json": json, "asdict": asdict, "task_queue": queue, "logger": Mock(),
                     "StageCheckpoint": self.StageCheckpoint, "TaskStatus": status,
                     "DownloadQuality": types.SimpleNamespace(medium="medium"), "NoteResult": NoteResult,
                     "TranscriptResult": TranscriptResult, "TranscriptSegment": TranscriptSegment,
                     "AudioDownloadResult": AudioDownloadResult,
                     "TaskControlSignal": task_control_state.TaskControlSignal, "CheckpointInvalid": task_control_state.CheckpointInvalid,
                     "MediaEnvironmentError": type("SyntheticMediaError", (Exception,), {}),
                     "update_status": self.files.update_status, "write_cache": self.files.write_cache,
                     "prepend_source_link": lambda markdown, url: markdown}
        exec(compile(ast.Module(body=[source], type_ignores=[]), "actual_note_generator", "exec",
                     flags=__future__.annotations.compiler_flag), namespace)
        self.Generator = namespace["NoteGenerator"]

    @staticmethod
    def package(name, path):
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        return module

    def generator(self, binding):
        value = self.Generator()
        value.repository_run = binding
        value.note_output_dir = binding.workspace
        value.image_output_dir = binding.workspace / "images"
        value.video_path, value.video_img_urls = None, []
        transcript = self.Transcript("zh", "仅合成转写", [self.Segment(0, 1, "仅合成转写")])
        value._get_downloader = Mock(return_value=types.SimpleNamespace(download_subtitles=lambda _: transcript))
        def media(**_):
            path = binding.workspace / "synthetic.mp4"
            path.write_bytes(b"synthetic-video")
            value.video_path = path
            return self.Audio("", "合成标题", 1, "", "synthetic", "synthetic-video", {"http_headers": {"Cookie": "synthetic-cookie"}})
        value._download_media = Mock(side_effect=media)
        value._get_gpt = Mock(return_value=object())
        value._summarize_text = Mock(return_value="仅合成模型正文")
        value._save_metadata = Mock(side_effect=AssertionError("新格式禁止写旧视频任务表"))
        value._handle_exception = Mock()
        def postprocess(**_):
            value.image_output_dir.mkdir(parents=True, exist_ok=True)
            image = value.image_output_dir / "synthetic.jpg"
            image.write_bytes(b"synthetic-image")
            url = "/static/screenshots/synthetic.jpg"
            value.completion = {"status": "complete", "total": 1, "succeeded": 1, "failed": 0,
                                "items": [{"url": url}], "source": {"video_path": str(value.video_path)}}
            return "合成配图 ![](" + url + ")"
        value._post_process_markdown = Mock(side_effect=postprocess)
        return value

    def generate(self, generator):
        return generator.generate("https://synthetic.invalid/video", "synthetic", task_id="note-1",
                                  screenshot=True, _format=["screenshot"], model_name="synthetic", provider_id="synthetic-provider")

    def test_actual_pipeline_and_save_entry_use_one_publication_without_legacy_result_files(self):
        with bind_run(self.repository, self.run["id"]) as binding:
            generator = self.generator(binding)
            result = self.generate(generator)
            self.assertIsNotNone(result)
            self.assertTrue(self.files.write_json("note-1", ".json", asdict(result)))
        note = self.repository.get("note-1")
        payload = note["revisions"][0]["payload"]
        self.assertIn("/api/note-repository/resources/", payload["markdown"])
        self.assertNotIn("video_path", payload["completion"]["source"])
        self.assertNotIn("synthetic-cookie", str(payload))
        self.assertEqual(self.queue.get_job("note-1", 1)["state"], "succeeded")
        self.assertEqual(self.repository.run(self.run["id"])["state"], "succeeded")
        self.assertFalse(list(self.root.glob("*.json")))
        self.assertFalse(list(self.root.rglob("*.status.json")))
        generator._save_metadata.assert_not_called()

    def test_saved_stages_are_reused_without_repeating_download_transcription_or_summary(self):
        with bind_run(self.repository, self.run["id"]) as binding:
            first = self.generator(binding)
            self.assertIsNotNone(self.generate(first))
            replay = self.generator(binding)
            result = self.generate(replay)
            self.assertIsNotNone(result)
            replay._download_media.assert_not_called()
            replay._summarize_text.assert_not_called()
            replay._post_process_markdown.assert_not_called()
            self.assertTrue(self.files.write_json("note-1", ".json", asdict(result)))

    def test_cancel_after_result_acquired_does_not_publish_late_revision(self):
        with bind_run(self.repository, self.run["id"]) as binding:
            result = self.generate(self.generator(binding))
            self.assertIsNotNone(result)
            self.queue.control_task("note-1", "cancel", 1)
            self.assertFalse(self.files.write_json("note-1", ".json", asdict(result)))
        self.assertIsNone(self.repository.get("note-1")["head"])
