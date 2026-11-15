"""一次性离线JSON衍生：整块排除HTTP头，其余认证仍拒绝。"""

import hashlib

from bilinote_runtime.note_repository.contracts import (
    AUTH_FIELDS, RepositoryError, canonical, require_public_metadata, strict_json,
)


POLICY = 'drop-http-headers-v1'
PROOF_FIELDS = {'policy', 'source_sha256', 'source_bytes', 'resource_id', 'bytes',
                'removed_fields', 'removed_count', 'executable'}


def _key(value):
    return value.lower().replace('_', '').replace('-', '')


def _source(raw, source_sha256, source_bytes):
    if (not isinstance(raw, bytes) or type(source_bytes) is not int or source_bytes != len(raw)
            or hashlib.sha256(raw).hexdigest() != source_sha256):
        raise RepositoryError('legacy_resource_changed', 422)
    return strict_json(raw)


def _without_headers(value):
    """命中块不取出、不遍历值；正文标量原样保留。"""
    if isinstance(value, dict):
        clean, count = {}, 0
        for key in value:
            normalized = _key(key)
            if normalized == 'httpheaders':
                count += 1
                continue
            if normalized in AUTH_FIELDS:
                raise RepositoryError('credentials_not_allowed', 422)
            clean[key], nested = _without_headers(value[key])
            count += nested
        return clean, count
    if isinstance(value, list):
        clean, count = [], 0
        for item in value:
            child, nested = _without_headers(item)
            clean.append(child)
            count += nested
        return clean, count
    return value, 0


def derive_json_resource(raw, *, source_sha256, source_bytes):
    source = _source(raw, source_sha256, source_bytes)
    try:
        clean, removed = _without_headers(source)
    except RecursionError:
        raise RepositoryError('invalid_json', 422) from None
    require_public_metadata(clean)
    if not removed:
        return raw, None
    result = canonical(clean).encode('utf-8')
    proof = {'policy': POLICY, 'source_sha256': source_sha256, 'source_bytes': source_bytes,
             'resource_id': hashlib.sha256(result).hexdigest(), 'bytes': len(result),
             'removed_fields': ['http_headers'], 'removed_count': removed, 'executable': False}
    return result, proof


def verify_json_derivation(original, derived, proof):
    """分别核摘要与树语义，不通过再次调用净化器来证明自身正确。"""
    if (not isinstance(proof, dict) or set(proof) != PROOF_FIELDS or proof['policy'] != POLICY
            or proof['removed_fields'] != ['http_headers'] or proof['executable'] is not False
            or type(proof['removed_count']) is not int or proof['removed_count'] < 1
            or not isinstance(derived, bytes) or type(proof['bytes']) is not int
            or proof['bytes'] != len(derived) or hashlib.sha256(derived).hexdigest() != proof['resource_id']):
        raise RepositoryError('legacy_derivation_invalid', 422)
    source = _source(original, proof['source_sha256'], proof['source_bytes'])
    target = strict_json(derived)
    require_public_metadata(target)

    def compare(left, right):
        if type(left) is not type(right):
            raise RepositoryError('legacy_derivation_content_changed', 422)
        if isinstance(left, dict):
            kept, removed = set(), 0
            for key in left:
                normalized = _key(key)
                if normalized == 'httpheaders':
                    removed += 1
                elif normalized in AUTH_FIELDS:
                    raise RepositoryError('credentials_not_allowed', 422)
                else:
                    kept.add(key)
            if kept != set(right):
                raise RepositoryError('legacy_derivation_content_changed', 422)
            return removed + sum(compare(left[key], right[key]) for key in kept)
        if isinstance(left, list):
            if len(left) != len(right):
                raise RepositoryError('legacy_derivation_content_changed', 422)
            return sum(compare(a, b) for a, b in zip(left, right))
        if left != right:
            raise RepositoryError('legacy_derivation_content_changed', 422)
        return 0

    try:
        count = compare(source, target)
    except RecursionError:
        raise RepositoryError('invalid_json', 422) from None
    if count != proof['removed_count']:
        raise RepositoryError('legacy_derivation_invalid', 422)

