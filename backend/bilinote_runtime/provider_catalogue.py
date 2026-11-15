"""公开模板只提供目录，不读取生产配置、不创建凭据或伪造远端发现。"""

from copy import deepcopy
import json
from pathlib import Path
from urllib.parse import urlsplit


def templates():
    path = Path(__file__).resolve().parents[1] / 'app/db/builtin_providers.json'
    rows = json.loads(path.read_text(encoding='utf-8'))
    return [{**{key: row[key] for key in ('id', 'name', 'base_url', 'logo', 'type')},
             'api_key': '', 'enabled': 1, 'created_at': None, 'template': True} for row in rows]


def _address(value):
    try:
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            return None
        port = parsed.port
        if (parsed.scheme.lower(), port) in (('https', 443), ('http', 80)):
            port = None
        return parsed.scheme.lower(), parsed.hostname, port, parsed.path.rstrip('/')
    except (TypeError, ValueError):
        return None


def catalogue(stored):
    """迁入项只按已知精确官方地址归属，内部标识及密钥始终保持原位。"""
    from .model_registry import RegistryError
    public = templates()
    known = {row['id']: row for row in public}
    rows = deepcopy(list(stored))
    claimed = set()
    for row in rows:
        owner = row['id'] if row['id'] in known else None
        if row['id'] == 'migrated-learning-provider':
            candidates = [item for item in public if _address(row['base_url']) == _address(item['base_url'])]
            if _address(row['base_url']) in (('https', 'api.deepseek.com', None, '/v1'),
                                           ('https', 'api.deepseek.com', None, '/beta')):
                candidates = [known['deepseek']]
            if len(candidates) != 1:
                raise RegistryError('provider_ownership_unresolved')
            owner = candidates[0]['id']
            aliases = {_address(known[owner]['base_url'])}
            if owner == 'deepseek':
                aliases.update({('https', 'api.deepseek.com', None, '/v1'),
                                ('https', 'api.deepseek.com', None, '/beta')})
            if any(other['id'] != row['id'] and (other['id'] == owner
                    or _address(other['base_url']) in aliases or other['name'] == known[owner]['name']) for other in rows):
                raise RegistryError('provider_ownership_conflict')
            row.update(name=known[owner]['name'], logo=known[owner]['logo'], type='built-in')
        if owner:
            claimed.add(owner)
        row['template'] = False
    return rows + [row for row in public if row['id'] not in claimed]
