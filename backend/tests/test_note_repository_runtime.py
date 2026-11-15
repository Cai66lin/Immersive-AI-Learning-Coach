"""临时根验证实例所有权、持久操作和安全收尾，不启动监听服务。"""

import io
import threading
from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.runtime import NoteRuntime


class RuntimeTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.runtime = NoteRuntime(self.root, free_bytes=lambda: 20 * 1024 ** 3)
        self.repository = self.runtime.repository

    def tearDown(self):
        for pipe in list(self.runtime.pipes.values()):
            pipe.abort()
        for _, future in list(self.runtime.tasks.values()):
            future.result(timeout=10)
        self.runtime.close()
        super().tearDown()

    def test_second_runtime_cannot_recover_live_owner(self):
        self.note_run()
        self.repository.set_run_state("run-1", "running")
        with self.assertRaisesRegex(RepositoryError, "repository_in_use"):
            NoteRuntime(self.root)
        self.assertEqual(self.repository.run("run-1")["state"], "running")

    def test_restart_pauses_work_and_retains_charge_uncertainty(self):
        self.note_run()
        self.repository.set_run_state("run-1", "running")
        self.repository.begin_call("run-1", "part-1", "synthetic-digest")
        before = self.repository.info()["sequence"]
        self.runtime.close()
        self.runtime = NoteRuntime(self.root)
        self.repository = self.runtime.repository
        run = self.repository.run("run-1")
        self.assertEqual(run["state"], "paused")
        self.assertEqual(run["uncertain"], 1)
        self.assertGreater(self.repository.info()["sequence"], before)
        with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
            self.repository.begin_call("run-1", "part-1", "synthetic-digest")

    def test_export_persists_result_without_polling_or_hidden_generation(self):
        self.note_run()
        self.publish()
        self.runtime.create_export(operation_id="export-1")
        value = self.runtime.wait("export-1", timeout=10)
        self.assertEqual(value["state"], "completed")
        self.assertTrue(self.runtime.archives.artifact("export-1").is_file())
        self.runtime.close()
        self.runtime = NoteRuntime(self.root)
        self.assertEqual(self.runtime.operations.get("export-1")["result"], value["result"])
        self.assertEqual(self.runtime.activity()["active_operations"], 0)

    def test_upload_backpressure_stops_on_disconnect_and_retry_is_explicit(self):
        self.runtime.create_import("import-1")
        pipe, _ = self.runtime.upload("import-1")
        pipe.write(b"not-a-complete-package")
        pipe.abort()
        value = self.runtime.wait("import-1", timeout=10)
        self.assertEqual(value["state"], "failed")
        self.assertEqual(value["error"], "upload_interrupted")
        self.assertFalse(self.runtime.pipes)
        self.runtime.close()
        self.runtime = NoteRuntime(self.root)
        self.assertEqual(self.runtime.activity()["active_operations"], 0)
        self.assertEqual(self.runtime.operations.get("import-1")["state"], "failed")

    def test_normal_close_refuses_unsettled_upload_and_new_writes(self):
        self.runtime.create_import("import-1")
        pipe, _ = self.runtime.upload("import-1")
        with self.assertRaisesRegex(RepositoryError, "activity_not_settled"):
            self.runtime.close()
        with self.assertRaisesRegex(RepositoryError, "repository_closing"):
            self.runtime.create_import("import-2")
        pipe.end()
        self.assertEqual(self.runtime.wait("import-1", timeout=10)["phase"], "uploaded")
        self.runtime.close()

    def test_import_requires_separate_preflight_and_confirmation(self):
        self.note_run()
        self.publish()
        self.runtime.create_export(operation_id="export-1")
        self.runtime.wait("export-1", timeout=10)
        archive = self.runtime.archives.artifact("export-1").read_bytes()
        self.runtime.create_import("import-1")
        pipe, _ = self.runtime.upload("import-1")
        pipe.write(archive)
        pipe.end()
        self.assertEqual(self.runtime.wait("import-1", timeout=10)["phase"], "uploaded")
        with self.assertRaisesRegex(RepositoryError, "operation_not_ready"):
            self.runtime.publish("import-1")
        self.runtime.validate("import-1")
        self.assertEqual(self.runtime.wait("import-1", timeout=10)["phase"], "awaiting_confirmation")
        self.runtime.publish("import-1")
        self.assertEqual(self.runtime.wait("import-1", timeout=10)["state"], "completed")

    def test_duplicate_dispatch_keeps_same_worker_and_blocks_different_action(self):
        self.runtime.create_import("import-1")
        entered, release = threading.Event(), threading.Event()
        def action():
            entered.set()
            release.wait(5)
        first = self.runtime._submit("import-1", "synthetic", action)
        try:
            self.assertTrue(entered.wait(5))
            second = self.runtime._submit("import-1", "synthetic", action)
            self.assertIs(first, second)
            with self.assertRaisesRegex(RepositoryError, "operation_busy"):
                self.runtime._submit("import-1", "other", action)
        finally:
            release.set()
            first.result(timeout=10)

    def test_restart_honors_durable_cancel_intent(self):
        self.runtime.create_import("import-1")
        self.runtime.operations.claim("import-1", "validating")
        self.assertEqual(self.runtime.cancel("import-1")["state"], "cancelling")
        self.runtime.close()
        self.runtime = NoteRuntime(self.root)
        self.assertEqual(self.runtime.operations.get("import-1")["state"], "cancelled")

    def test_cancelled_queued_upload_releases_pipe_even_if_callback_not_entered(self):
        self.runtime.create_import("blocker")
        self.runtime.create_import("import-1")
        entered, release = threading.Event(), threading.Event()
        def blocker():
            entered.set()
            release.wait(5)
        self.runtime._submit("blocker", "synthetic", blocker)
        self.assertTrue(entered.wait(5))
        pipe, _ = self.runtime.upload("import-1")
        self.runtime.cancel("import-1")
        release.set()
        self.runtime.wait("blocker", timeout=10)
        self.assertEqual(self.runtime.wait("import-1", timeout=10)["state"], "cancelled")
        self.assertTrue(pipe.finished.wait(5))
        self.assertFalse(self.runtime.pipes)

    def test_recover_never_resubmits_interrupted_work(self):
        self.runtime.create_import("import-1")
        self.runtime.operations.claim("import-1", "validating")
        self.runtime.close()
        self.runtime = NoteRuntime(self.root)
        self.assertEqual(self.runtime.operations.get("import-1")["state"], "interrupted")
        self.assertFalse(self.runtime.tasks)

    def test_close_waits_for_existing_note_lease_and_gate_blocks_new_activities(self):
        self.note_run()
        self.publish()
        with self.repository.activities.operation("note-1"):
            self.runtime.gate(True)
            self.assertEqual(self.runtime.activity()["active_notes"], 1)
            with self.assertRaisesRegex(RepositoryError, "activity_not_settled"):
                self.runtime.close()
            with self.assertRaisesRegex(RepositoryError, "repository_closing"):
                with self.repository.activities.operation("note-1"):
                    self.fail("关闭阶段不能新增业务活动")
        self.runtime.close()

    def test_save_seal_allows_last_attachment_before_barrier_then_rejects_late_write(self):
        self.note_run()
        revision = self.publish()["revision_id"]
        self.runtime.gate(True)
        self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 8})
        self.assertTrue(self.runtime.seal()["saved"])
        with self.assertRaisesRegex(RepositoryError, "repository_closing"):
            self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 9}, expected_version=1)
        self.runtime.gate(False)
        self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 10}, expected_version=1)
        self.assertEqual(self.repository.attachments("note-1")["reading"][0]["version"], 2)

    def test_save_seal_refuses_running_stage_instead_of_claiming_saved(self):
        self.note_run()
        self.repository.set_run_state("run-1", "running")
        self.runtime.gate(True)
        with self.assertRaisesRegex(RepositoryError, "activity_not_settled"):
            self.runtime.seal()
        self.repository.set_run_state("run-1", "paused")
        self.assertTrue(self.runtime.seal()["saved"])
