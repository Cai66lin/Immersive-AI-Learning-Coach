"""可信启动选择唯一权威；运行上下文不会回退到旧历史或结果文件。"""

import os
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .contracts import RepositoryError, identity, storage_key
from .paths import safe_path


STORAGE_KEY = "BILINOTE_NOTE_STORAGE"
_current = ContextVar("note_repository_run", default=None)


def storage_enabled(environ=None):
    value = (os.environ if environ is None else environ).get(STORAGE_KEY, "legacy")
    if value not in ("legacy", "repository-v1"):
        raise RepositoryError("invalid_storage_mode")
    return value == "repository-v1"


@dataclass(frozen=True)
class RunBinding:
    repository: object
    run_id: str

    @property
    def workspace(self):
        path = safe_path(self.repository.root, "work", "runs", storage_key(self.run_id))
        path.mkdir(parents=True, exist_ok=True)
        return path


def current_run(*, required=False):
    value = _current.get()
    if required and value is None:
        raise RepositoryError("run_context_required")
    return value


@contextmanager
def bind_run(repository, run_id):
    repository.run(identity(run_id))
    token = _current.set(RunBinding(repository, run_id))
    try:
        yield _current.get()
    finally:
        _current.reset(token)
