"""本地上传先完整保存，排队事务接管，受管输入不能指向任意磁盘路径。"""

import importlib.util
import io
from pathlib import Path

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.uploads import Uploads
from bilinote_runtime.note_repository.binding import bind_run


class UploadTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.uploads = Uploads(self.repository)
        path = Path(__file__).resolve().parents[1] / 'app/services/task_queue_repository.py'
        spec = importlib.util.spec_from_file_location('upload_queue', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.queue = module.QueueRepository(self.repository.database.path, note_repository=self.repository)

    def test_upload_uses_opaque_source_not_filename_path_and_unclaimed_input_is_pinned(self):
        result = self.uploads.create(io.BytesIO(b'synthetic-video'), '..\\outside.mp4', 'video/mp4')
        self.assertTrue(result['url'].startswith('note-upload:'))
        self.assertNotIn('outside', result['url'])
        self.assertEqual(self.uploads.list()['uploads'][0]['label'], 'outside.mp4')
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])

    def test_enqueue_claim_is_atomic_and_resume_resolves_only_own_persisted_stage(self):
        source = self.uploads.create(io.BytesIO(b'synthetic-video'), 'input.mp4')['url']
        job = self.queue.enqueue_generation('note-1', {'platform': 'local', 'video_url': source})
        run = self.queue.canonical_run('note-1', job['generation'])
        self.assertFalse(self.uploads.list()['uploads'])
        with bind_run(self.repository, run['id']) as binding:
            restored = Path(Uploads.resolve(binding, source))
            self.assertEqual(restored.read_bytes(), b'synthetic-video')
            self.assertTrue(restored.is_relative_to(binding.workspace))
            with self.assertRaisesRegex(RepositoryError, 'upload_identity_changed'):
                Uploads.resolve(binding, 'note-upload:other')

    def test_failed_queue_transaction_does_not_lose_unclaimed_upload(self):
        uploaded = self.uploads.create(io.BytesIO(b'synthetic-video'), 'input.mp4')
        def fault(point):
            if point == 'stage_before_commit':
                raise OSError('合成排队失败')
        self.repository.fault = fault
        with self.assertRaises(OSError):
            self.queue.enqueue_generation('note-1', {'platform': 'local', 'video_url': uploaded['url']})
        self.assertEqual(len(self.uploads.list()['uploads']), 1)
        self.assertFalse(self.repository.list()['notes'])

    def test_explicit_discard_does_not_remove_claimed_input_or_other_holder(self):
        first = self.uploads.create(io.BytesIO(b'synthetic-video'), 'first.mp4')
        second = self.uploads.create(io.BytesIO(b'synthetic-video'), 'second.mp4')
        self.uploads.discard(first['upload_id'])
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])
        self.queue.enqueue_generation('note-1', {'platform': 'local', 'video_url': second['url']})
        with self.assertRaisesRegex(RepositoryError, 'upload_in_use'):
            self.uploads.discard(second['upload_id'])
        self.assertEqual(self.repository.resources.collect(before=10 ** 20), [])

    def test_incomplete_upload_recovery_releases_only_its_own_holder(self):
        with self.repository.database.transaction() as connection:
            connection.execute("INSERT INTO note_uploads VALUES('unfinished','working',NULL,'.mp4','input',1)")
        self.repository.resources.put(io.BytesIO(b'partial'), owner=('upload', 'unfinished'))
        completed = self.uploads.create(io.BytesIO(b'completed'), 'complete.mp4')
        self.uploads.recover()
        self.assertEqual(self.uploads.list()['uploads'][0]['id'], completed['upload_id'])
        self.assertEqual(len(self.repository.resources.collect(before=10 ** 20)), 1)
