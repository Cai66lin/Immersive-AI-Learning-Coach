"""从已登记的本机发行文件离线装配私有Agent；不下载、不求解依赖。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from bilinote_runtime.profile import checked_path, runtime_component

PATCHES = {
    'langgraph_runtime_inmem/_persistence.py': 'de7c9b27b16216dfa9f17f8fb2bd5093a1637c3dee1e27a92d881ae7a46a2c4f',
    'langgraph_runtime_inmem/checkpoint.py': '1f1964af9bb920bb515bf2afba99d3b43f3ec885b5a41c4f80145860888c1e2a',
}


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def relative(value):
    if (not isinstance(value, str) or not value or ':' in value or '\\' in value
            or any(part in ('', '.', '..', 'data', '.planning', '.local-data') for part in value.split('/'))
            or any(part.startswith('.env') or part.endswith(('.dpapi', '.sqlite3', '.db', '.pckl')) for part in value.split('/'))):
        raise ValueError('分发清单含越界或私有资料')
    return value


def source_file(root, entry):
    if (set(entry) != {'source', 'bytes', 'sha256'} or type(entry['bytes']) is not int or entry['bytes'] < 0
            or not isinstance(entry['sha256'], str) or len(entry['sha256']) != 64):
        raise ValueError('发行文件身份不完整')
    path = checked_path(root, relative(entry['source']))
    if not path.is_file() or path.stat().st_size != entry['bytes'] or digest(path) != entry['sha256']:
        raise ValueError('发行文件缺失或摘要已变化')
    return path


def copy_verified(source, destination, expected):
    shutil.copy2(source, destination)
    if digest(source) != expected or digest(destination) != expected:
        raise ValueError('复制期间发行文件已变化，保留现场')


def prepare(document, source_root, output_root, destination, lock, run=subprocess.run):
    if (document.get('format') != 'bilinote-learning-distribution-v1' or document.get('app_version') != '2.5.0'
            or document.get('python_version') != '3.12' or sys.version_info[:2] != (3, 12)):
        raise ValueError('须使用已验证的Python3.12和2.5.0分发输入')
    target = checked_path(output_root, destination)
    if target.exists():
        raise ValueError('分发目标已存在，保留现场')
    archive = source_file(source_root, document['python_archive'])
    assets = {relative(name): source_file(source_root, entry) for name, entry in document['files'].items()}
    patches = {relative(name): source_file(source_root, entry) for name, entry in document['patches'].items()}
    if set(patches) != set(PATCHES) or any(digest(patches[name]) != expected for name, expected in PATCHES.items()):
        raise ValueError('SDK保存保护补丁不符')
    wheels = [source_file(source_root, entry) for entry in document['wheels']]
    if (not wheels or any(path.suffix != '.whl' for path in wheels)
            or len({path.name.casefold() for path in wheels}) != len(wheels)
            or not document.get('licenses') or any(name not in assets for name in document['licenses'])):
        raise ValueError('固定轮子或许可不完整')
    if digest(lock) != document.get('lock_sha256'):
        raise ValueError('完整Agent锁已变化')
    required = sum(path.stat().st_size for path in [archive, *assets.values(), *wheels, *patches.values()])
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        for item in members:
            relative(item.filename.rstrip('/'))
            if (item.external_attr >> 16) & 0o170000 == 0o120000:
                raise ValueError('发行压缩包含符号链接')
        required += sum(item.file_size for item in members)
        if shutil.disk_usage(output_root).free < required + 2 * 1024**3:
            raise ValueError('分发空间不足，需保留2GiB余量')
        target.mkdir()
        python = checked_path(target, 'runtime/python')
        python.mkdir(parents=True)
        for item in members:
            path = checked_path(python, item.filename.rstrip('/'))
            if item.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with package.open(item) as source, path.open('xb') as output:
                    shutil.copyfileobj(source, output)
    site = python / 'Lib/site-packages'
    with tempfile.TemporaryDirectory(prefix='learning-runtime-', dir=output_root) as temporary:
        work = Path(temporary)
        for wheel, entry in zip(wheels, document['wheels']):
            copy_verified(wheel, work / wheel.name, entry['sha256'])
        environment = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR', 'COMSPEC') if key in os.environ}
        environment.update(TEMP=str(work), TMP=str(work), PYTHONUTF8='1', PYTHONIOENCODING='utf-8',
                           PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK='1', PYTHONDONTWRITEBYTECODE='1')
        result = run([sys.executable, '-B', '-X', 'utf8', '-m', 'pip', '--isolated', 'install', '--no-index',
                      '--find-links', str(work), '--no-deps', '--only-binary=:all:', '--require-hashes',
                      '--no-cache-dir', '--no-compile', '--target', str(site), '-r', str(lock)],
                     env=environment, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8')
        with (Path(output_root) / (target.name + '-preparation.log')).open('x', encoding='utf-8') as log:
            log.write(result.stdout or '')
        if result.returncode:
            raise ValueError('离线固定依赖装配失败，现场已保留')
    for name, path in patches.items():
        destination = checked_path(site, name)
        if not destination.is_file():
            raise ValueError('已安装SDK缺少补丁目标')
        copy_verified(path, destination, PATCHES[name])
    for name, path in assets.items():
        destination = checked_path(target, name)
        if destination.exists():
            raise ValueError('受控资源与运行组件重名')
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_verified(path, destination, document['files'][name]['sha256'])
    (python / 'python312._pth').write_text('python312.zip\n.\nLib/site-packages\n../../learning-agent/backend\nimport site\n', encoding='utf-8')
    files = {}
    for path in target.rglob('*'):
        checked_path(target, path)
        if path.is_file():
            files[path.relative_to(target).as_posix()] = {'bytes': path.stat().st_size, 'sha256': digest(path)}
    manifest = {'format': 'bilinote-runtime-v1', 'profile': 'production', 'app_version': '2.5.0',
                'components': document['components'], 'files': files}
    (target / 'runtime-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    for name in document['components']:
        runtime_component(name, environ={'BILINOTE_PROFILE': 'production', 'BILINOTE_INSTALL_ROOT': str(target)})
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = checked_path(root, 'artifacts/release')
    document = json.loads(args.inputs.read_text(encoding='utf-8'))
    prepare(document, args.source_root, output, args.destination, root / 'backend/requirements-learning-release.lock')


if __name__ == '__main__':
    main()
