"""文件盘点仅读元数据，覆盖缺失、链接和内容读取禁令。"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from task_trash_test_support import inventory_module


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.module = inventory_module()
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_metadata_only_does_not_open_or_hash_user_files(self):
        (self.root / "缓存.bin").write_bytes(b"synthetic")
        (self.root / "queue.sqlite3").write_bytes(b"not-a-real-database")
        with patch.object(Path, "open", side_effect=AssertionError("禁止打开文件内容")), \
             patch("builtins.open", side_effect=AssertionError("禁止打开文件内容")):
            report = self.module.scan_roots({"合成目录": self.root})
        self.assertEqual(report["summary"]["files"], 2)
        self.assertEqual(report["summary"]["logical_bytes"], len(b"synthetic") + len(b"not-a-real-database"))
        self.assertFalse(report["content_read"])
        self.assertFalse(report["deletion_authorized"])
        self.assertIn("可释放", report["scope_note"])

    def test_missing_root_is_reported_without_searching_parent(self):
        report = self.module.scan_roots({"缺失": self.root / "missing"})
        self.assertEqual(report["roots"][0]["state"], "missing")
        self.assertEqual(report["summary"]["files"], 0)

    def test_link_never_follows_external_file(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.bin").write_bytes(b"keep")
        target = self.root / "scan"
        target.mkdir()
        try:
            (target / "link").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("当前账户不能创建符号链接，重解析分支另用合成属性覆盖")
        report = self.module.scan_roots({"合成": target})
        self.assertEqual(report["summary"]["files"], 0)
        self.assertEqual(report["summary"]["skipped_reparse"], 1)
        self.assertTrue((outside / "keep.bin").exists())

    def test_reparse_attribute_is_rejected(self):
        (self.root / "held.bin").write_bytes(b"held")
        original = self.module.is_reparse
        with patch.object(self.module, "is_reparse", side_effect=lambda info: True):
            report = self.module.scan_roots({"合成": self.root})
        self.assertEqual(report["roots"][0]["state"], "reparse")
        self.assertEqual(report["summary"]["files"], 0)
        self.assertTrue(callable(original))


if __name__ == "__main__":
    unittest.main()
