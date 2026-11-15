"""所有资源路径均来自受管身份，HTTP输入不能指定仓库根。"""

import os
import stat
from pathlib import Path

from .contracts import RepositoryError


def safe_path(root, *parts):
    root = Path(root).absolute()
    candidate = root.joinpath(*parts).absolute()
    try:
        candidate.relative_to(root)
        if ".." in candidate.parts:
            raise ValueError()
        for path in (candidate, *candidate.parents):
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError()
        candidate.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        raise RepositoryError("path_denied", 422) from None
    return candidate


def sync_directory(path):
    """支持目录同步的平台显式落盘；Windows依赖文件同步及后续恢复核验。"""
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
