"""只处理可证实归属的项目文件；共享、外部与未知资料保持原处。"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import unquote, urlsplit, parse_qs
from .contracts import TrashError, identifier
from .inventory import is_reparse, safe_ancestors

IMAGE = re.compile(r"(?<![\w:/])(?:https?://(?:localhost|127\.0\.0\.1)(?::\d+)?)?/static/screenshots/[^\s<>\"'()\[\]]+")
MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".m4a", ".mp3", ".wav", ".aac", ".ogg", ".flac", ".jpg", ".png", ".jpeg", ".webp"}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def image_relative(value):
    path = unquote(urlsplit(value).path)
    if not path.startswith("/static/screenshots/") or "\\" in path or ".." in PurePosixPath(path).parts:
        raise TrashError("path_denied")
    if Path(path).suffix.lower() not in MEDIA_SUFFIXES:
        raise TrashError("path_denied")
    return "backend" + path


def image_refs(value):
    found = set()
    for text in strings(value):
        for match in IMAGE.finditer(text):
            found.add(image_relative(match.group(0)))
    return found


class Assets:
    def __init__(self, root):
        self.root = Path(os.path.abspath(root))
        self.history_assets = None
        if not safe_ancestors(self.root):
            raise TrashError("path_denied")

    def path(self, relative):
        candidate = Path(os.path.abspath(self.root / relative))
        if not candidate.is_relative_to(self.root) or ".." in Path(relative).parts or not safe_ancestors(candidate):
            raise TrashError("path_denied")
        return candidate

    @staticmethod
    def fingerprint(path):
        info = path.lstat()
        if is_reparse(info) or not stat.S_ISREG(info.st_mode):
            raise TrashError("path_denied")
        return {"bytes": info.st_size, "mtime_ns": info.st_mtime_ns,
                "device": info.st_dev, "inode": info.st_ino, "links": info.st_nlink}

    def matches(self, path, asset):
        current = self.fingerprint(path)
        return all(current[name] == asset[name] for name in ("bytes", "mtime_ns", "device", "inode"))

    def source_references(self):
        """项目来源快照全部保守保留；不打开课程私有Store或检查点。"""
        images = set()
        root = self.path("sources")
        if not root.exists():
            return images
        pending = [root]
        while pending:
            current = pending.pop()
            if not safe_ancestors(current):
                raise TrashError("references_incomplete")
            for path in current.iterdir():
                info = path.lstat()
                if is_reparse(info):
                    raise TrashError("references_incomplete")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(info.st_mode) and path.suffix.lower() == ".md":
                    images.update(image_refs(path.read_text(encoding="utf-8")))
        return images

    def protections(self, references, task_id):
        if not references["complete"]:
            raise TrashError("references_incomplete")
        protected = self.source_references()
        if self.history_assets:
            protected.update(self.history_assets(task_id, others=True))
        videos = set()
        for task in references["tasks"]:
            if task["id"] == task_id:
                continue
            for image in task["images"]:
                protected.update(image_refs(image))
            videos.update(task["video_ids"])
            # 后台可能已写成下一版本，前端尚未来得及同步。
            result = self.path("backend/note_results/" + identifier(task["id"]) + ".json")
            if result.exists():
                try:
                    protected.update(image_refs(json.loads(result.read_text(encoding="utf-8"))))
                except (ValueError, UnicodeError, OSError):
                    raise TrashError("references_incomplete") from None
        return protected, videos

    def plan(self, snapshot, references):
        task_id = snapshot["task"]["id"]
        protected, videos = self.protections(references, task_id)
        candidates = set()
        if self.history_assets:
            candidates.update(self.history_assets(task_id))
        retained = []
        suffixes = (".json", ".status.json", "_audio.json", "_transcript.json", "_markdown.md", ".gpt.checkpoint.json")
        for suffix in suffixes:
            relative = "backend/note_results/" + task_id + suffix
            path = self.path(relative)
            if path.exists():
                candidates.add(relative)
                if suffix in (".json", "_audio.json"):
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                        candidates.update(image_refs(data))
                    except (ValueError, UnicodeError, OSError):
                        raise TrashError("references_incomplete") from None
        candidates.update(image_refs(snapshot))
        video_id = (snapshot["task"].get("audioMeta") or {}).get("video_id")
        if isinstance(video_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]+", video_id):
            task = snapshot["task"]
            media_key = video_id
            form = task.get("formData") or {}
            if form.get("platform") == "bilibili":
                query = parse_qs(urlsplit(form.get("video_url", "")).query)
                part = query.get("p", ["1"])[0]
                if not part.isdigit():
                    raise TrashError("references_incomplete")
                if int(part) > 1:
                    media_key = video_id + "_p" + str(int(part))
            data_dir = self.path("backend/data")
            if data_dir.exists() and form.get("platform") != "local":
                for path in data_dir.iterdir():
                    if path.stem == media_key and path.suffix.lower() in MEDIA_SUFFIXES:
                        relative = path.relative_to(self.root).as_posix()
                        if video_id in videos:
                            retained.append({"path": relative, "reason": "shared_video"})
                        else:
                            candidates.add(relative)
        for folder in ("backend/note_results", "backend/note_results/.task_checkpoints"):
            parent = self.path(folder)
            if parent.exists():
                prefix = hashlib.sha256(task_id.encode("utf-8")).hexdigest() + "_g"
                for path in parent.iterdir():
                    if re.fullmatch(re.escape(prefix) + r"\d+(?:\.gpt\.checkpoint)?\.json", path.name):
                        candidates.add(path.relative_to(self.root).as_posix())
        assets = []
        for relative in sorted(candidates):
            path = self.path(relative)
            if not path.exists():
                continue
            info = self.fingerprint(path)
            if relative in protected or info["links"] > 1:
                retained.append({"path": relative, "reason": "shared_reference" if relative in protected else "multiple_links"})
                continue
            assets.append({"path": relative, **info, "state": "planned",
                           "stored": hashlib.sha256(relative.encode("utf-8")).hexdigest() + path.suffix})
        return assets, retained

    def staging(self, repository, operation_id, asset):
        path = repository.item_dir(operation_id) / "assets" / asset["stored"]
        if not safe_ancestors(path):
            raise TrashError("path_denied")
        return path

    def move(self, repository, operation_id, asset):
        original = self.path(asset["path"])
        stored = self.staging(repository, operation_id, asset)
        if stored.exists():
            if original.exists() or not self.matches(stored, asset):
                raise TrashError("file_conflict")
            return
        if not original.exists() or not self.matches(original, asset):
            raise TrashError("file_changed")
        stored.parent.mkdir(parents=True, exist_ok=True)
        original.replace(stored)

    def restore(self, repository, operation_id, asset):
        original = self.path(asset["path"])
        stored = self.staging(repository, operation_id, asset)
        if original.exists():
            if stored.exists() or not self.matches(original, asset):
                raise TrashError("file_conflict")
            return
        if not stored.exists() or not self.matches(stored, asset):
            raise TrashError("file_missing")
        original.parent.mkdir(parents=True, exist_ok=True)
        stored.replace(original)
