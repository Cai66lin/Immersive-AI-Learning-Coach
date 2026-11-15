"""仅盘点本批获准目录，报告独占创建，不导入主应用。"""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / ".planning/learning-agent-implementation-20261019-001/task-trash-20261022-001"


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读文件元数据盘点，不读取内容或清理文件")
    parser.add_argument("--profile", choices=("development", "production", "both"), required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    target = Path(os.path.abspath(args.report))
    if not target.is_relative_to(BATCH / "reports") or ".." in args.report.parts:
        raise ValueError("报告目录越界")
    if target.exists():
        raise FileExistsError("报告已存在，不覆盖")
    source = ROOT / "backend/app/services/task_trash/inventory.py"
    spec = importlib.util.spec_from_file_location("task_storage_metadata_only", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not module.safe_ancestors(target.parent):
        raise ValueError("报告祖先含重解析点")
    roots = {}
    children = ("note_results", "data", "static/screenshots", "uploads", "vector_db")
    if args.profile in ("development", "both"):
        base = ROOT / ".local-data/development"
        roots.update({"项目/" + child: base / "backend" / child for child in children})
        roots["项目/task-trash"] = base / "task-trash"
    if args.profile in ("production", "both"):
        base = Path("D:/software/BiliNote")
        roots.update({"生产/" + child: base / child for child in children})
    report = module.scan_roots(roots)
    report["created_at"] = datetime.now(timezone.utc).isoformat()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(json.dumps({"仅元数据盘点": True, "文件内容读取": False, "删除": False,
                      "统计": report["summary"],
                      "目录": [{"分类": item["label"], "状态": item["state"],
                                  "文件数": len(item["files"]),
                                  "逻辑字节": sum(row["bytes"] for row in item["files"])} for item in report["roots"]]},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError):
        print(json.dumps({"盘点停止": True, "类别": "metadata_or_report_guard", "删除": False}, ensure_ascii=False))
        raise SystemExit(1)
