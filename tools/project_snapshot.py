"""人工快照离线核验；路径只由用户显式提供，不探测安装版。"""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from bilinote_runtime.snapshots import validate_snapshot


def main():
    parser = argparse.ArgumentParser(description='只核验用户手动导出的项目快照，不导入或连接服务')
    parser.add_argument('--check', type=Path, required=True)
    args = parser.parse_args()
    try:
        value = validate_snapshot(json.loads(args.check.read_text(encoding='utf-8')))
        print(json.dumps({'核验通过': True, '仅历史协议': value['format'] in ('bilinote-project-history-v2', 'bilinote-project-history-v3'),
                          '待离线核图': len(value.get('pending_images', [])), '笔记': len(value['state']['tasks']),
                          '阅读位置': len(value['reading']), '配图': len(value['images'])}, ensure_ascii=False))
    except Exception:
        print(json.dumps({'核验通过': False, '原因': '快照格式、白名单或完整性不通过'}, ensure_ascii=False))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
