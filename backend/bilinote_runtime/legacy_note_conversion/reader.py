"""只读明确旧目录包，复用原完整校验，不搜索安装目录或加载运行配置。"""

import re
from datetime import datetime
from pathlib import Path

from bilinote_runtime.note_repository.contracts import RepositoryError, digest, require_public_metadata, strict_json
from bilinote_runtime.note_repository.paths import safe_path
from .http_derivation import derive_json_resource


def read_package(folder):
    folder = safe_path(Path(folder))
    if folder.parent.name != 'history-transfer' or folder.parent.parent.name != 'imports':
        raise RepositoryError('legacy_package_location_invalid', 422)
    raw = strict_json(safe_path(folder, 'manifest.json').read_text(encoding='utf-8'))
    require_public_metadata(raw)
    # 旧解析器只存在于离线依赖边界；不读取source_root所声明的原安装目录。
    from bilinote_runtime.history_transfer.package import load
    from bilinote_runtime.snapshots import SnapshotError
    try:
        manifest = load(folder.parents[2], folder.name)
    except (SnapshotError, ValueError):
        raise RepositoryError('legacy_package_invalid', 422) from None
    if manifest != raw:
        raise RepositoryError('legacy_package_changed', 422)
    try:
        if datetime.fromisoformat(manifest['snapshot']['exported_at'].replace('Z', '+00:00')).tzinfo is None:
            raise ValueError()
    except (ValueError, TypeError):
        raise RepositoryError('legacy_snapshot_time_unknown', 422) from None
    for item in manifest['files']:
        path = safe_path(folder, 'blobs', item['sha256'])
        if item['path'].endswith('.json'):
            original = path.read_bytes()
            # 只允许离线衍生边界排除HTTP头；原包摘要及签名仍以原字节核验。
            derive_json_resource(original, source_sha256=item['sha256'], source_bytes=item['bytes'])
            document = strict_json(original)
            if item['path'].endswith('.gpt.checkpoint.json') and (
                    not isinstance(document, dict) or document.get('version') != 1
                    or not isinstance(document.get('source_signature'), str) or not isinstance(document.get('partials'), list)
                    or any(not isinstance(part, str) for part in document['partials'])):
                raise RepositoryError('legacy_chunk_evidence_invalid', 422)
        if item['path'].startswith('static/screenshots/'):
            from PIL import Image
            try:
                with Image.open(path) as image:
                    expected = {'png': 'PNG', 'jpg': 'JPEG', 'jpeg': 'JPEG', 'gif': 'GIF', 'webp': 'WEBP'}
                    extension = item['path'].rsplit('.', 1)[-1].lower()
                    if image.format != expected.get(extension):
                        raise ValueError()
                    image.verify()
            except (OSError, ValueError, Image.DecompressionBombError):
                raise RepositoryError('legacy_image_damaged', 422) from None
    verify_checkpoint_evidence(folder, manifest)
    return folder, manifest, digest(manifest)


def verify_checkpoint_evidence(folder, manifest):
    """只承认可核验的原阶段证据，不转换为新执行阶段或供应商调用收据。"""
    files = {item['path']: item for item in manifest['files']}
    for record in manifest['records']:
        relative = record.get('checkpoint')
        if not relative:
            continue
        item = files.get(relative)
        if item is None or record['task_id'] not in item['owners']:
            raise RepositoryError('legacy_checkpoint_invalid', 422)
        checkpoint = strict_json(safe_path(folder, 'blobs', item['sha256']).read_text(encoding='utf-8'))
        jobs = [job for job in record['jobs'] if job['kind'] == 'generate' and job['generation'] == record['generation']]
        if (not isinstance(checkpoint, dict) or checkpoint.get('version') != 1 or len(jobs) != 1
                or checkpoint.get('task_id') != record['task_id'] or checkpoint.get('generation') != record['generation']
                or checkpoint.get('signature') != digest(jobs[0]['payload']) or not isinstance(checkpoint.get('stages'), dict)
                or set(checkpoint['stages']) - {'subtitles', 'media', 'transcript', 'summary', 'postprocess'}
                or not isinstance(checkpoint.get('artifacts'), list)):
            raise RepositoryError('legacy_checkpoint_invalid', 422)
        for artifact in checkpoint['artifacts']:
            if not isinstance(artifact, dict):
                raise RepositoryError('legacy_checkpoint_invalid', 422)
            if artifact.get('until') in checkpoint['stages']:
                continue
            try:
                relative = Path(artifact['path']).relative_to(Path(manifest['source_root'])).as_posix()
                source = files[relative]
                valid = (source['sha256'] == artifact['sha256'] and source['bytes'] == artifact['size']
                         and record['task_id'] in source['owners'])
            except (KeyError, ValueError, TypeError):
                valid = False
            if not valid and record['reason'] != 'source_checkpoint_artifact_unavailable':
                raise RepositoryError('legacy_checkpoint_artifact_invalid', 422)


def image_references(markdown):
    from bilinote_runtime.note_repository.provenance import local_image_path
    result = {}
    for match in re.finditer(r'''(?:https?://[^\s<>"'()\[\]]+)?/static/screenshots/[^\s<>"'()\[\]]+''', markdown, re.I):
        original = match[0]
        if re.match(r'https?://', original, re.I) and not re.match(r'https?://(?:localhost|127\.0\.0\.1)(?::\d+)?/', original, re.I):
            continue
        result[original] = local_image_path(original)
    return result
