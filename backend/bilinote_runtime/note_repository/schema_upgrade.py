"""仅对已识别的新仓库结构事务升级，失败不重建或清空。"""

import re

from .contracts import FORMAT, RepositoryError
from .provenance import SOURCE_SCHEMA


def upgrade_schema(connection, schema):
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2):
        raise RepositoryError("schema_not_supported")
    existing = connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    if version == 0 and existing:
        raise RepositoryError("foreign_database")
    if version:
        try:
            row = connection.execute("SELECT value FROM repository_meta WHERE key='format'").fetchone()
        except Exception:
            raise RepositoryError("schema_not_supported") from None
        if row is None or row[0] != FORMAT:
            raise RepositoryError("schema_not_supported")
        # 已有版本缺表或结构漂移不能用CREATE IF NOT EXISTS悄悄“补成空库”。
        expected = schema + (SOURCE_SCHEMA if version == 2 else '')
        for statement in expected.split(';'):
            found = re.match(r'\s*CREATE TABLE IF NOT EXISTS (\w+)', statement)
            if not found:
                continue
            actual = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (found[1],)).fetchone()
            normalize = lambda value: re.sub(r'\s+', '', value.lower().replace('if not exists ', ''))
            if actual is None or normalize(actual[0]) != normalize(statement):
                raise RepositoryError('schema_not_supported')
    connection.execute("BEGIN IMMEDIATE")
    try:
        for statement in (schema + SOURCE_SCHEMA).split(";"):
            if statement.strip():
                connection.execute(statement)
        connection.execute("INSERT OR IGNORE INTO repository_meta VALUES('format',?)", (FORMAT,))
        connection.execute("INSERT OR IGNORE INTO repository_meta VALUES('sequence','0')")
        connection.execute("PRAGMA user_version=2")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
