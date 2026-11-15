"""本批合成模型工具：所有写入限于显式注入的临时根。"""

import importlib.util
import os
from pathlib import Path
import tempfile

from bilinote_runtime.model_registry import ModelRegistry
from bilinote_runtime.model_runtime_policy import resolve_runtime_profile, OVERRIDE_FIELDS
from copy import deepcopy


def frozen_config(value):
    result = deepcopy(value)
    values = {key: item for key, item in result['capabilities'].items() if key in OVERRIDE_FIELDS}
    result['runtime_profile'] = resolve_runtime_profile(result.get('base_url', ''), result.get('model', ''), values)
    return result


class Protector:
    available = True

    def protect(self, value):
        return b'synthetic-only:' + value

    def unprotect(self, value):
        assert value.startswith(b'synthetic-only:')
        return value[len(b'synthetic-only:'):]


def temporary():
    root = Path(os.environ['BILINOTE_SYNTHETIC_ROOT'])
    root.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=root)


def registry(root):
    value = ModelRegistry(Path(root) / 'settings' / 'models', protector=Protector())
    value.save_provider('synthetic', name='合成供应商', base_url='https://synthetic.example/v1',
                        api_key='synthetic-key-only', type='custom')
    row = value.save_model('synthetic', 'synthetic-model')
    for business in ('generation', 'learning', 'chat'):
        value.select(business, row['id'])
    return value, row


def module(relative):
    path = Path(__file__).resolve().parents[1] / relative
    spec = importlib.util.spec_from_file_location('_synthetic_' + path.stem, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result
