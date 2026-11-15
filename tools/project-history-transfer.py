"""本机人工导出后的限定采集入口；默认只展示目标，不读取源数据。"""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from bilinote_runtime.history_transfer.collector import collect
from bilinote_runtime.history_transfer.package import package_root, summary
from bilinote_runtime.profile import project_paths
from bilinote_runtime.snapshots import SnapshotError


def main():
    parser = argparse.ArgumentParser(description='只读已冻结安装版的许可资料，不联网或调用模型')
    parser.add_argument('--package-id', required=True)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--collect', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--source-closed', action='store_true')
    parser.add_argument('--confirm-path')
    args = parser.parse_args()
    try:
        target = package_root(project_paths().root, args.package_id)
        if args.check:
            value = summary(project_paths().root, args.package_id)
            print(json.dumps({'核验通过': True, '历史': value['tasks'], '配图': value['images'],
                              '已携带配图': value['available_images'], '源缺图': len(value['image_gaps']),
                              '阅读位置': value['reading']}, ensure_ascii=False))
        elif not args.collect:
            print(json.dumps({'仅展示目标': True, '迁移包': str(target), '源未读取': True}, ensure_ascii=False))
        else:
            if not args.source_closed or not args.snapshot or args.confirm_path != str(target):
                raise SnapshotError('source_and_path_confirmation_required')
            result = collect(args.snapshot, Path('D:/software/BiliNote'), target)
            print(json.dumps({'采集通过': True, **result}, ensure_ascii=False))
        return 0
    except Exception as error:
        category = str(error) if isinstance(error, SnapshotError) else 'history_transfer_failed'
        print(json.dumps({'已停止': True, '类别': category, '源存储未修改': True}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
