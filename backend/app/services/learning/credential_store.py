"""当前Windows用户DPAPI密文；不使用生产凭据或明文临时文件。"""

import json
import os
import stat
import uuid
from copy import deepcopy
from pathlib import Path
from .contracts import LearningError


class WindowsProtector:
    """沿用共用DPAPI实现，保持原学习接口的异常类别。"""

    available = os.name == 'nt'

    def _convert(self, value, decrypt=False):
        from bilinote_runtime.dpapi import WindowsProtector as SharedProtector, CredentialError
        try:
            return SharedProtector()._convert(value, decrypt)
        except CredentialError as error:
            raise LearningError(error.code) from None

    def protect(self, value):
        return self._convert(value)

    def unprotect(self, value):
        return self._convert(value, True)

class CredentialStore:
    """可信入口固定允许根；HTTP请求不能指定目录。"""

    def __init__(self, root, allowed_root, protector=None):
        self.root, self.allowed_root = Path(root).absolute(), Path(allowed_root).absolute()
        self.path = self.root / 'model-credentials.dpapi'
        self.protector, self.failed = protector or WindowsProtector(), False

    @property
    def available(self):
        return self.protector.available

    def _check_location(self):
        try:
            self.root.relative_to(self.allowed_root)
            for path in (self.path, *self.path.parents):
                if path.parent == path:
                    break
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                    raise ValueError()
            self.root.resolve().relative_to(self.allowed_root.resolve())
        except Exception:
            raise LearningError('credential_unreadable') from None

    @staticmethod
    def validate(value):
        if not isinstance(value, dict) or set(value) != {'version', 'keys', 'last'} or value['version'] != 1:
            raise LearningError('credential_unreadable')
        keys, last = value['keys'], value['last']
        if not isinstance(keys, dict) or any(not isinstance(address, str) or not 1 <= len(address) <= 1000 or
                not isinstance(secret, str) or not 1 <= len(secret) <= 4096 for address, secret in keys.items()):
            raise LearningError('credential_unreadable')
        if last is not None:
            if (not isinstance(last, dict) or not {'mode', 'base_url', 'model'} <= set(last) or
                    set(last) - {'mode', 'base_url', 'model', 'capabilities'}):
                raise LearningError('credential_unreadable')
            if last['mode'] not in ('mock', 'real') or not isinstance(last['model'], str) or not 1 <= len(last['model']) <= 200:
                raise LearningError('credential_unreadable')
            if last['mode'] == 'real' and last['base_url'] not in keys:
                raise LearningError('credential_unreadable')
            if last['mode'] == 'mock' and last['base_url'] != '':
                raise LearningError('credential_unreadable')
            if last.get('capabilities') is not None:
                from .model_capabilities import resolve_capabilities
                try:
                    resolve_capabilities(last['base_url'], last['model'], last['capabilities'])
                except LearningError:
                    raise LearningError('credential_unreadable') from None
        return deepcopy(value)

    def load(self):
        try:
            self._check_location()
            if not self.path.exists():
                return {'version': 1, 'keys': {}, 'last': None}
            if not self.path.is_file() or self.path.stat().st_size > 1048576:
                raise LearningError('credential_unreadable')
            return self.validate(json.loads(self.protector.unprotect(self.path.read_bytes()).decode('utf-8')))
        except Exception:
            self.failed = True
            raise LearningError('credential_unreadable') from None

    def save(self, value):
        if self.failed:
            raise LearningError('credential_unreadable')
        if not self.available:
            raise LearningError('credential_unavailable')
        temporary = None
        try:
            value = self.validate(value)
            self._check_location()
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
            if len(raw) > 524288:
                raise LearningError('credential_save_failed')
            protected = self.protector.protect(raw)
            self.root.mkdir(parents=True, exist_ok=True)
            self._check_location()
            temporary = self.root / ('model-credentials-' + uuid.uuid4().hex + '.tmp')
            with temporary.open('xb') as stream:
                stream.write(protected)
                stream.flush()
                os.fsync(stream.fileno())
            self._check_location()
            os.replace(temporary, self.path)
        except LearningError:
            raise
        except Exception:
            raise LearningError('credential_save_failed') from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
