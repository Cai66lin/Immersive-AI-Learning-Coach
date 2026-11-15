"""只核对有持久准备意图的实体；未知磁盘文件不猜归属或自动删除。"""

from contextlib import closing

from .contracts import RepositoryError, identity
from .paths import safe_path


def recover_preparations(resources, *, exclusive=False):
    if exclusive is not True:
        raise RepositoryError('exclusive_ownership_required')
    with closing(resources.database.connect()) as connection:
        pending = [dict(row) for row in connection.execute('SELECT * FROM note_resource_preparations ORDER BY id')]
    for row in pending:
        staging = safe_path(resources.root, 'staging', identity(row['id']))
        with resources.database.write_lock:
            if row['resource_id']:
                resource_id = identity(row['resource_id'])
                target = safe_path(resources.root, 'objects', resource_id[:2], resource_id)
                if target.exists():
                    resources.verify_path(target, resource_id, row['bytes'])
                    with resources.database.transaction() as connection:
                        current = connection.execute('SELECT * FROM note_resources WHERE id=?', (resource_id,)).fetchone()
                        if current and (current['state'] != 'ready' or current['bytes'] != row['bytes']):
                            raise RepositoryError('resource_conflict')
                        if current is None:
                            import time
                            connection.execute('INSERT INTO note_resources VALUES(?,?,?,?,?,?,?)',
                                (resource_id, resource_id, row['bytes'], target.relative_to(resources.root).as_posix(), row['mime'], 'ready', time.time()))
                        if row['owner_kind'] in ('run', 'operation', 'upload'):
                            table = {'run': 'note_runs', 'operation': 'note_operations', 'upload': 'note_uploads'}[row['owner_kind']]
                            if connection.execute(f'SELECT 1 FROM {table} WHERE id=?', (row['owner_id'],)).fetchone():
                                connection.execute("INSERT OR IGNORE INTO note_resource_refs VALUES(?,?,?,'required')",
                                                   (row['owner_kind'], row['owner_id'], resource_id))
            if staging.exists():
                if not staging.is_file() or staging.stat().st_nlink > 1:
                    raise RepositoryError('resource_not_exclusive')
                staging.unlink()
            with resources.database.transaction() as connection:
                connection.execute('DELETE FROM note_resource_preparations WHERE id=?', (row['id'],))
    return len(pending)
