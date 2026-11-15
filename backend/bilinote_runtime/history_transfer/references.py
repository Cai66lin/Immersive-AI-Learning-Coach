"""仅解析许可的本地资源引用；外链保持，不探测网络或任意磁盘。"""

import hashlib
import re
import stat
from pathlib import Path
from urllib.parse import unquote, urlsplit

from bilinote_runtime.profile import checked_path
from bilinote_runtime.snapshots import SnapshotError


IMAGE = re.compile(r'''(?:https?://[^\s<>"'()\[\]]+)?/static/screenshots/[^\s<>"'()\[\]]+''', re.I)
ROOTS = {'note_results', 'data', 'static', 'uploads'}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)


def image_paths(value):
    paths = set()
    for text in strings(value):
        for match in IMAGE.finditer(text):
            parsed = urlsplit(match.group(0))
            if parsed.netloc and parsed.hostname not in ('localhost', '127.0.0.1'):
                continue
            if parsed.netloc and parsed.port not in (None, 8483):
                raise SnapshotError('image_source_not_supported')
            path = unquote(parsed.path)
            if (not re.fullmatch(r'/static/screenshots/[\w./-]+\.(?:png|jpe?g|gif|webp)', path, re.I)
                    or '..' in path.split('/') or '\\' in path):
                raise SnapshotError('image_path_denied')
            paths.add(path)
    return paths


def relative_file(value):
    if not isinstance(value, str) or '\\' in value or ':' in value:
        raise SnapshotError('transfer_path_denied')
    parts = value.split('/')
    if not parts or parts[0] not in ROOTS or any(part in ('', '.', '..') for part in parts):
        raise SnapshotError('transfer_path_denied')
    if parts[0] == 'static' and (len(parts) < 3 or parts[1] != 'screenshots'):
        raise SnapshotError('transfer_path_denied')
    # 队列通过受控行读取，绝不作为普通缓存文件打包。
    if any(part.lower().endswith(('.sqlite3', '.sqlite3-wal', '.sqlite3-shm', '.db', '.env'))
           or any(word in part.lower() for word in ('cookie', 'credential')) for part in parts):
        raise SnapshotError('transfer_path_denied')
    return value


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def regular(root, relative):
    path = checked_path(root, relative_file(relative))
    if not path.is_file():
        raise SnapshotError('transfer_file_missing')
    return path


def optional_image(root, image):
    """仅精确路径不存在可作为缺图；权限、目录、重解析点均不降级。"""
    if image_paths(image) != {image}:
        raise SnapshotError('image_path_denied')
    path = checked_path(root, relative_file(image.lstrip('/')))
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise SnapshotError('transfer_path_denied')
    return path


def relocate(value, mapping, source_root=None, target_root=None):
    """仅替换已验收的完整路径及本机配图地址，不按子串改写正文。"""
    if isinstance(value, str):
        if value in mapping:
            return mapping[value]
        if source_root is not None and target_root is not None and Path(value).is_absolute():
            try:
                relative = Path(value).relative_to(Path(source_root)).as_posix()
            except ValueError:
                raise SnapshotError('transfer_external_file') from None
            else:
                return str(checked_path(target_root, 'backend', relative_file(relative)))
        return re.sub(r'https?://(?:localhost|127\.0\.0\.1):8483(?=/static/screenshots/)', '', value)
    if isinstance(value, list):
        return [relocate(item, mapping, source_root, target_root) for item in value]
    if isinstance(value, dict):
        return {key: relocate(item, mapping, source_root, target_root) for key, item in value.items()}
    return value
