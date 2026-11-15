"""供应商密钥边界回归：执行真实服务类，只使用合成记录和模拟DAO。"""

import ast
import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


SOURCE = Path(__file__).resolve().parents[1] / "app" / "services" / "provider.py"


def load_isolated_service():
    """跳过模块导入，避免数据库、模型工厂及用户配置的初始化副作用。"""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
    service_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "ProviderService"
    )
    namespace = {
        "__name__": "isolated_provider_security",
        "Provider": SimpleNamespace,
        "jsonable_encoder": lambda value: value,
        "is_project": lambda: False,
    }
    for name in (
        "insert_provider", "get_all_providers", "get_provider_by_name",
        "get_provider_by_id", "update_provider", "delete_provider",
        "get_enabled_providers",
    ):
        namespace[name] = Mock(name=name)
    isolated = ast.Module(body=[service_node], type_ignores=[])
    exec(compile(isolated, str(SOURCE), "exec"), namespace)
    return namespace["ProviderService"], namespace


def synthetic_provider(key="abcd-synthetic-only-wxyz"):
    return SimpleNamespace(
        id="synthetic-provider",
        name="合成供应商",
        logo="custom",
        type="custom",
        api_key=key,
        base_url="https://synthetic.invalid/v1",
        enabled=1,
        created_at="2026-10-18T00:00:00",
    )


class ProviderSecurityTests(unittest.TestCase):
    def setUp(self):
        self.service, self.dao = load_isolated_service()

    def update_and_capture(self, data):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = self.service.update_provider("synthetic-provider", data)
        return result, output.getvalue()

    def test_short_and_eight_character_keys_are_fully_masked(self):
        for key in ("", "a", "1234567", "12345678"):
            with self.subTest(length=len(key)):
                self.assertEqual(self.service.mask_key(key), "*" * len(key))

    def test_long_keys_keep_existing_prefix_and_suffix_style(self):
        for key in ("123456789", "abcd-synthetic-only-wxyz"):
            with self.subTest(length=len(key)):
                masked = self.service.mask_key(key)
                self.assertEqual(masked, key[:4] + "*" * (len(key) - 8) + key[-4:])
                self.assertNotEqual(masked, key)

    def test_safe_list_masks_every_key_and_preserves_other_fields(self):
        rows = [synthetic_provider("12345678"), synthetic_provider()]
        self.dao["get_all_providers"].return_value = rows
        result = self.service.get_all_providers_safe()
        self.assertEqual(len(result), 2)
        for row, item in zip(rows, result):
            with self.subTest(length=len(row.api_key)):
                self.assertEqual(
                    {name: value for name, value in item.items() if name != "api_key"},
                    {name: value for name, value in vars(row).items() if name != "api_key"},
                )
                self.assertEqual(item["api_key"], self.service.mask_key(row.api_key))
                self.assertNotEqual(item["api_key"], row.api_key)
        self.assertEqual(rows[0].api_key, "12345678")
        self.assertEqual(rows[1].api_key, "abcd-synthetic-only-wxyz")

    def test_safe_list_keeps_empty_result_contract(self):
        for rows in (None, []):
            with self.subTest(rows=rows):
                self.dao["get_all_providers"].return_value = rows
                self.assertEqual(self.service.get_all_providers_safe(), [])

    def test_safe_single_provider_masks_eight_character_key(self):
        self.dao["get_provider_by_id"].return_value = synthetic_provider("12345678")
        result = self.service.get_provider_by_id_safe("synthetic-provider")
        self.assertEqual(result["api_key"], "********")

    def test_safe_single_provider_keeps_missing_result_contract(self):
        self.dao["get_provider_by_id"].return_value = None
        self.assertIsNone(self.service.get_provider_by_id_safe("missing-provider"))

    def test_internal_serialization_and_lookup_still_have_original_key(self):
        row = synthetic_provider()
        self.dao["get_all_providers"].return_value = [row]
        self.dao["get_provider_by_id"].return_value = row
        self.dao["get_provider_by_name"].return_value = row
        results = (
            self.service.serialize_provider(row),
            self.service.get_all_providers()[0],
            self.service.get_provider_by_id(row.id),
            self.service.get_provider_by_name(row.name),
        )
        for item in results:
            self.assertEqual(item["api_key"], row.api_key)

    def test_successful_update_does_not_print_parameters(self):
        key = "synthetic-new-secret-0123456789"
        data = {"api_key": key, "name": "合成更新名称", "base_url": "https://update.invalid"}
        self.dao["get_provider_by_id"].return_value = synthetic_provider()
        result, output = self.update_and_capture(data)
        self.dao["update_provider"].assert_called_once_with("synthetic-provider", **data)
        self.assertEqual(result, {"id": "synthetic-provider", "enabled": 1})
        for value in data.values():
            self.assertNotIn(value, output)
        self.assertEqual(data["api_key"], key)

    def test_failed_update_does_not_print_secret_or_exception_text(self):
        key = "synthetic-failing-secret-0123456789"
        private_text = f"合成异常上下文：{key}"
        for failure_stage in ("update_provider", "get_provider_by_id"):
            with self.subTest(stage=failure_stage):
                self.service, self.dao = load_isolated_service()
                self.dao[failure_stage].side_effect = RuntimeError(private_text)
                result, output = self.update_and_capture({"api_key": key})
                self.assertIsNone(result)
                self.assertNotIn(key, output)
                self.assertNotIn(private_text, output)

    def test_existing_mask_is_not_written_over_stored_key(self):
        self.dao["get_provider_by_id"].return_value = synthetic_provider()
        result, _ = self.update_and_capture({"api_key": "abcd****wxyz", "enabled": 0})
        self.dao["update_provider"].assert_called_once_with("synthetic-provider", enabled=0)
        self.assertEqual(result["id"], "synthetic-provider")

    def test_none_and_missing_keys_keep_existing_update_contract(self):
        for data in ({"name": "合成名称"}, {"id": "ignored", "api_key": None, "name": "合成名称"}):
            with self.subTest(data=data):
                self.service, self.dao = load_isolated_service()
                self.dao["get_provider_by_id"].return_value = synthetic_provider()
                self.update_and_capture(data)
                self.dao["update_provider"].assert_called_once_with(
                    "synthetic-provider", name="合成名称"
                )

    def test_empty_key_keeps_existing_clear_behavior(self):
        self.dao["get_provider_by_id"].return_value = synthetic_provider()
        self.update_and_capture({"api_key": ""})
        self.dao["update_provider"].assert_called_once_with("synthetic-provider", api_key="")

    def test_new_key_with_asterisk_keeps_existing_ignore_behavior(self):
        self.dao["get_provider_by_id"].return_value = synthetic_provider()
        self.update_and_capture({"api_key": "synthetic*value", "name": "合成名称"})
        self.dao["update_provider"].assert_called_once_with("synthetic-provider", name="合成名称")


if __name__ == "__main__":
    unittest.main()
