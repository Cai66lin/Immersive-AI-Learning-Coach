"""纯文件元数据盘点，不打开内容、不判断可删除性。"""
import os
import stat
from pathlib import Path


def is_reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def safe_ancestors(path):
    """只检查祖先属性，不跟随任何目录联接。"""
    path = Path(os.path.abspath(path))
    for current in (path, *path.parents):
        try:
            if is_reparse(current.lstat()):
                return False
        except FileNotFoundError:
            continue
    return True


def scan_roots(roots):
    summary = {"files": 0, "logical_bytes": 0, "skipped_reparse": 0,
               "skipped_sensitive": 0, "errors": 0, "missing_roots": 0}
    reports = []
    excluded_directories = {"models", "node_modules", "_internal", ".git", "cookies", "config", "settings"}
    for label, value in roots.items():
        root = Path(os.path.abspath(value))
        record = {"label": label, "root": str(root), "state": "scanned", "files": [], "skipped": []}
        reports.append(record)
        if root == Path(root.anchor):
            record["state"] = "boundary_denied"
            summary["errors"] += 1
            continue
        try:
            if not safe_ancestors(root):
                record["state"] = "reparse"
                summary["skipped_reparse"] += 1
                continue
            info = root.lstat()
            if not stat.S_ISDIR(info.st_mode):
                record["state"] = "not_directory"
                summary["errors"] += 1
                continue
        except FileNotFoundError:
            record["state"] = "missing"
            summary["missing_roots"] += 1
            continue
        except OSError:
            record["state"] = "unreadable"
            summary["errors"] += 1
            continue
        pending = [root]
        while pending:
            directory = pending.pop()
            try:
                # 进入子目录前再次检查，拒绝已被替换的目录联接。
                if not safe_ancestors(directory):
                    summary["skipped_reparse"] += 1
                    record["skipped"].append({"path": str(directory.relative_to(root)), "reason": "reparse"})
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        path = Path(entry.path)
                        relative = path.relative_to(root).as_posix()
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if is_reparse(info):
                                summary["skipped_reparse"] += 1
                                record["skipped"].append({"path": relative, "reason": "reparse"})
                            elif stat.S_ISDIR(info.st_mode):
                                if entry.name.lower() in excluded_directories:
                                    summary["skipped_sensitive"] += 1
                                    record["skipped"].append({"path": relative, "reason": "excluded_directory"})
                                else:
                                    pending.append(path)
                            elif stat.S_ISREG(info.st_mode):
                                name = entry.name.lower()
                                if name == ".env" or name.startswith(".env.") or name.endswith(".dpapi"):
                                    summary["skipped_sensitive"] += 1
                                    continue
                                record["files"].append({"path": relative, "bytes": info.st_size,
                                    "mtime_ns": info.st_mtime_ns, "attributes": getattr(info, "st_file_attributes", 0),
                                    "links": info.st_nlink})
                                summary["files"] += 1
                                summary["logical_bytes"] += info.st_size
                        except OSError:
                            summary["errors"] += 1
                            record["skipped"].append({"path": relative, "reason": "unreadable"})
            except OSError:
                summary["errors"] += 1
                record["skipped"].append({"path": str(directory.relative_to(root)), "reason": "unreadable"})
        record["files"].sort(key=lambda item: item["path"])
    return {"format": "bilinote-storage-metadata-v1", "content_read": False,
            "deletion_authorized": False,
            "scope_note": "按文件逻辑大小统计，实际清理空间取决于资源引用。",
            "summary": summary, "roots": reports}
