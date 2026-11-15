"""原媒体归档为明确选择；待续作资源不因默认不归档提前释放。"""

from contextlib import closing

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run
from bilinote_runtime.note_repository.stages import StageLedger
from bilinote_runtime.note_repository.archive import Archives


class MediaTests(RepositoryCase):
    def prepare_media(self, archive=False):
        self.repository.create_note(note_id="note-1")
        self.repository.start_run("note-1", {"archive_media": archive}, run_id="run-1")
        with bind_run(self.repository, "run-1") as binding:
            path = binding.workspace / "synthetic.mp4"
            path.write_bytes(b"synthetic-raw-video")
            StageLedger(binding).run("media", lambda: {"video_path": str(path)}, artifacts=lambda: [(path, "postprocess")])
        with closing(self.repository.database.connect()) as connection:
            return connection.execute("SELECT id FROM note_resources").fetchone()[0]

    def test_unfinished_media_is_protected_even_without_long_term_archive(self):
        resource = self.prepare_media()
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        exported = Archives(self.repository).export()
        self.assertEqual(exported["result"]["counts"]["resources"], 1)

    def test_finished_media_without_archive_is_collectable_but_not_claimed_in_complete_package(self):
        resource = self.prepare_media()
        self.publish()
        self.assertEqual(self.repository.resources.collect(before=10 ** 20)[0]["id"], resource)
        result = Archives(self.repository).export()
        self.assertEqual(result["result"]["counts"]["resources"], 0)

    def test_explicit_archive_keeps_original_but_results_package_excludes_it(self):
        self.prepare_media(archive=True)
        self.publish()
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.assertEqual(Archives(self.repository).export()["result"]["counts"]["resources"], 1)
        self.assertEqual(Archives(self.repository).export(profile="results")["result"]["counts"]["resources"], 0)

    def test_partial_screenshot_work_keeps_media_without_opt_in(self):
        self.prepare_media()
        self.repository.publish("run-1", {"markdown": "合成已有成果", "completion": {"status": "partial", "failed": 1}})
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.assertEqual(Archives(self.repository).export()["result"]["counts"]["resources"], 1)

    def test_missing_pending_stage_resource_is_not_accepted_as_optional_media(self):
        self.prepare_media()
        with self.repository.database.transaction() as connection:
            connection.execute("DELETE FROM note_resource_refs WHERE owner_kind='run'")
        self.repository.resources.collect(before=10 ** 20)
        with self.assertRaisesRegex(RepositoryError, "stage_resource_missing"):
            Archives(self.repository).export()
