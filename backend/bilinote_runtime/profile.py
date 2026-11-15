"""桌面身份及数据根先于业务初始化；普通Web保留原配置路径。"""

from dataclasses import dataclass
import os
from pathlib import Path
import stat


PROFILE_KEY = 'BILINOTE_PROFILE'
INSTALL_ROOT_KEY = 'BILINOTE_INSTALL_ROOT'
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class ProfileError(RuntimeError):
    """固定错误，不携带用户路径或配置原值。"""


def is_project(environ=None):
    value = (os.environ if environ is None else environ).get(PROFILE_KEY, 'production')
    if value not in ('production', 'development'):
        raise ProfileError('运行配置无效，拒绝回退到生产')
    return value == 'development'


def is_desktop(environ=None):
    environ = os.environ if environ is None else environ
    return is_project(environ) or INSTALL_ROOT_KEY in environ


def agent_url(environ=None):
    environ = os.environ if environ is None else environ
    installed = is_desktop(environ) and not is_project(environ)
    return 'http://127.0.0.1:2025' if installed else 'http://127.0.0.1:2024'


def backend_url(environ=None):
    environ = os.environ if environ is None else environ
    installed = is_desktop(environ) and not is_project(environ)
    return 'http://127.0.0.1:8483' if installed else 'http://127.0.0.1:8484'


def checked_path(root, *parts):
    """检查现有祖先与词法边界，拒绝目录联接和其他重解析点。"""
    root = Path(root).absolute()
    path = root.joinpath(*parts).absolute()
    try:
        path.relative_to(root)
        if '..' in path.parts:
            raise ValueError()
        for item in (path, *path.parents):
            try:
                info = item.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError()
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        raise ProfileError('项目目录边界校验失败') from None
    return path


@dataclass(frozen=True)
class ProjectPaths:
    root: Path

    def path(self, *parts):
        return checked_path(self.root, *parts)

    @property
    def backend(self):
        return self.path('backend')

    @property
    def agent(self):
        return self.path('learning-agent')

    @property
    def registry(self):
        return self.path('settings', 'models')

    @property
    def note_repository(self):
        return self.path('note-repository')


def project_paths(project_root=None):
    return ProjectPaths(checked_path(project_root or PROJECT_ROOT, '.local-data', 'development'))


def runtime_paths(project_root=None, *, environ=None):
    environ = os.environ if environ is None else environ
    if is_project(environ):
        if INSTALL_ROOT_KEY in environ:
            raise ProfileError('项目身份与安装身份冲突')
        return project_paths(project_root)
    value = environ.get(INSTALL_ROOT_KEY)
    if not isinstance(value, str) or not value or not Path(value).is_absolute():
        raise ProfileError('安装目录配置无效')
    install = checked_path(value)
    if not install.is_dir():
        raise ProfileError('安装目录不存在')
    project = project_paths(project_root).root
    if install == Path(project_root or PROJECT_ROOT).absolute() or install.is_relative_to(project):
        raise ProfileError('安装目录与项目资料冲突')
    return ProjectPaths(checked_path(install, 'data'))


def runtime_manifest(environ=None):
    """发布清单只引用安装根内的程序资源；用户资料不作为运行组件。"""
    import json
    import re
    environ = os.environ if environ is None else environ
    if is_project(environ) or INSTALL_ROOT_KEY not in environ:
        raise ProfileError('当前不是独立安装实例')
    root = runtime_paths(environ=environ).root.parent
    path = checked_path(root, 'runtime-manifest.json')
    try:
        if not path.is_file() or path.stat().st_size > 8 * 1024**2:
            raise ValueError()
        value = json.loads(path.read_text(encoding='utf-8'))
        if (set(value) != {'format', 'profile', 'app_version', 'components', 'files'} or
                value['format'] != 'bilinote-runtime-v1' or value['profile'] != 'production' or
                value['app_version'] != '2.5.0' or not isinstance(value['components'], dict) or
                set(value['components']) != {'python', 'agent_config', 'node', 'filesystem',
                    'webview2', 'e5', 'minilm', 'ffmpeg', 'ffprobe'} or
                not isinstance(value['files'], dict) or not value['files']):
            raise ValueError()
        def relative(name):
            return (isinstance(name, str) and bool(name) and ':' not in name and '\\' not in name and
                    all(part not in ('', '.', '..') for part in name.split('/')) and
                    name.split('/')[0].lower() not in {'data', 'config', 'logs', '.local-data', '.planning'})
        if len({name.lower() for name in value['files']}) != len(value['files']):
            raise ValueError()
        for name, item in value['files'].items():
            if (not relative(name) or not isinstance(item, dict) or set(item) != {'bytes', 'sha256'} or
                    type(item['bytes']) is not int or item['bytes'] < 0 or
                    not isinstance(item['sha256'], str) or not re.fullmatch(r'[a-f0-9]{64}', item['sha256'])):
                raise ValueError()
        for item in value['components'].values():
            if (not isinstance(item, dict) or set(item) != {'path', 'version'} or
                    not relative(item['path']) or not isinstance(item['version'], str) or not item['version']):
                raise ValueError()
        return root, value
    except (OSError, ValueError, TypeError, KeyError):
        raise ProfileError('运行组件清单无效，请核对安装文件') from None


def runtime_component(name, *, environ=None):
    import hashlib
    root, manifest = runtime_manifest(environ)
    if name not in manifest['components']:
        raise ProfileError('运行组件身份无效')
    relative = manifest['components'][name]['path']
    path = checked_path(root, relative)
    directory = name in {'webview2', 'e5', 'minilm'}
    names = [item for item in manifest['files'] if item.startswith(relative + '/')] if directory else [relative]
    if not names or not (path.is_dir() if directory else path.is_file()):
        raise ProfileError('运行组件缺失，请核对安装文件')
    for item in names:
        expected = manifest['files'].get(item)
        source = checked_path(root, item)
        if not expected or not source.is_file() or source.stat().st_size != expected['bytes']:
            raise ProfileError('运行组件文件已变化')
        digest = hashlib.sha256()
        with source.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != expected['sha256']:
            raise ProfileError('运行组件文件已变化')
    return path


def bootstrap(*, project_root=None, environ=None, change_cwd=True):
    """可信启动入口调用；测试可注入临时仓库和环境，HTTP不接受目录。"""
    environ = os.environ if environ is None else environ
    if not is_desktop(environ):
        return None
    project = is_project(environ)
    paths = runtime_paths(project_root, environ=environ)
    directories = {
        'DATABASE_URL': paths.path('backend', 'bili_note.db'),
        'NOTE_OUTPUT_DIR': paths.path('backend', 'note_results'),
        'VECTOR_DB_DIR': paths.path('backend', 'vector_db'),
        'OUT_DIR': paths.path('backend', 'static', 'screenshots'),
        'HF_HOME': paths.path('cache', 'huggingface'),
        'HF_HUB_CACHE': paths.path('cache', 'huggingface', 'hub'),
        'HUGGINGFACE_HUB_CACHE': paths.path('cache', 'huggingface', 'hub'),
        'TRANSFORMERS_CACHE': paths.path('cache', 'huggingface', 'transformers'),
        'TORCH_HOME': paths.path('cache', 'torch'),
        'XDG_CACHE_HOME': paths.path('cache'),
        'NUMBA_CACHE_DIR': paths.path('cache', 'numba'),
        'FASTEMBED_CACHE_PATH': paths.path('cache', 'fastembed'),
        'TEMP': paths.path('temp'),
        'TMP': paths.path('temp'),
    }
    try:
        for key, path in directories.items():
            (path.parent if key == 'DATABASE_URL' else path).mkdir(parents=True, exist_ok=True)
            environ[key] = 'sqlite:///' + path.as_posix() if key == 'DATABASE_URL' else str(path)
        for name in ('logs', 'config', 'uploads', 'data', 'models', 'static'):
            paths.path('backend', name).mkdir(parents=True, exist_ok=True)
    except OSError:
        raise ProfileError('数据目录不可写，请选择可写安装目录') from None
    # 防止继承的云端追踪配置或旧服务凭据在项目启动时自动生效。
    for key in ('LANGSMITH_API_KEY', 'LANGCHAIN_API_KEY', 'OPENAI_API_KEY',
                'LANGSMITH_PROJECT', 'LANGCHAIN_PROJECT', 'LANGSMITH_ENDPOINT', 'LANGCHAIN_ENDPOINT'):
        environ.pop(key, None)
    environ.update(BACKEND_HOST='127.0.0.1', BACKEND_PORT='8484' if project else '8483', STATIC='/static',
                   LANGSMITH_TRACING='false', LANGCHAIN_TRACING_V2='false',
                   BILINOTE_AGENT_URL='http://127.0.0.1:2024' if project else 'http://127.0.0.1:2025')
    if not project:
        environ['BILINOTE_NOTE_STORAGE'] = 'repository-v1'
    if environ is os.environ:
        import tempfile
        tempfile.tempdir = str(paths.path('temp'))
    if change_cwd:
        os.chdir(paths.backend)
    return paths


def load_environment(*args, **kwargs):
    """普通Web沿用dotenv；桌面配置由本机统一入口提供。"""
    if is_desktop():
        return False
    from dotenv import load_dotenv
    return load_dotenv(*args, **kwargs)
