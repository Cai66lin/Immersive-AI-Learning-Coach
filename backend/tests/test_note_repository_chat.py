"""问答正文与清空收据持久化；旧包及迟到回复不能绕过本地删除选择。"""

import io

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository import NoteRepository
from bilinote_runtime.note_repository.archive import Archives
from bilinote_runtime.note_repository.importer import Imports


class ChatTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.note_run()
        self.revision = self.publish()["revision_id"]
        self.repository.append_message("note-1", self.revision, "conversation-1", "message-1", {"role": "user", "content": "合成问题"})

    def test_clear_removes_bodies_preserves_draft_and_blocks_old_conversation_reply(self):
        self.repository.put_attachment("drafts", "note-1", self.revision, "chat", {"text": "保留未发送草稿", "excluded": ["message-1"]})
        result = self.repository.clear_chat("note-1", operation_id="clear-1")
        self.assertTrue(result["saved"])
        saved = self.repository.attachments("note-1")
        self.assertFalse(saved["messages"])
        self.assertFalse(saved["conversations"])
        self.assertEqual(saved["drafts"][0]["value"], {"text": "保留未发送草稿", "excluded": []})
        with self.assertRaisesRegex(RepositoryError, "conversation_deleted"):
            self.repository.append_message("note-1", self.revision, "conversation-1", "late-answer", {"role": "assistant", "content": "迟到回答"})

    def test_clear_receipt_replay_does_not_clear_new_conversation(self):
        first = self.repository.clear_chat("note-1", operation_id="clear-1")
        self.repository.append_message("note-1", self.revision, "conversation-2", "message-2", {"role": "user", "content": "新问题"})
        self.assertEqual(first, self.repository.clear_chat("note-1", operation_id="clear-1"))
        self.assertEqual(len(self.repository.attachments("note-1")["messages"]), 1)

    def roundtrip(self, destination, operation_id):
        exported = Archives(self.repository).export()
        importer = Imports(destination)
        importer.create(operation_id)
        with Archives(self.repository).artifact(exported["id"]).open("rb") as stream:
            importer.upload(operation_id, stream)
        prepared = importer.preflight(operation_id)
        importer.publish(operation_id)
        return prepared

    def test_old_backup_does_not_resurrect_locally_cleared_chat(self):
        destination = NoteRepository(self.root / "destination", free_bytes=lambda: 20 * 1024 ** 3)
        self.roundtrip(destination, "import-1")
        destination.clear_chat("note-1", operation_id="local-clear")
        prepared = self.roundtrip(destination, "import-2")
        self.assertTrue(any(row["family"] == "conversations" for row in prepared["progress"]["conflicts"]))
        self.assertFalse(destination.attachments("note-1")["messages"])

    def test_incoming_chat_deletion_does_not_silently_clear_local_chat(self):
        destination = NoteRepository(self.root / "destination", free_bytes=lambda: 20 * 1024 ** 3)
        self.roundtrip(destination, "import-1")
        self.repository.clear_chat("note-1", operation_id="source-clear")
        prepared = self.roundtrip(destination, "import-2")
        self.assertTrue(any(row["family"] == "receipts" for row in prepared["progress"]["conflicts"]))
        self.assertEqual(len(destination.attachments("note-1")["messages"]), 1)
        destination.append_message("note-1", self.revision, "conversation-1", "new-reply", {"role": "assistant", "content": "本地仍可继续"})

    def test_valid_long_identity_does_not_break_internal_deletion_receipt(self):
        conversation_id = "c" * 200
        self.repository.append_message("note-1", self.revision, conversation_id, "long-message", {"role": "user", "content": "合成"})
        self.assertTrue(self.repository.clear_chat("note-1", operation_id="clear-long")["saved"])
