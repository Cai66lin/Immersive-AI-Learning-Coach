"""生成历史的单一权威仓库；导入本包不会打开或创建运行数据。"""

from .contracts import RepositoryError
from .repository import NoteRepository

__all__ = ["NoteRepository", "RepositoryError"]
