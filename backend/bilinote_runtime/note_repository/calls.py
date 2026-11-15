"""模型调用先存意图、后存白名单结果；保存不确定时拒绝自动重新计费。"""

import json
from contextlib import closing
from types import SimpleNamespace

from .contracts import RepositoryError, digest
from .call_failures import classify


class CallRejected(RepositoryError):
    def __init__(self, category="provider_rejected"):
        self.category = category
        super().__init__("call_rejected")


def _field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def response_record(response):
    """仅保存生成恢复所用的响应字段，不序列化SDK对象、请求头或供应商配置。"""
    choices = []
    for choice in _field(response, "choices", ()) or ():
        message = _field(choice, "message")
        content = _field(message, "content")
        if content is not None and not isinstance(content, str):
            raise RepositoryError("invalid_model_result")
        finish = _field(choice, "finish_reason")
        if finish is not None and not isinstance(finish, str):
            raise RepositoryError("invalid_model_result")
        choices.append({"content": content, "finish_reason": finish})
    usage = {}
    source_usage = _field(response, "usage")
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = _field(source_usage, key)
        if value is not None:
            if type(value) is not int or value < 0:
                raise RepositoryError("invalid_model_result")
            usage[key] = value
    result = {"choices": choices, "usage": usage}
    for key in ("id", "model"):
        value = _field(response, key)
        if value is not None:
            if not isinstance(value, str):
                raise RepositoryError("invalid_model_result")
            result[key] = value
    return result


def response_view(value):
    return SimpleNamespace(id=value.get("id"), model=value.get("model"), usage=SimpleNamespace(**value["usage"]),
                           choices=[SimpleNamespace(message=SimpleNamespace(content=row["content"]),
                                                    finish_reason=row["finish_reason"]) for row in value["choices"]])


class PaidCalls:
    def __init__(self, binding):
        self.repository = binding.repository
        self.run_id = binding.run_id

    def invoke(self, client, call_key, request, *, classify_rejection=None):
        if not callable(getattr(client, "with_options", None)):
            raise RepositoryError("retry_control_unavailable")
        # 在存调用意图前准备SDK，明确关掉其内部自动重试。
        controlled = client.with_options(max_retries=0)
        try:
            call = self.repository.begin_call(self.run_id, call_key, digest(request))
        except RepositoryError as error:
            if error.code != "call_rejected":
                raise
            with closing(self.repository.database.connect()) as connection:
                row = connection.execute("SELECT usage FROM note_calls WHERE run_id=? AND call_key=?", (self.run_id, call_key)).fetchone()
            category = json.loads(row[0]).get("rejection", "provider_rejected") if row else "provider_rejected"
            raise CallRejected(category) from None
        if call["state"] == "saved":
            return response_view(call["result"])
        try:
            response = controlled.chat.completions.create(**request)
        except Exception as error:
            status = getattr(error, "status_code", None)
            category = classify_rejection(error) if classify_rejection and status in (400, 422) else None
            if category or status in (400, 401, 403, 404, 422):
                self.repository.finish_call(call["id"], rejected=True, usage={"rejection": category or "provider_rejected", "failure": classify(error)})
                raise CallRejected(category or "provider_rejected") from None
            self.repository.finish_call(call["id"], uncertain=True, usage={"failure": classify(error)})
            raise RepositoryError("charge_uncertain") from None
        try:
            record = response_record(response)
            self.repository.finish_call(call["id"], record, usage=record["usage"])
        except Exception as error:
            # 即使数据库暂不可写，之前的持久意图仍阻止下一次隐式重发。
            try:
                self.repository.finish_call(call["id"], uncertain=True, usage={"failure": classify(error, saving=True)})
            except Exception:
                pass
            raise RepositoryError("result_save_uncertain") from None
        return response_view(record)
