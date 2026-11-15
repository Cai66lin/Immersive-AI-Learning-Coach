"""只清理由提交或清空收据确认可重建的运行暂存，不遍历其他数据目录。"""

import os
from contextlib import closing

from .contracts import RepositoryError, storage_key
from .paths import safe_path


class Workspaces:
    def __init__(self, repository):
        self.repository = repository

    def trim(self):
        repository = self.repository
        removed, errors = 0, []
        with repository.activities.guard, repository.database.write_lock:
            with closing(repository.database.connect()) as connection:
                rows = connection.execute("SELECT * FROM note_workspace_cleanup WHERE state='ready'").fetchall()
                has_jobs = connection.execute("SELECT 1 FROM sqlite_master WHERE name='jobs' AND type='table'").fetchone() is not None
            for row in rows:
                if repository.activities.busy(row['note_id']):
                    continue
                with closing(repository.database.connect()) as connection:
                    if has_jobs and connection.execute("SELECT 1 FROM jobs WHERE task_id=? AND state IN ('queued','running','interrupted')", (row['note_id'],)).fetchone():
                        continue
                try:
                    target = safe_path(repository.root, 'work', 'runs', storage_key(row['run_id']))
                    files, directories = [], []
                    if target.exists():
                        if not target.is_dir():
                            raise RepositoryError('path_denied')
                        # 先核对整棵精确暂存树；重解析点或硬链接不被当成普通自建样例清掉。
                        for folder, names, filenames in os.walk(target, followlinks=False):
                            current = safe_path(target, *os.path.relpath(folder, target).split(os.sep))
                            directories.append(current)
                            for name in names:
                                safe_path(current, name)
                            for name in filenames:
                                path = safe_path(current, name)
                                if not path.is_file() or path.stat().st_nlink > 1:
                                    raise RepositoryError('path_denied')
                                files.append(path)
                        for path in files:
                            checked = safe_path(target, *path.relative_to(target).parts)
                            size = checked.stat().st_size
                            checked.unlink()
                            removed += size
                        for path in reversed(directories):
                            safe_path(target, *path.relative_to(target).parts).rmdir()
                    with repository.database.transaction() as connection:
                        connection.execute("UPDATE note_workspace_cleanup SET state='completed' WHERE run_id=?", (row['run_id'],))
                except RepositoryError as error:
                    errors.append({'id': row['run_id'], 'error': error.code})
                except OSError:
                    errors.append({'id': row['run_id'], 'error': 'temporary_cleanup_unconfirmed'})
        return {'deleted_file_bytes': removed, 'unconfirmed': errors}
