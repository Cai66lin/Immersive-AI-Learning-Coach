"""真实问答编排的单版本回归：模型／供应商全部模拟，结果文件仅临时。"""

import importlib.util
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from app.services.chat_result_snapshot import ChatKnowledgeError, read_result_snapshot


@pytest.fixture
def chat_case(tmp_path):
    path = tmp_path / "synthetic.json"
    current = {"state": "succeeded", "generation": 1, "cancelled": False}
    def save(revision=1):
        path.write_text(json.dumps({"generation": 1, "result_revision": revision,
            "markdown": f"合成正文版本{revision}", "audio_meta": {"title": f"合成标题{revision}"},
            "transcript": {"segments": [{"start": 0, "end": 3, "text": f"合成转录{revision}"}]}}), encoding="utf-8")
    def reader(task_id):
        return read_result_snapshot(task_id, tmp_path, lambda _: dict(current))
    save()
    query = Mock(return_value=[{"text": "合成检索片段", "metadata": {"source_type": "markdown", "section_title": "合成"}}])
    completions = Mock()
    provider = Mock(get_provider_by_id=Mock(return_value={"api_key": "synthetic-only",
                    "base_url": "https://synthetic.invalid", "type": "custom", "name": "合成供应商"}))
    factory = Mock(from_config=Mock(return_value=SimpleNamespace(model="synthetic-model",
                   client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=completions))))))
    service = SimpleNamespace(reader=reader, query=lambda snapshot, question: query(snapshot, question))
    dependencies = {
        "app.utils.logger": SimpleNamespace(get_logger=logging.getLogger),
        "app.gpt.gpt_factory": SimpleNamespace(GPTFactory=factory),
        "app.models.model_config": SimpleNamespace(ModelConfig=SimpleNamespace),
        "app.services.provider": SimpleNamespace(ProviderService=provider),
    }
    source = Path(__file__).resolve().parents[1] / "app/services/chat_service.py"
    spec = importlib.util.spec_from_file_location("isolated_chat_consistency", source)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, dependencies):
        spec.loader.exec_module(module)
    module.get_chat_index_service = lambda: service
    return SimpleNamespace(module=module, save=save, reader=reader, query=query,
                           model=completions, provider=provider, current=current,
                           token=reader("synthetic").knowledge_token)


def response(content="合成回答", tools=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=tools))])


def ask(case, token=None, history=None):
    return case.module.chat("synthetic", "本次问题", history or [], "synthetic-provider", "synthetic-model",
                            knowledge_token=case.token if token is None else token)


def test_valid_answer_history_and_sources_share_one_token(chat_case):
    case = chat_case
    case.model.return_value = response()
    result = ask(case, history=[{"role": "user", "content": "旧文"},
                               {"role": "assistant", "content": "另一版", "knowledge_token": "v1:old"},
                               {"role": "system", "content": "不能伪装系统", "knowledge_token": case.token},
                               {"role": "user", "content": "同版历史", "knowledge_token": case.token}])
    messages = case.model.call_args.kwargs["messages"]
    assert [msg["content"] for msg in messages[1:]] == ["同版历史", "本次问题"]
    assert result["knowledge_token"] == case.token
    assert all(source["knowledge_token"] == case.token for source in result["sources"])


@pytest.mark.parametrize("token", ["", "v1:wrong"])
def test_missing_or_wrong_token_never_calls_model(chat_case, token):
    with pytest.raises(ChatKnowledgeError):
        ask(chat_case, token)
    chat_case.query.assert_not_called()
    chat_case.provider.get_provider_by_id.assert_not_called()
    chat_case.model.assert_not_called()


def test_query_failure_is_not_successful_empty_context(chat_case):
    chat_case.query.side_effect = RuntimeError("合成检索错误")
    with pytest.raises(RuntimeError):
        ask(chat_case)
    chat_case.model.assert_not_called()


def test_changed_after_retrieval_rejected_before_first_model(chat_case):
    chat_case.query.side_effect = lambda *_: chat_case.save(2) or []
    with pytest.raises(ChatKnowledgeError):
        ask(chat_case)
    chat_case.model.assert_not_called()


@pytest.mark.parametrize("change", ["revision", "running", "failed", "cancelled"])
def test_change_during_model_discards_answer(chat_case, change):
    def call(**_):
        if change == "revision":
            chat_case.save(2)
        elif change == "cancelled":
            chat_case.current["cancelled"] = True
        else:
            chat_case.current["state"] = change
        return response()
    chat_case.model.side_effect = call
    with pytest.raises(ChatKnowledgeError):
        ask(chat_case)
    assert chat_case.model.call_count == 1


def test_all_tools_use_original_snapshot_and_do_not_reload_files(chat_case):
    tools = chat_case.module.execute_tool
    snapshot = chat_case.reader("synthetic")
    chat_case.save(2)
    assert json.loads(tools(snapshot, "get_note_content", {}))["markdown"] == "合成正文版本1"
    assert json.loads(tools(snapshot, "get_video_info", {}))["title"] == "合成标题1"
    assert json.loads(tools(snapshot, "lookup_transcript", {}))["segments"][0]["text"] == "合成转录1"


def test_change_after_tool_prevents_next_model_and_all_tool_calls_share_snapshot(chat_case):
    tool = SimpleNamespace(id="synthetic-call", function=SimpleNamespace(name="get_note_content", arguments="{}"))
    chat_case.model.return_value = response(tools=[tool])
    snapshots = []
    original = chat_case.module.execute_tool
    def execute(snapshot, name, arguments):
        snapshots.append(snapshot)
        chat_case.save(2)
        return original(snapshot, name, arguments)
    chat_case.module.execute_tool = execute
    with pytest.raises(ChatKnowledgeError):
        ask(chat_case)
    assert chat_case.model.call_count == 1
    assert len(snapshots) == 1
    assert snapshots[0].knowledge_token == chat_case.token


def test_original_tool_budget_remains_three_rounds_plus_final_call(chat_case):
    tool = SimpleNamespace(id="synthetic-call", function=SimpleNamespace(name="get_note_content", arguments="{}"))
    chat_case.model.side_effect = [response(tools=[tool])] * 3 + [response()]
    snapshots = []
    original = chat_case.module.execute_tool
    def execute(snapshot, name, arguments):
        snapshots.append(snapshot)
        return original(snapshot, name, arguments)
    chat_case.module.execute_tool = execute
    result = ask(chat_case)
    assert chat_case.model.call_count == 4
    assert len(set(id(snapshot) for snapshot in snapshots)) == 1
    assert result["knowledge_token"] == chat_case.token
