"""新接口通过ASGI内存传输验收，导入路由前就封闭网络及真实资料读取。"""

import asyncio
import builtins
import importlib.util
import io
import os
import sqlite3
from pathlib import Path
from unittest.mock import patch

from note_repository_test_support import RepositoryCase
from bilinote_runtime.note_repository.runtime import NoteRuntime


class RouteTests(RepositoryCase):
    def setUp(self):
        # Windows事件循环创建时需要本机唤醒管道；先创建纯标准库循环，
        # 再封闭网络，业务模块导入及所有ASGI请求仍处于禁网保护内。
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        super().setUp()
        original_open, original_connect = builtins.open, sqlite3.connect
        def isolated_open(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)):
                path = Path(file).absolute()
                if path.name == ".env" or path.suffix.lower() in (".sqlite3", ".sqlite", ".db", ".pckl", ".dpapi"):
                    if not path.is_relative_to(self.root):
                        raise AssertionError("测试禁止读取真实配置或数据")
            return original_open(file, *args, **kwargs)
        def isolated_connect(database, *args, **kwargs):
            if not Path(database).absolute().is_relative_to(self.root):
                raise AssertionError("测试禁止连接真实数据库")
            return original_connect(database, *args, **kwargs)
        self.files = patch("builtins.open", side_effect=isolated_open)
        self.sqlite = patch("sqlite3.connect", side_effect=isolated_connect)
        self.files.start()
        self.sqlite.start()
        self.addCleanup(self.files.stop)
        self.addCleanup(self.sqlite.stop)
        # 不import app：该包历史入口仍有旧业务导入副作用。
        from fastapi import FastAPI
        import httpx
        self.httpx = httpx
        self.app = FastAPI()
        self.runtime = NoteRuntime(self.root, free_bytes=lambda: 20 * 1024 ** 3)
        self.repository = self.runtime.repository
        self.app.state.note_repository_runtime = self.runtime
        for name in ("note_repository", "note_transfer"):
            path = Path(__file__).resolve().parents[1] / "app" / "routers" / (name + ".py")
            spec = importlib.util.spec_from_file_location("isolated_" + name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self.app.include_router(module.router, prefix="/api")

    def tearDown(self):
        for pipe in list(self.runtime.pipes.values()):
            pipe.abort()
        for _, future in list(self.runtime.tasks.values()):
            future.result(timeout=10)
        self.runtime.close()
        super().tearDown()

    def request(self, method, path, **kwargs):
        async def run():
            async with self.httpx.AsyncClient(transport=self.httpx.ASGITransport(app=self.app), base_url="http://synthetic") as client:
                return await client.request(method, "/api/" + path, **kwargs)
        return self.loop.run_until_complete(run())

    def test_status_negotiates_disabled_without_opening_other_storage(self):
        self.assertTrue(self.request("GET", "note-repository/status").json()["enabled"])
        self.app.state.note_repository_runtime = None
        self.assertEqual(self.request("GET", "note-repository/status").json(), {"enabled": False})
        value = self.request("GET", "note-repository/notes")
        self.assertEqual(value.status_code, 404)
        self.assertEqual(value.json()["code"], "repository_disabled")

    def test_cover_route_uses_owned_source_and_rejects_external_input(self):
        from PIL import Image
        self.note_run()
        self.repository.publish('run-1', {'markdown': '合成正文', 'audio_meta': {
            'cover_url': 'https://images.example.test/cover.png'}})
        output = io.BytesIO()
        Image.new('RGB', (2, 2), 'blue').save(output, format='PNG')
        path = 'note-repository/notes/note-1/cover'
        with patch('bilinote_runtime.note_repository.covers.fetch_cover', return_value=(output.getvalue(), 'image/png')) as fetch:
            self.assertEqual(self.request('GET', 'note-repository/notes').status_code, 200)
            self.assertEqual(fetch.call_count, 0)
            self.assertEqual(self.request('POST', path, json={'url': 'https://other.example.test/private'}).status_code, 422)
            self.assertEqual(self.request('POST', path, json={'retry': 'true'}).status_code, 422)
            self.assertEqual(fetch.call_count, 0)
            first = self.request('POST', path, json={'retry': False})
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()['state'], 'available')
            self.assertEqual(fetch.call_args.args[0], 'https://images.example.test/cover.png')
            self.request('POST', path, json={'retry': True})
            self.assertEqual(fetch.call_count, 1)
            self.runtime.gate(True)
            self.assertEqual(self.request('POST', path, json={'retry': True}).status_code, 409)

    def test_v2_http_confirmation_and_marker_clear_preserve_explicit_boundaries(self):
        from test_note_legacy_conversion_core import old_package
        from bilinote_runtime.legacy_note_conversion import convert
        from bilinote_runtime.note_repository.provenance import source_note_id
        folder, unused = old_package(self.root)
        output = self.root / 'converted.zip'
        convert(folder, source_id='synthetic-source', work_dir=self.root / 'convert-work', output=output)
        operation = self.runtime.imports.create()
        with output.open('rb') as stream:
            self.runtime.imports.upload(operation['id'], stream)
        checked = self.runtime.imports.preflight(operation['id'])
        path = 'note-transfer/imports/' + operation['id'] + '/publish'
        response = self.request('POST', path, json={'confirmed': True, 'decisions': {}})
        self.assertEqual(409, response.status_code)
        self.assertEqual('confirmation_changed', response.json()['code'])
        response = self.request('POST', path, json={'confirmed': True, 'decisions': {},
                                                  'confirmation_token': checked['progress']['confirmation_token']})
        self.assertEqual(202, response.status_code)
        self.runtime.wait(operation['id'], timeout=10)
        note_id = source_note_id('synthetic-source', 'task-a')
        self.assertIsNone(self.repository.get(note_id)['run'])
        item = self.runtime.trash.archive(note_id)
        self.runtime.trash.purge(item['id'], confirmed=True, operation_id='purge-route')
        markers = self.request('GET', 'note-repository/source-deletions').json()['markers']
        self.assertEqual(1, len(markers))
        body = {'source_id': 'synthetic-source', 'task_id': 'task-a', 'operation_id': 'clear-route', 'confirmed': False, 'expected_sequence': markers[0]['sequence']}
        self.assertEqual(409, self.request('POST', 'note-repository/source-deletions/clear', json=body).status_code)
        body['confirmed'] = True
        result = self.request('POST', 'note-repository/source-deletions/clear', json=body)
        self.assertEqual(0, result.json()['notes_restored'])
        self.assertEqual([], self.request('GET', 'note-repository/source-deletions').json()['markers'])

    def test_invalid_body_never_accepts_root_or_echoes_input(self):
        value = self.request("POST", "note-repository/notes", json={
            "note_id": "note-1", "operation_id": "create-1", "root": "synthetic-secret-not-to-echo"})
        self.assertEqual(value.status_code, 422)
        self.assertEqual(value.json(), {"code": "invalid_request"})
        self.assertFalse(self.repository.list()["notes"])

    def test_create_detail_reading_cas_and_history_tombstone(self):
        created = self.request("POST", "note-repository/notes", json={"note_id": "note-1", "operation_id": "create-1"})
        self.assertEqual(created.status_code, 200)
        self.repository.start_run("note-1", {}, run_id="run-1")
        published = self.publish()
        revision = published["revision_id"]
        self.assertEqual(self.request("GET", "note-repository/notes/note-1").json()["head"], revision)
        path = "note-repository/notes/note-1/attachments/reading"
        body = {"revision_id": revision, "kind": "markdown", "value": {"anchor": "合成"}, "expected_version": 0}
        self.assertTrue(self.request("PUT", path, json=body).json()["saved"])
        self.assertEqual(self.request("PUT", path, json=body).json()["code"], "attachment_changed")
        archived = self.request("POST", "note-repository/notes/note-1/trash", json={
            "item_id": "trash-1", "expected_head": revision, "expected_generation": 1})
        self.assertEqual(archived.json()["state"], "archived")
        self.assertEqual(self.request("GET", "note-repository/notes").json()["removed"][0]["state"], "trashed")
        self.assertEqual(self.request("GET", "note-repository/notes/note-1").status_code, 404)

    def test_transfer_end_to_end_requires_each_explicit_action(self):
        self.note_run()
        self.publish()
        response = self.request("POST", "note-transfer/exports", json={"operation_id": "export-1", "profile": "results"})
        self.assertEqual(response.status_code, 202)
        self.runtime.wait("export-1", timeout=10)
        archive = self.request("GET", "note-transfer/exports/export-1/archive")
        self.assertEqual(archive.status_code, 200)
        self.assertEqual(archive.headers["content-type"], "application/zip")
        self.assertEqual(self.request("POST", "note-transfer/imports", json={"operation_id": "import-1"}).status_code, 201)
        response = self.request("PUT", "note-transfer/imports/import-1/archive", content=archive.content)
        self.assertEqual(response.json()["phase"], "uploaded")
        self.assertEqual(self.request("POST", "note-transfer/imports/import-1/publish", json={"confirmed": False}).json()["code"], "confirmation_required")
        self.assertEqual(self.request("POST", "note-transfer/imports/import-1/validate").status_code, 202)
        self.runtime.wait("import-1", timeout=10)
        self.assertEqual(self.request("GET", "note-transfer/operations/import-1").json()["phase"], "awaiting_confirmation")
        self.assertEqual(self.request("POST", "note-transfer/imports/import-1/publish", json={"confirmed": True}).status_code, 202)
        value = self.runtime.wait("import-1", timeout=10)
        self.assertEqual(value["state"], "completed")
        self.assertEqual(self.request("POST", "note-transfer/operations/import-1/cancel").json()["state"], "completed")
        self.assertEqual(self.request("POST", "note-transfer/operations/export-1/cleanup", json={"confirmed": False}).json()["code"], "confirmation_required")
        response = self.request("POST", "note-transfer/operations/export-1/cleanup", json={"confirmed": True})
        self.assertTrue(response.json()["receipt_retained"])
        self.assertEqual(self.request("GET", "note-transfer/exports/export-1/archive").status_code, 410)

    def test_closing_still_allows_receipt_queries_but_not_new_operations(self):
        self.runtime.create_import("import-1")
        self.runtime.gate(True)
        self.assertEqual(self.request("POST", "note-transfer/imports", json={"operation_id": "import-2"}).json()["code"], "repository_closing")
        self.assertEqual(self.request("GET", "note-transfer/operations/import-1").status_code, 200)
        self.assertEqual(self.request("POST", "note-transfer/operations/import-1/cancel").json()["state"], "cancelled")
        self.runtime.gate(False)

    def test_resource_identity_is_verified_and_not_arbitrary_file_access(self):
        prepared = self.repository.resources.put(io.BytesIO(b"synthetic-image"), mime="image/jpeg")
        response = self.request("GET", "note-repository/resources/" + prepared["id"])
        self.assertEqual(response.content, b"synthetic-image")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.request("GET", "note-repository/resources/not-a-resource").json()["code"], "resource_missing")

    def test_stream_send_failure_releases_resource_pin_in_finally(self):
        from bilinote_runtime.note_repository.http import PinnedFileResponse
        prepared = self.repository.resources.put(io.BytesIO(b"synthetic-image"))
        reader_id, _, path = self.repository.resources.pin_read(prepared["id"])
        response = PinnedFileResponse(path, release=lambda: self.repository.resources.release_read(reader_id))
        async def send(message):
            if message["type"] == "http.response.body":
                raise OSError("合成读取中断")
        async def receive():
            return {"type": "http.request", "body": b""}
        with self.assertRaises(OSError):
            self.loop.run_until_complete(response({"type": "http", "method": "GET", "headers": [],
                "asgi": {"version": "3.0", "spec_version": "2.4"}}, receive, send))
        self.assertFalse(self.repository.resources.readers)
        with self.repository.database.transaction() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM note_resource_refs WHERE owner_kind='reader'").fetchone()[0], 0)

    def test_http_failure_does_not_release_or_rewrite_existing_history(self):
        self.note_run()
        before = self.publish()
        self.request("POST", "note-transfer/imports", json={"operation_id": "import-1"})
        self.request("PUT", "note-transfer/imports/import-1/archive", content=b"invalid-zip")
        self.request("POST", "note-transfer/imports/import-1/validate")
        value = self.runtime.wait("import-1", timeout=10)
        self.assertEqual(value["state"], "failed")
        self.assertEqual(self.repository.get("note-1")["head"], before["revision_id"])

    def test_resume_confirmation_model_revision_and_receipt_replay(self):
        path = Path(__file__).resolve().parents[1] / 'app/services/task_queue_repository.py'
        spec = importlib.util.spec_from_file_location('route_resume_queue', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        queue = module.QueueRepository(self.repository.database.path, note_repository=self.repository)
        self.note_run()
        self.repository.save_stage('run-1', 'configuration', {'transcriber_type': 'synthetic', 'whisper_model_size': 'tiny'})
        self.repository.set_run_state('run-1', 'paused')
        resolved = []
        def resolver(model_id):
            resolved.append(model_id)
            return {'binding': {'provider_id': 'local', 'provider_type': 'built-in', 'model_name': 'synthetic',
                                'endpoint': 'https://synthetic.invalid/v1', 'revision': None},
                    'registry_binding': {'model_id': 7, 'revision': 'revision-1'}}
        self.runtime.model_resolver = resolver
        body = {'run_id': 'run-1', 'model_id': 7, 'model_revision': 'revision-1', 'operation_id': 'resume-1', 'confirmed': False}
        url = 'note-repository/notes/note-1/resume-plan'
        self.assertEqual(self.request('POST', url, json=body).json()['code'], 'confirmation_required')
        self.assertFalse(resolved)
        body['confirmed'] = True
        self.assertEqual(self.request('POST', url, json={**body, 'model_revision': 'outdated'}).json()['code'], 'model_changed')
        result = self.request('POST', url, json=body).json()
        self.assertTrue(result['paused'])
        self.assertEqual(result['model_requests'], 0)
        self.assertFalse(queue.has_runnable())
        before = list(resolved)
        self.runtime.model_resolver = lambda _: (_ for _ in ()).throw(AssertionError('收据重读不再加载配置'))
        self.assertEqual(self.request('POST', url, json=body).json(), result)
        self.assertEqual(resolved, before)
        self.assertEqual(self.request('POST', url, json={**body, 'model_id': 8}).json()['code'], 'idempotency_conflict')
