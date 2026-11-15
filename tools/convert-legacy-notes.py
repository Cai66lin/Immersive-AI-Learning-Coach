"""一次性只读旧资料包，输出标准新ZIP；不连接安装版或目标运行仓库。"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from bilinote_runtime.legacy_note_conversion import convert
from bilinote_runtime.note_repository.contracts import RepositoryError


def main():
    parser = argparse.ArgumentParser(description='一次性旧笔记离线转换；必须明确来源、工作区和输出路径。')
    parser.add_argument('--input', required=True, help='原采集包目录，保留imports/history-transfer/批次结构')
    parser.add_argument('--source-id', required=True, help='用户明确指定且试迁与最终快照复用的稳定来源身份')
    parser.add_argument('--work-dir', required=True, help='独立转换工作区，不得使用真实运行仓库')
    parser.add_argument('--output', required=True, help='新标准ZIP路径，不覆盖未知成品')
    args = parser.parse_args()
    try:
        receipt = convert(args.input, source_id=args.source_id, work_dir=args.work_dir, output=args.output)
        print(json.dumps({'成功': True, '笔记': receipt['notes'], '修订': receipt['revisions'],
                          '源缺图': receipt['source_missing'], '自动续作': 0}, ensure_ascii=False))
        return 0
    except (RepositoryError, OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'成功': False, '类别': error.code if isinstance(error, RepositoryError) else 'conversion_stopped'}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
