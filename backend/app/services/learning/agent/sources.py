"""选定MD副本的版本、来源与完整分片；从不通过请求接收本机任意路径。"""

from __future__ import annotations

import hashlib
from pathlib import Path
import stat

from .contracts import AgentError, identity


class Catalogue:
    def summary_resources(self, sources):
        return {}

    def __init__(self, root: Path, allowed_root: Path):
        self.root = Path(root).absolute()
        self.root.resolve().relative_to(Path(allowed_root).resolve())
        self.paths = {}
        for path in sorted(self.root.rglob('*.md')):
            for parent in (path, *path.parents):
                if parent.parent == parent:
                    break
                info = parent.lstat()
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise AgentError('source_denied')
            path.resolve().relative_to(self.root.resolve())
            identifier = identity(path.relative_to(self.root).as_posix())[:24]
            self.paths[identifier] = path

    def catalogue(self) -> list[dict]:
        return [self._describe(identifier) for identifier in self.paths]

    def _describe(self, identifier: str) -> dict:
        try:
            path = self.paths[identifier]
        except KeyError:
            raise AgentError('source_denied') from None
        self._check_path(path)
        raw = path.read_bytes()
        raw.decode('utf-8-sig', errors='strict')
        return {'id': identifier, 'title': path.stem,
                'revision': hashlib.sha256(raw).hexdigest()}

    def snapshot(self, identifiers: list[str]) -> list[dict]:
        if not identifiers or len(identifiers) != len(set(identifiers)):
            raise AgentError('source_denied')
        return [self._describe(identifier) for identifier in identifiers]

    def ensure(self, snapshot: list[dict]) -> None:
        if not snapshot:
            raise AgentError('source_denied')
        for source in snapshot:
            if self._describe(source['id']) != source:
                raise AgentError('source_changed')

    def read(self, source: dict) -> str:
        if source['id'] not in self.paths:
            raise AgentError('source_denied')
        path = self.paths[source['id']]
        self._check_path(path)
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != source['revision'] or path.stem != source['title']:
            raise AgentError('source_changed')
        return raw.decode('utf-8-sig', errors='strict')

    def _check_path(self, path: Path) -> None:
        for parent in (path, *path.parents):
            if parent.parent == parent:
                break
            info = parent.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise AgentError('source_denied')
        path.resolve().relative_to(self.root.resolve())

    def analysis_sections(self, snapshot: list[dict], max_chars: int | None = None) -> list[dict]:
        """完整源文或连续分片；容量来自模型配置，字符估算不冒称精确token。"""
        self.ensure(snapshot)
        sections = []
        for source in snapshot:
            body = self.read(source)
            width = max_chars or max(1, len(body))
            for start in range(0, max(1, len(body)), width):
                end = min(start + width, len(body))
                sections.append({**source, 'section_id': identity([source['id'], source['revision'], start, end]),
                                 'start': start, 'end': end, 'text': body[start:end],
                                 'line_start': body.count('\n', 0, start) + 1})
        return sections


def token_fragments(body: str, tokenizer, limit: int = 512) -> list[dict]:
    """按实际Embedding分词容量分片，保留原文字符区间和行号，不截去尾部。"""
    if not body:
        return []
    tokenizer.no_truncation()
    tokenizer.no_padding()
    offsets = tokenizer.encode(body, add_special_tokens=False).offsets
    if not offsets:
        return [{'start': 0, 'end': len(body), 'text': body, 'line_start': 1}]
    result = []
    index, start = 0, 0
    while index < len(offsets):
        stop = min(len(offsets), index + limit)
        while stop > index:
            end = len(body) if stop == len(offsets) else offsets[stop][0]
            if end > start and len(tokenizer.encode('passage: ' + body[start:end]).ids) <= limit:
                break
            stop -= 1
        if stop == index:
            raise AgentError('embedding_capacity')
        result.append({'start': start, 'end': end, 'text': body[start:end],
                       'line_start': body.count('\n', 0, start) + 1})
        index, start = stop, end
    if ''.join(item['text'] for item in result) != body:
        raise AgentError('source_coverage')
    return result
