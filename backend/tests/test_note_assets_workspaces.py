"""只清理有确定提交／清空记录的精确运行暂存，原片和恢复资源不随之删除。"""

from pathlib import Path

from note_repository_test_support import RepositoryCase
from bilinote_runtime.note_repository.binding import bind_run
from bilinote_runtime.note_repository.contracts import storage_key
from bilinote_runtime.note_repository.stages import StageLedger
from bilinote_runtime.note_repository.workspaces import Workspaces


class WorkspaceTests(RepositoryCase):
    def test_committed_work_is_reconstructible_and_external_source_is_untouched(self):
        self.note_run()
        outside = self.root / 'user-original.mp4'
        outside.write_bytes(b'original')
        with bind_run(self.repository, 'run-1') as binding:
            scratch = binding.workspace
            source = scratch / 'media.mp4'
            source.write_bytes(outside.read_bytes())
            StageLedger(binding).run('media', lambda: {'video_path': str(source)}, artifacts=lambda: [(source, 'postprocess')])
        self.publish()
        result = Workspaces(self.repository).trim()
        self.assertEqual(result['deleted_file_bytes'], len(b'original'))
        self.assertFalse(scratch.exists())
        self.assertTrue(outside.is_file())

    def test_unfinished_workspace_and_live_activity_are_not_trimmed(self):
        self.note_run()
        with bind_run(self.repository, 'run-1') as binding:
            file = binding.workspace / 'pending.txt'
            file.write_text('合成未提交输入', encoding='utf-8')
            self.assertEqual(Workspaces(self.repository).trim()['deleted_file_bytes'], 0)
            self.publish()
            with self.repository.activities.operation('note-1'):
                self.assertEqual(Workspaces(self.repository).trim()['deleted_file_bytes'], 0)
            self.assertTrue(file.is_file())
        self.assertGreater(Workspaces(self.repository).trim()['deleted_file_bytes'], 0)

    def test_protocol_id_is_not_used_as_windows_device_or_alternate_stream_path(self):
        self.repository.create_note(note_id='note-1')
        self.repository.start_run('note-1', {}, run_id='CON:stream')
        with bind_run(self.repository, 'CON:stream') as binding:
            self.assertEqual(binding.workspace.name, storage_key('CON:stream'))
            self.assertEqual(len(binding.workspace.name), 64)
            self.assertTrue(binding.workspace.is_relative_to(self.root))
