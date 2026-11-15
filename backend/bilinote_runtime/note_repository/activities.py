"""本进程笔记写入租约：先阻止新活动，再等待已发活动持久保存。"""

import threading
from contextlib import closing, contextmanager
from contextvars import ContextVar

from .contracts import RepositoryError, identity


class NoteActivities:
    def __init__(self, repository):
        self.repository = repository
        self.guard = threading.RLock()
        self.counts = {}
        self.current = ContextVar("note_activity", default=())
        self.accepting = True

    def owns(self, note_id):
        return note_id in self.current.get()

    def busy(self, note_id):
        return self.counts.get(note_id, 0) > 0

    @contextmanager
    def operation(self, note_id):
        note_id = identity(note_id)
        with self.guard:
            if not self.accepting:
                raise RepositoryError("repository_closing")
            with closing(self.repository.database.connect()) as connection:
                self.repository._writable(connection, note_id)
            self.counts[note_id] = self.counts.get(note_id, 0) + 1
        token = self.current.set((*self.current.get(), note_id))
        try:
            yield
        finally:
            self.current.reset(token)
            with self.guard:
                self.counts[note_id] -= 1
                if not self.counts[note_id]:
                    del self.counts[note_id]
