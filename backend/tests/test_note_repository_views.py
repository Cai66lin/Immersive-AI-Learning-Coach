"""轻量状态与问答知识只认统一仓库的稳定修订，不回退结果文件。"""

import importlib.util
import json
import sys
from pathlib import Path

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.contracts import canonical, digest, revision_payload
from bilinote_runtime.note_repository.provenance import source_note_id


class ViewTests(RepositoryCase):
    def source_note(self, page=10):
        """只有来源旧成果，没有可续接运行的合成笔记。"""
        task_id = 'synthetic-source-task-' + str(page)
        note_id = source_note_id('synthetic-source', task_id)
        self.repository.create_note(note_id=note_id)
        payload = revision_payload({'markdown': '仅合成旧正文', 'source': {'attribution': 'unknown'}})
        origin = {'source_status': 'PENDING', 'source_generation': 0, 'title': '合成课程 P' + str(page),
                  'resume_reason': 'evidence_unavailable'}
        details = {'form': {'video_url': 'https://www.bilibili.com/video/BVsynthetic?p=' + str(page),
                            'platform': 'bilibili', 'model_name': '旧模型仅用于详情', 'extras': '不应进冷列表的合成备注'},
                   'audio_meta': {'title': origin['title'], 'cover_url': ''},
                   'transcript': {'full_text': '不应进冷列表的合成转写'}}
        revision_id = 'old-revision-' + str(page)
        with self.repository.database.transaction() as connection:
            connection.execute('INSERT INTO note_revisions(id,note_id,parent,ordinal,payload,digest,run_id,created) '
                               'VALUES(?,?,NULL,1,?,?,NULL,1)',
                               (revision_id, note_id, canonical(payload), digest({'payload': payload, 'resources': []})))
            connection.execute('UPDATE note_records SET head=? WHERE id=?', (revision_id, note_id))
            connection.execute('INSERT INTO note_provenance VALUES(?,?,?,?,?,?,?)',
                               ('synthetic-source', task_id, note_id, 'synthetic-snapshot', 1, canonical(origin), digest(origin)))
            connection.execute('INSERT INTO note_source_details VALUES(?,?,?,?,?)',
                               ('synthetic-source', task_id, 'synthetic-snapshot', canonical(details), digest(details)))
        return note_id, revision_id

    def test_source_cold_list_has_minimal_video_identity_without_source_body(self):
        note_id, revision_id = self.source_note()
        value = self.repository.list()['notes'][0]
        self.assertEqual(value['metadata']['form'], {'video_url': 'https://www.bilibili.com/video/BVsynthetic?p=10', 'platform': 'bilibili'})
        self.assertNotIn('details', value['provenance'])
        encoded = json.dumps(value, ensure_ascii=False)
        self.assertNotIn('不应进冷列表', encoded)
        self.assertNotIn('仅合成旧正文', encoded)
        self.assertEqual(self.repository.get(note_id)['revisions'][0]['payload']['form'], {})
        self.assertEqual(self.repository.get(note_id)['head'], revision_id)

    def test_source_regeneration_keeps_original_id_head_reading_and_membership_until_commit(self):
        note_id, old_revision = self.source_note()
        self.repository.save_groups([{'id': 'original-group', 'name': '原合成组'}],
                                    [{'note_id': note_id, 'group_id': 'original-group', 'position': 7}],
                                    expected_sequence=self.repository.list()['sequence'])
        before = self.repository.get(note_id)
        self.repository.put_attachment('reading', note_id, old_revision, 'markdown', {'schema': 1, 'progress': .4}, operation_id='old-reading')
        original_reading = self.repository.attachments(note_id)['reading']
        run = self.repository.start_run(note_id, {'video_url': 'https://www.bilibili.com/video/BVsynthetic?p=10'}, run_id='fresh-run')
        self.assertEqual(run['note_id'], note_id)
        self.assertEqual(self.repository.run('fresh-run')['base_head'], old_revision)
        self.assertEqual(self.repository.get(note_id)['head'], old_revision)
        self.assertEqual(self.repository.get(note_id)['membership'], before['membership'])
        saved = self.repository.publish('fresh-run', {'markdown': '新的合成正文'})
        after = self.repository.get(note_id)
        self.assertEqual(after['head'], saved['revision_id'])
        self.assertEqual(len(after['revisions']), 2)
        self.assertEqual(after['revisions'][1]['id'], old_revision)
        self.assertEqual(after['provenance']['payload']['source_status'], 'PENDING')
        self.assertEqual(after['membership'], before['membership'])
        self.assertEqual(self.repository.attachments(note_id)['reading'], original_reading)
        self.assertEqual(len(self.repository.list()['notes']), 1)

    def test_source_failed_fresh_run_does_not_change_original_revision_or_evidence(self):
        note_id, revision = self.source_note()
        before = self.repository.get(note_id)
        self.repository.start_run(note_id, {}, run_id='fresh-failed')
        self.repository.set_run_state('fresh-failed', 'failed')
        after = self.repository.get(note_id)
        self.assertEqual(after['head'], revision)
        self.assertEqual(after['revisions'], before['revisions'])
        self.assertEqual(after['provenance'], before['provenance'])

    def test_source_identity_preview_via_actual_asgi_route_has_no_details(self):
        from test_note_repository_routes import RouteTests
        # 仅标准库创建事件循环时暂还原外层禁网；路由宿主在业务导入前重新封闭网络。
        self.network.stop()
        scope = RouteTests()
        ready = False
        try:
            scope.setUp()
            ready = True
            note_id, _ = ViewTests.source_note(scope)
            response = scope.request('GET', 'note-repository/notes')
            self.assertEqual(response.status_code, 200)
            value = response.json()['notes'][0]
            self.assertEqual(value['id'], note_id)
            self.assertEqual(value['metadata']['form']['platform'], 'bilibili')
            self.assertNotIn('不应进冷列表', response.text)
            self.assertIsNone(value['run'])
        finally:
            try:
                if ready:
                    scope.tearDown()
            finally:
                scope.doCleanups()
                self.network.start()

    def load(self, name):
        path = Path(__file__).resolve().parents[1] / "app/services" / (name + ".py")
        spec = importlib.util.spec_from_file_location("isolated_" + name, path)
        module = importlib.util.module_from_spec(spec)
        # dataclass在导入时只查询当前合成模块，不接触app入口。
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        return module

    def test_lightweight_state_has_stable_revision_token_without_decoding_body(self):
        self.note_run()
        saved = self.publish()
        snapshots = self.load("task_state_snapshot")
        state = snapshots.task_state_snapshot("note-1", None, self.root / "not-a-result-directory", repository=self.repository)
        self.assertEqual(state["result_token"], saved["revision_id"])
        self.assertNotIn("markdown", state)
        self.assertEqual(state["status"], "SUCCESS")

    def test_failed_new_run_keeps_readable_previous_knowledge_with_its_actual_generation(self):
        self.note_run()
        self.publish()
        self.repository.start_run("note-1", {"model_name": "synthetic"}, run_id="run-2")
        self.repository.set_run_state("run-2", "failed")
        views = self.load("chat_result_snapshot")
        value = views.read_result_snapshot("note-1", repository=self.repository)
        self.assertEqual(value.generation, 1)
        self.assertIn("合成正文", value.data["markdown"])
        self.assertTrue(value.knowledge_token.startswith("nr1:"))

    def test_head_change_invalidates_live_knowledge_but_explicit_old_revision_stays_fixed(self):
        self.note_run()
        first = self.publish()
        views = self.load("chat_result_snapshot")
        current = views.read_result_snapshot("note-1", repository=self.repository)
        pinned = views.read_result_snapshot("note-1", repository=self.repository, revision_id=first["revision_id"])
        self.repository.start_run("note-1", {}, run_id="run-2")
        self.publish(run_id="run-2", text="第二份合成修订")
        with self.assertRaises(views.ChatKnowledgeError):
            current.ensure_current()
        self.assertEqual(pinned.ensure_current().knowledge_token, pinned.knowledge_token)

    def test_tampered_revision_is_not_mistaken_for_readable_saved_knowledge(self):
        self.note_run()
        self.publish()
        with self.repository.database.transaction() as connection:
            connection.execute("UPDATE note_revisions SET payload=?", ('{"markdown":"篡改"}',))
        with self.assertRaisesRegex(RepositoryError, "revision_integrity"):
            self.repository.get("note-1")
        views = self.load("chat_result_snapshot")
        with self.assertRaises(views.ChatKnowledgeError):
            views.read_result_snapshot("note-1", repository=self.repository)

    def test_attachment_receipt_resolves_response_loss_without_second_version(self):
        self.note_run()
        revision = self.publish()["revision_id"]
        first = self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 1}, operation_id="read-1")
        replay = self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 1}, operation_id="read-1")
        self.assertEqual(first, replay)
        self.assertEqual(first["version"], 1)
        with self.assertRaisesRegex(RepositoryError, "idempotency_conflict"):
            self.repository.put_attachment("reading", "note-1", revision, "markdown", {"offset": 2}, operation_id="read-1")
