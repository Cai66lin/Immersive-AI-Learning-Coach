"""冻结资料的纯元数据闭包；不读取仓库配置或执行旧格式解析。"""

import re

from .contracts import RepositoryError, digest, identity, require_public_metadata
from .provenance import local_image_path


def validate_metadata(metadata, content):
    if not isinstance(metadata, dict) or set(metadata) != {'version', 'source', 'resource_maps', 'resources'}:
        raise RepositoryError('source_metadata_invalid', 422)
    identity(metadata['version'])
    require_public_metadata(metadata['source'])
    if not isinstance(metadata['source'], dict) or not isinstance(metadata['resources'], list) or not isinstance(metadata['resource_maps'], list):
        raise RepositoryError('source_metadata_invalid', 422)
    resources = {}
    for row in metadata['resources']:
        if (not isinstance(row, dict) or set(row) != {'id', 'sha256', 'bytes'} or row['id'] != row['sha256']
                or not re.fullmatch('[a-f0-9]{64}', row['id']) or type(row['bytes']) is not int or row['bytes'] < 0 or row['id'] in resources):
            raise RepositoryError('source_metadata_invalid', 422)
        resources[row['id']] = row
    originals = set()
    for row in metadata['resource_maps']:
        if (not isinstance(row, dict) or set(row) != {'revision_id', 'original', 'resource_id', 'state', 'evidence'}
                or row['revision_id'] != metadata['version'] or row['original'] not in content or row['original'] in originals):
            raise RepositoryError('source_metadata_invalid', 422)
        originals.add(row['original'])
        path = local_image_path(row['original'])
        if row['state'] == 'ready':
            if row['resource_id'] not in resources or row['evidence'] != {'path': path, 'reason': 'verified_source'}:
                raise RepositoryError('source_metadata_invalid', 422)
        elif row['state'] != 'source_missing' or row['resource_id'] is not None or row['evidence'] != {'path': path, 'reason': 'source_not_found'}:
            raise RepositoryError('source_metadata_invalid', 422)
    return metadata


def source_revision(content_hash, metadata=None):
    return content_hash if metadata is None else digest({'content_sha256': content_hash, 'note_metadata': metadata})
