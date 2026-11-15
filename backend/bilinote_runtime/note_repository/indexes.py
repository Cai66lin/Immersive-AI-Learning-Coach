"""派生索引的逐笔记清理登记；不把索引条目数当作物理空间释放。"""

from contextlib import closing

from .contracts import RepositoryError


def trim_indexes(repository):
    with closing(repository.database.connect()) as connection:
        pending = [row[0] for row in connection.execute("SELECT note_id FROM note_index_cleanup WHERE state='ready' ORDER BY note_id")]
    removed, unconfirmed = [], []
    for note_id in pending:
        if repository.index_cleanup is None:
            unconfirmed.append({'id': note_id, 'error': 'index_cleanup_unavailable'})
            continue
        try:
            # 索引是派生缓存，业务删除先有持久登记；失败或进程中断后仅重核此项。
            repository.index_cleanup(note_id)
            with repository.database.transaction() as connection:
                connection.execute("DELETE FROM note_index_cleanup WHERE note_id=?", (note_id,))
            removed.append(note_id)
        except RepositoryError as error:
            unconfirmed.append({'id': note_id, 'error': error.code})
        except Exception:
            unconfirmed.append({'id': note_id, 'error': 'index_cleanup_unconfirmed'})
    return {'removed_index_notes': removed, 'unconfirmed': unconfirmed}
