"""模拟SDK及实际适配方法验证调用意图、结果复用和不确定费用停止。"""

import ast
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from note_repository_test_support import RepositoryCase, RepositoryError
from bilinote_runtime.note_repository.binding import bind_run, current_run, storage_enabled
from bilinote_runtime.note_repository.calls import CallRejected, PaidCalls
from bilinote_runtime.note_repository.contracts import digest


class FakeClient:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.requests, self.options = [], []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def with_options(self, **options):
        self.options.append(options)
        return self

    def create(self, **request):
        self.requests.append(request)
        outcome = self.outcomes.pop(0) if self.outcomes else SimpleNamespace(
            id="synthetic-response", model="synthetic", choices=[SimpleNamespace(
                message=SimpleNamespace(content="合成答案"), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
            private_api_key="synthetic-secret-not-to-serialize")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class CallsTests(RepositoryCase):
    def setUp(self):
        super().setUp()
        self.note_run()

    def test_result_saved_before_return_and_replay_has_zero_new_requests(self):
        client = FakeClient()
        with bind_run(self.repository, "run-1") as binding:
            calls = PaidCalls(binding)
            first = calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
            second = calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
        self.assertEqual(len(client.requests), 1)
        self.assertTrue(all(row == {"max_retries": 0} for row in client.options))
        self.assertEqual(first.choices[0].message.content, second.choices[0].message.content)
        saved = self.repository.begin_call("run-1", "part-1", digest({"model": "synthetic", "messages": []}))
        self.assertNotIn("synthetic-secret", str(saved))

    def test_transport_unknown_is_not_automatically_reissued(self):
        client = FakeClient([TimeoutError("供应商原始错误不得保存")])
        with bind_run(self.repository, "run-1") as binding:
            calls = PaidCalls(binding)
            for _ in range(2):
                with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
                    calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
        self.assertEqual(len(client.requests), 1)
        self.assertTrue(self.repository.run("run-1")["uncertain"])

    def test_response_save_failure_keeps_intent_and_never_recharges(self):
        client = FakeClient()
        with bind_run(self.repository, "run-1") as binding:
            calls = PaidCalls(binding)
            with patch.object(self.repository, "finish_call", side_effect=OSError("合成磁盘故障")):
                with self.assertRaisesRegex(RepositoryError, "result_save_uncertain"):
                    calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
            with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
                calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
        self.assertEqual(len(client.requests), 1)

    def test_request_change_and_unknown_sdk_retry_control_are_refused(self):
        with bind_run(self.repository, "run-1") as binding:
            calls = PaidCalls(binding)
            client = FakeClient()
            calls.invoke(client, "part-1", {"model": "synthetic", "messages": []})
            with self.assertRaisesRegex(RepositoryError, "call_conflict"):
                calls.invoke(client, "part-1", {"model": "other", "messages": []})
            with self.assertRaisesRegex(RepositoryError, "retry_control_unavailable"):
                calls.invoke(object(), "part-2", {})
        self.assertEqual(len(client.requests), 1)

    def adapter(self, client):
        # 编译原文件中的实际方法，避开app全局初始化；不是另写一份调用算法。
        path = Path(__file__).resolve().parents[1] / "app" / "gpt" / "universal_gpt.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        source = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "UniversalGPT")
        selected = {"__init__", "_chat_completion_create", "_is_temperature_unsupported_error",
                    "_load_checkpoint", "_save_checkpoint", "_clear_checkpoint"}
        source.body = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in selected]
        namespace = {"GPT": object, "os": os, "Path": Path, "current_run": current_run,
                     "storage_enabled": storage_enabled, "PaidCalls": PaidCalls, "CallRejected": CallRejected}
        exec(compile(ast.Module(body=[source], type_ignores=[]), str(path), "exec"), namespace)
        return namespace["UniversalGPT"](client, "synthetic")

    def test_actual_adapter_preserves_definite_temperature_fallback_with_two_receipts(self):
        rejected = RuntimeError("temperature unsupported_value")
        rejected.status_code = 400
        client = FakeClient([rejected])
        with bind_run(self.repository, "run-1"):
            first = self.adapter(client)
            self.assertEqual(first._chat_completion_create([]).choices[0].message.content, "合成答案")
            replay = self.adapter(client)
            self.assertEqual(replay._chat_completion_create([]).choices[0].message.content, "合成答案")
            replay._save_checkpoint("key", "signature", ["合成"], "summarize")
            self.assertIsNone(replay._load_checkpoint("key", "signature"))
        self.assertEqual(len(client.requests), 2)
        self.assertIn("temperature", client.requests[0])
        self.assertNotIn("temperature", client.requests[1])
        self.assertFalse(list(self.root.rglob("*.gpt.checkpoint.json")))

    def test_actual_adapter_does_not_enter_legacy_retry_loop_for_uncertainty(self):
        client = FakeClient([TimeoutError("不确定")])
        with bind_run(self.repository, "run-1"):
            adapter = self.adapter(client)
            with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
                adapter._chat_completion_create([])
        self.assertEqual(len(client.requests), 1)

    def test_definite_auth_rejection_is_saved_without_provider_error_text(self):
        rejected = RuntimeError("包含模拟认证信息的错误原文")
        rejected.status_code = 401
        client = FakeClient([rejected])
        with bind_run(self.repository, "run-1") as binding:
            for _ in range(2):
                with self.assertRaisesRegex(CallRejected, "call_rejected"):
                    PaidCalls(binding).invoke(client, "part-1", {"model": "synthetic"})
        self.assertEqual(len(client.requests), 1)
        self.assertFalse(self.repository.run("run-1")["uncertain"])

    def test_temperature_text_in_server_error_is_not_evidence_for_second_request(self):
        rejected = RuntimeError("temperature unsupported_value")
        rejected.status_code = 500
        client = FakeClient([rejected])
        with bind_run(self.repository, "run-1"):
            with self.assertRaisesRegex(RepositoryError, "charge_uncertain"):
                self.adapter(client)._chat_completion_create([])
        self.assertEqual(len(client.requests), 1)

    def test_cancelled_run_cannot_start_next_paid_fragment_or_be_revived_by_status(self):
        self.repository.set_run_state("run-1", "cancelled")
        client = FakeClient()
        with bind_run(self.repository, "run-1") as binding:
            with self.assertRaisesRegex(RepositoryError, "run_superseded"):
                PaidCalls(binding).invoke(client, "next-fragment", {"model": "synthetic"})
        self.assertFalse(client.requests)
        with self.assertRaisesRegex(RepositoryError, "run_terminal"):
            self.repository.set_run_state("run-1", "failed")

    def test_non_generation_client_construction_does_not_require_run_or_create_legacy_results(self):
        unused = self.root / "must-not-create-legacy-results"
        client = FakeClient()
        with patch.dict(os.environ, {"BILINOTE_NOTE_STORAGE": "repository-v1", "NOTE_OUTPUT_DIR": str(unused)}):
            adapter = self.adapter(client)
        self.assertIsNone(adapter.repository_run)
        self.assertFalse(unused.exists())
        self.assertFalse(client.requests)
