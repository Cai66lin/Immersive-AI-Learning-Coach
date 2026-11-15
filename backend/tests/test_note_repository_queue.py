"""现有队列复用同一SQLite事务，不以另存一份结果冒充原子接入。"""

import importlib.util
from pathlib import Path

from note_repository_test_support import RepositoryCase, RepositoryError


class QueueTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        path = Path(__file__).resolve().parents[1] / "app" / "services" / "task_queue_repository.py"
        spec = importlib.util.spec_from_file_location("isolated_canonical_queue", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.QueueRepository = module.QueueRepository
        self.queue = self.QueueRepository(self.repository.database.path, note_repository=self.repository)

    def test_queue_cannot_use_second_database_as_another_authority(self):
        with self.assertRaisesRegex(RepositoryError, "multiple_authorities_denied"):
            self.QueueRepository(self.root / "another.sqlite3", note_repository=self.repository)
        self.assertFalse((self.root / "another.sqlite3").exists())

    def test_enqueue_records_note_run_and_scheduler_in_one_catalog(self):
        job = self.queue.enqueue_generation("note-1", {"model_name": "synthetic", "_transcriber_config": {
            "transcriber_type": "synthetic", "whisper_model_size": "tiny"}})
        run = self.queue.canonical_run("note-1", job["generation"])
        self.assertEqual(run["state"], "queued")
        self.assertNotIn("_transcriber_config", run["request"])
        self.assertEqual(self.repository.stages(run["id"])[0]["stage"], "configuration")
        self.assertIsNotNone(self.repository.get("note-1"))

    def test_enqueue_failure_rolls_back_entire_note_and_queue_identity(self):
        def fault(point):
            if point == "stage_before_commit":
                raise OSError("合成事务故障")
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.queue.enqueue_generation("note-1", {"_transcriber_config": {"transcriber_type": "synthetic"}})
        self.assertFalse(self.repository.list()["notes"])
        self.assertIsNone(self.queue.get_job("note-1", 1))

    def test_claim_and_finish_cannot_fake_success_without_publication(self):
        self.queue.enqueue_generation("note-1", {"model_name": "synthetic"})
        job = self.queue.claim()
        self.assertEqual(self.queue.canonical_run("note-1", 1)["state"], "running")
        with self.assertRaisesRegex(RepositoryError, "publication_receipt_required"):
            self.queue.finish(job["id"], "succeeded")
        self.assertIsNone(self.repository.get("note-1")["head"])

    def test_shared_guard_commits_revision_and_queue_receipt_together(self):
        self.queue.enqueue_generation("note-1", {})
        job = self.queue.claim()
        run = self.queue.canonical_run("note-1", 1)
        with self.queue.current_guard("note-1", 1) as current:
            self.assertTrue(current)
            result = self.repository.publish(run["id"], {"markdown": "合成正文"}, connection=self.queue._transactions.connection)
            self.queue.finish(job["id"], "succeeded")
        self.assertEqual(self.repository.get("note-1")["head"], result["revision_id"])
        self.assertEqual(self.queue.get_job("note-1", 1)["state"], "succeeded")

    def test_outer_commit_failure_rolls_back_revision_and_job_terminal_state(self):
        self.queue.enqueue_generation("note-1", {})
        job = self.queue.claim()
        run = self.queue.canonical_run("note-1", 1)
        with self.assertRaises(OSError):
            with self.queue.current_guard("note-1", 1):
                self.repository.publish(run["id"], {"markdown": "合成正文"}, connection=self.queue._transactions.connection)
                self.queue.finish(job["id"], "succeeded")
                raise OSError("合成提交故障")
        self.assertIsNone(self.repository.get("note-1")["head"])
        self.assertEqual(self.queue.get_job("note-1", 1)["state"], "running")

    def test_saved_result_cannot_be_downgraded_by_late_failure_callback(self):
        self.queue.enqueue_generation("note-1", {})
        job = self.queue.claim()
        run = self.queue.canonical_run("note-1", 1)
        self.repository.publish(run["id"], {"markdown": "合成正文"})
        self.queue.finish(job["id"], "failed", "迟到故障")
        self.assertEqual(self.queue.get_job("note-1", 1)["state"], "succeeded")
        self.assertEqual(self.repository.run(run["id"])["state"], "succeeded")

    def test_charge_uncertainty_is_not_runnable_even_if_scheduler_says_queued(self):
        self.queue.enqueue_generation("note-1", {})
        run = self.queue.canonical_run("note-1", 1)
        call = self.repository.begin_call(run["id"], "part-1", "synthetic")
        self.repository.finish_call(call["id"], uncertain=True)
        self.assertFalse(self.queue.has_runnable())
        self.assertIsNone(self.queue.claim())

    def test_restore_does_not_restart_old_queued_job_before_explicit_resume(self):
        from bilinote_runtime.note_repository.trash import Trash
        self.queue.enqueue_generation("note-1", {})
        trash = Trash(self.repository)
        trash.archive("note-1", item_id="trash-1")
        self.assertFalse(self.queue.has_runnable())
        trash.restore("trash-1")
        self.assertFalse(self.queue.has_runnable())
        self.assertIsNone(self.queue.claim())
        self.assertTrue(self.queue.task_snapshot("note-1")["can_resume"])
        result = self.queue.control_task("note-1", "resume", generation=1)
        self.assertEqual(result["status"], "success")
        self.assertTrue(self.queue.has_runnable())
