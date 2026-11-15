"""笔记、修订、资源及资料交换的纯契约。"""

import hashlib
import json
import re
import math
import uuid


FORMAT = "bilinote-note-repository-v1"
PACKAGE_FORMAT = "bilinote-notes-zip-v1"
PACKAGE_FORMAT_V2 = "bilinote-notes-zip-v2"
PACKAGE_FORMATS = (PACKAGE_FORMAT, PACKAGE_FORMAT_V2)
PROFILES = ("complete", "results")
REVISION_FIELDS = {"markdown", "transcript", "audio_meta", "source", "form", "completion", "model"}
FORM_FIELDS = {"video_url", "link", "screenshot", "platform", "quality", "model_name", "provider_id",
               "style", "format", "extras", "video_understanding", "video_interval", "grid_size", "archive_media"}
MODEL_FIELDS = {"provider_id", "model_name", "revision", "capabilities"}
AUTH_FIELDS = {"apikey", "authorization", "cookie", "cookies", "password", "credentials", "credential",
               "accesstoken", "refreshtoken", "clientsecret", "httpheaders", "requestheaders", "responseheaders"}


def public_metadata(value):
    """剔除运行认证元数据；正文字符串（包括技术示例）不做关键词改写。"""
    if isinstance(value, dict):
        return {key: public_metadata(item) for key, item in value.items()
                if isinstance(key, str) and key.lower().replace("_", "").replace("-", "") not in AUTH_FIELDS}
    if isinstance(value, (list, tuple)):
        return [public_metadata(item) for item in value]
    return value


def require_public_metadata(value):
    if public_metadata(value) != value:
        raise RepositoryError("credentials_not_allowed", 422)


class RepositoryError(ValueError):
    """仅公开固定类别，禁止携带正文、凭据或底层路径。"""

    def __init__(self, code="invalid_record", status=409, *, details=None):
        self.code = code
        self.status = status
        self.details = diagnostic_details(details)
        super().__init__(code)


def diagnostic_details(value):
    """只传递定位和固定规则，避免原文、凭据或底层异常进入公开响应。"""
    if not isinstance(value, list):
        return []
    result = []
    for row in value[:32]:
        if not isinstance(row, dict):
            continue
        clean = {}
        path = row.get('path')
        if isinstance(path, list) and all(type(part) is int or isinstance(part, str) and
                re.fullmatch(r'[A-Za-z0-9_-]{1,128}', part) for part in path):
            clean['path'] = path[:16]
        if type(row.get('line')) is int and row['line'] > 0:
            clean['line'] = row['line']
        for key in ('type', 'expected', 'actual', 'instruction'):
            if isinstance(row.get(key), str):
                # 详情由校验器的固定文案生成，禁止调用者填入正文摘录。
                clean[key] = row[key][:300]
        if clean:
            result.append(clean)
    return result


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise RepositoryError("invalid_record", 422) from None


def strict_json(value):
    """交换协议拒绝重复字段与非有限数，避免同一字节被解释成不同业务记录。"""
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise RepositoryError('invalid_json', 422)
            result[key] = item
        return result
    def constant(_):
        raise RepositoryError('invalid_json', 422)
    try:
        return json.loads(value, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, TypeError, RecursionError):
        raise RepositoryError('invalid_json', 422) from None


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def identity(value=None):
    value = uuid.uuid4().hex if value is None else value
    if not isinstance(value, str) or not value or len(value) > 200 or any(c not in
            "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-:." for c in value):
        raise RepositoryError("invalid_identity", 422)
    return value


def internal_identity(prefix, value):
    """内部派生收据也遵守身份协议，不因合法长ID被拼接前缀而失效。"""
    candidate = prefix + ":" + identity(value)
    return candidate if len(candidate) <= 200 else prefix + ":" + digest(value)


def storage_key(value):
    """逻辑身份允许冒号等协议字符，磁盘组件只用稳定摘要，避免Windows设备名及ADS。"""
    return hashlib.sha256(identity(value).encode('utf-8')).hexdigest()


def number(value, minimum=0):
    if type(value) not in (int, float) or not math.isfinite(value) or value < minimum:
        raise RepositoryError("invalid_record", 422)
    return value


def revision_payload(value):
    if not isinstance(value, dict) or set(value) - REVISION_FIELDS or not isinstance(value.get("markdown"), str):
        raise RepositoryError("invalid_revision", 422)
    result = {"markdown": value["markdown"]}
    for key in REVISION_FIELDS - {"markdown"}:
        data = value.get(key, {})
        if not isinstance(data, dict):
            raise RepositoryError("invalid_revision", 422)
        if key == "form" and set(data) - FORM_FIELDS:
            raise RepositoryError("credentials_not_allowed", 422)
        if key == "model" and set(data) - MODEL_FIELDS:
            raise RepositoryError("credentials_not_allowed", 422)
        require_public_metadata(data)
        result[key] = data
    canonical(result)
    return result


def public_request(value):
    if not isinstance(value, dict) or set(value) - FORM_FIELDS:
        raise RepositoryError("credentials_not_allowed", 422)
    canonical(value)
    require_public_metadata(value)
    if "archive_media" in value and type(value["archive_media"]) is not bool:
        raise RepositoryError("invalid_request", 422)
    return value
