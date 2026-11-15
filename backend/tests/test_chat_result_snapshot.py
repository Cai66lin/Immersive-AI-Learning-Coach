"""有效知识快照回归：仅临时文件及模拟队列，不读取默认结果目录。"""

import json

import pytest

from app.services.chat_result_snapshot import ChatKnowledgeError, read_result_snapshot


def saved(tmp_path, **changes):
    data = {"generation": 2, "result_revision": 1, "markdown": "合成正文" * 20,
            "transcript": {"segments": [{"start": 0, "end": 3, "text": "合成转录"}]},
            "audio_meta": {"title": "合成标题"}}
    data.update(changes)
    (tmp_path / "synthetic.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def queue(**changes):
    return {"generation": 2, "state": "succeeded", "cancelled": False, **changes}


def test_token_stable_and_each_material_or_revision_invalidates(tmp_path):
    saved(tmp_path)
    reader = lambda _: queue()
    first = read_result_snapshot("synthetic", tmp_path, reader)
    assert first.knowledge_token == read_result_snapshot("synthetic", tmp_path, reader).knowledge_token
    copy = first.data
    copy["markdown"] = "不得修改共享快照"
    assert first.data["markdown"] != copy["markdown"]
    for changes in ({"markdown": "替换正文"}, {"result_revision": 2},
                    {"transcript": {"segments": []}}, {"audio_meta": {"title": "另一标题"}}):
        saved(tmp_path, **changes)
        assert first.knowledge_token != read_result_snapshot("synthetic", tmp_path, reader).knowledge_token
        with pytest.raises(ChatKnowledgeError):
            first.ensure_current()


@pytest.mark.parametrize("state", ["queued", "running", "failed", "interrupted", "cancelled"])
def test_no_fallback_to_old_success_while_current_generation_not_success(tmp_path, state):
    saved(tmp_path)
    with pytest.raises(ChatKnowledgeError) as failure:
        read_result_snapshot("synthetic", tmp_path, lambda _: queue(state=state))
    assert failure.value.status == "unavailable"


def test_cancelled_or_wrong_generation_rejected_even_if_file_exists(tmp_path):
    saved(tmp_path)
    for status in (queue(cancelled=True), queue(generation=3)):
        with pytest.raises(ChatKnowledgeError):
            read_result_snapshot("synthetic", tmp_path, lambda _: status)


@pytest.mark.parametrize("changes", [{"generation": None}, {"generation": True}, {"generation": "2"},
                                     {"result_revision": 0}, {"result_revision": None},
                                     {"transcript": None}, {"markdown": [{}]},
                                     {"transcript": {"segments": [{"start": "bad"}]}}])
def test_explicit_invalid_values_not_treated_as_legacy_defaults(tmp_path, changes):
    saved(tmp_path, **changes)
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot("synthetic", tmp_path, lambda _: queue())


def test_legacy_missing_fields_default_without_writing_original(tmp_path):
    target = tmp_path / "legacy.json"
    target.write_text('{"markdown":"合成旧文"}', encoding="utf-8")
    before = target.read_bytes()
    snapshot = read_result_snapshot("legacy", tmp_path, lambda _: None)
    assert (snapshot.generation, snapshot.result_revision) == (0, 1)
    assert target.read_bytes() == before
    (tmp_path / "legacy.status.json").write_text('{"status":"FAILED"}', encoding="utf-8")
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot("legacy", tmp_path, lambda _: None)


def test_missing_corrupt_and_mid_read_generation_change(tmp_path):
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot("synthetic", tmp_path, lambda _: None)
    (tmp_path / "synthetic.json").write_text("not-json", encoding="utf-8")
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot("synthetic", tmp_path, lambda _: None)
    saved(tmp_path)
    states = iter([queue(), queue(generation=3)])
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot("synthetic", tmp_path, lambda _: next(states))


@pytest.mark.parametrize("task_id", ["../outside", "..", "a\\b", "C:outside"])
def test_invalid_task_cannot_escape_results_directory(tmp_path, task_id):
    with pytest.raises(ChatKnowledgeError):
        read_result_snapshot(task_id, tmp_path, lambda _: None)
