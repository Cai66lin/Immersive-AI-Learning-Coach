"""受控合成子进程异常退出：不等同于硬件掉电或真实桌面验收。"""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run, current_run, storage_enabled
from bilinote_runtime.note_repository.runtime import NoteRuntime


class PersistenceTests(RepositoryCase):
    def test_source_fresh_run_publish_interrupt_preserves_old_revision_and_provenance(self):
        from test_note_repository_views import ViewTests
        for page, point in enumerate(('publish_before_commit', 'publish_after_commit'), 20):
            with self.subTest(point=point):
                note_id, old_revision = ViewTests.source_note(self, page)
                origin = self.repository.get(note_id)['provenance']
                run_id = 'fresh-source-' + str(page)
                self.repository.start_run(note_id, {}, run_id=run_id)
                self.child("repository.fault = lambda value: os._exit(23) if value == " + repr(point) + " else None\n"
                           "repository.publish(" + repr(run_id) + ", {'markdown':'仅合成新正文'})")
                runtime = NoteRuntime(self.root)
                try:
                    after = runtime.repository.get(note_id)
                    self.assertEqual(after['provenance'], origin)
                    self.assertIn(old_revision, [row['id'] for row in after['revisions']])
                    self.assertEqual(len(after['revisions']), 1 if point == 'publish_before_commit' else 2)
                    if point == 'publish_before_commit':
                        self.assertEqual(after['head'], old_revision)
                    else:
                        saved = runtime.repository.publish(run_id, {'markdown': '仅合成新正文'})
                        self.assertEqual(after['head'], saved['revision_id'])
                        self.assertEqual(len(runtime.repository.get(note_id)['revisions']), 2)
                finally:
                    runtime.close()

    def test_installed_resource_before_registration_is_recovered_from_exact_intent(self):
        self.note_run()
        self.child("import io\nrepository.fault = lambda point: os._exit(23) if point == 'resource_installed' else None\n"
                   "repository.resources.put(io.BytesIO(b'synthetic-prepared'), owner=('run','run-1'))")
        runtime = NoteRuntime(self.root)
        try:
            from contextlib import closing
            with closing(runtime.repository.database.connect()) as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_resource_preparations').fetchone()[0], 0)
                resource = connection.execute('SELECT id FROM note_resources').fetchone()[0]
                _, path = runtime.repository.resources.require(connection, resource)
                self.assertEqual(path.read_bytes(), b'synthetic-prepared')
                self.assertEqual(connection.execute("SELECT owner_id FROM note_resource_refs WHERE owner_kind='run'").fetchone()[0], 'run-1')
            self.assertIsNone(runtime.repository.get('note-1')['head'])
            self.assertFalse(runtime.repository.resources.collect(before=10 ** 20))
        finally:
            runtime.close()

    def test_unfinished_staging_is_removed_only_after_exclusive_recovery(self):
        self.child("import io\nrepository.fault = lambda point: os._exit(23) if point == 'resource_before_install' else None\n"
                   "repository.resources.put(io.BytesIO(b'synthetic-uninstalled'))")
        from bilinote_runtime.note_repository.preparations import recover_preparations
        with self.assertRaisesRegex(RepositoryError, 'exclusive_ownership_required'):
            recover_preparations(self.repository.resources)
        runtime = NoteRuntime(self.root)
        try:
            self.assertFalse(list((self.root / 'staging').iterdir()))
            with runtime.repository.database.transaction() as connection:
                self.assertEqual(connection.execute('SELECT COUNT(*) FROM note_resources').fetchone()[0], 0)
        finally:
            runtime.close()

    def test_process_exit_reader_pin_is_released_only_after_new_exclusive_owner(self):
        self.child("import io\nvalue = repository.resources.put(io.BytesIO(b'synthetic'))\nrepository.resources.pin_read(value['id'])\nwith repository.database.transaction() as connection:\n connection.execute(\"DELETE FROM note_resource_refs WHERE owner_kind='prepared'\")\nos._exit(23)")
        runtime = NoteRuntime(self.root)
        try:
            self.assertEqual(len(runtime.repository.resources.collect(before=10 ** 20)), 1)
        finally:
            runtime.close()

    def child(self, statements):
        program = "\n".join([
            "import os, socket, sys",
            "socket.socket.connect = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('禁止联网'))",
            "from bilinote_runtime.note_repository.runtime import NoteRuntime",
            "runtime = NoteRuntime(sys.argv[1], free_bytes=lambda: 20 * 1024 ** 3)",
            "repository = runtime.repository",
            statements,
        ])
        environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR") if key in os.environ}
        environment.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
                           PYTHONPATH=str(Path(__file__).resolve().parents[1]), TEMP=str(self.root), TMP=str(self.root))
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", program, str(self.root)], cwd=self.root,
                                env=environment, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 23, msg=result.stderr)

    def test_process_exit_before_publish_commit_leaves_no_half_revision(self):
        self.note_run()
        self.child("repository.fault = lambda point: os._exit(23) if point == 'publish_before_commit' else None\n"
                   "repository.publish('run-1', {'markdown':'仅合成正文'})")
        runtime = NoteRuntime(self.root)
        try:
            note = runtime.repository.get("note-1")
            self.assertIsNone(note["head"])
            self.assertFalse(note["revisions"])
        finally:
            runtime.close()

    def test_process_exit_after_publish_commit_reuses_immutable_receipt(self):
        self.note_run()
        self.child("repository.fault = lambda point: os._exit(23) if point == 'publish_after_commit' else None\n"
                   "repository.publish('run-1', {'markdown':'仅合成正文'})")
        runtime = NoteRuntime(self.root)
        try:
            result = runtime.repository.publish("run-1", {"markdown": "仅合成正文"})
            self.assertEqual(result["revision_id"], runtime.repository.get("note-1")["head"])
            self.assertEqual(len(runtime.repository.get("note-1")["revisions"]), 1)
        finally:
            runtime.close()

    def test_model_result_not_committed_remains_uncertain_after_process_exit(self):
        self.note_run()
        self.child("call = repository.begin_call('run-1', 'part-1', 'synthetic')\n"
                   "repository.fault = lambda point: os._exit(23) if point == 'call_result_before_commit' else None\n"
                   "repository.finish_call(call['id'], {'content':'合成结果'})")
        runtime = NoteRuntime(self.root)
        try:
            with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
                runtime.repository.begin_call("run-1", "part-1", "synthetic")
            self.assertEqual(runtime.repository.run("run-1")["uncertain"], 1)
        finally:
            runtime.close()

    def test_saved_model_result_survives_process_exit_without_new_call(self):
        self.note_run()
        self.child("call = repository.begin_call('run-1', 'part-1', 'synthetic')\n"
                   "repository.fault = lambda point: os._exit(23) if point == 'call_result_after_commit' else None\n"
                   "repository.finish_call(call['id'], {'content':'合成结果'})")
        runtime = NoteRuntime(self.root)
        try:
            call = runtime.repository.begin_call("run-1", "part-1", "synthetic")
            self.assertEqual(call["state"], "saved")
            self.assertEqual(call["result"]["content"], "合成结果")
        finally:
            runtime.close()

    def test_installed_export_recovers_only_after_explicit_resume(self):
        self.note_run()
        self.publish()
        self.child("repository.fault = lambda point: os._exit(23) if point == 'export_file_installed' else None\n"
                   "runtime.create_export(operation_id='export-1')\n"
                   "runtime.wait('export-1', timeout=10)")
        runtime = NoteRuntime(self.root)
        try:
            self.assertEqual(runtime.operations.get("export-1")["state"], "interrupted")
            self.assertFalse(runtime.tasks)
            runtime.create_export(operation_id="export-1")
            self.assertEqual(runtime.wait("export-1", timeout=10)["state"], "completed")
        finally:
            runtime.close()

    def test_mode_is_explicit_and_unknown_value_cannot_fall_back(self):
        self.assertFalse(storage_enabled({}))
        self.assertTrue(storage_enabled({"BILINOTE_NOTE_STORAGE": "repository-v1"}))
        with self.assertRaisesRegex(RepositoryError, "invalid_storage_mode"):
            storage_enabled({"BILINOTE_NOTE_STORAGE": "typo"})

    def test_run_binding_is_scoped_and_has_only_managed_workspace(self):
        self.note_run()
        self.assertIsNone(current_run())
        with bind_run(self.repository, "run-1") as binding:
            self.assertIs(binding, current_run(required=True))
            self.assertTrue(binding.workspace.is_relative_to(self.root))
        self.assertIsNone(current_run())
        with self.assertRaisesRegex(RepositoryError, "run_context_required"):
            current_run(required=True)

    def test_disabled_service_does_not_inspect_or_create_repository_root(self):
        path = Path(__file__).resolve().parents[1] / "app" / "services" / "note_repository.py"
        spec = importlib.util.spec_from_file_location("isolated_note_repository_service", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        unused = self.root / "must-not-be-created"
        self.assertIsNone(module.create_runtime(root=unused, environ={}))
        self.assertFalse(unused.exists())
        runtime = module.create_runtime(root=self.root, environ={"BILINOTE_NOTE_STORAGE": "repository-v1"})
        try:
            self.assertEqual(runtime.repository.info()["authority"], "backend")
        finally:
            runtime.close()
