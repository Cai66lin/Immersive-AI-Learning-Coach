"""单篇问答协议：排队受理不等于完成，缺版本或过期一律不调用模型。"""

import logging
from contextlib import ExitStack
from typing import Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services.chat_service import chat as chat_service
from app.services.chat_index_service import get_chat_index_service
from app.services.chat_result_snapshot import ChatKnowledgeError
from app.services.runtime_activity import runtime_activity
from app.utils.response import ResponseWrapper as R

logger = logging.getLogger(__name__)
router = APIRouter()


class IndexRequest(BaseModel):
    task_id: str
    retry: bool = False


class ChatMessage(BaseModel):
    role: str
    content: str
    knowledge_token: Optional[str] = None


class AskRequest(BaseModel):
    task_id: str
    question: str
    history: list[ChatMessage] = Field(default_factory=list)
    provider_id: str
    model_name: str
    knowledge_token: Optional[str] = None
    note_revision_id: Optional[str] = None
    conversation_id: Optional[str] = None
    assistant_message_id: Optional[str] = None
    request_id: Optional[str] = None


def _failure(error):
    if isinstance(error, ChatKnowledgeError):
        return R.error(msg=str(error), code=409,
                       data={"reason": error.reason, "status": error.status, "knowledge_token": None})
    logger.warning("问答请求失败，类别=%s", type(error).__name__)
    return R.error(msg="问答或索引暂时不可用，请稍后重试", data={"reason": "request_failed", "status": "failed"})


@router.post("/chat/index")
def index_task(data: IndexRequest):
    try:
        with runtime_activity.operation("索引前置检查"):
            state = get_chat_index_service().request(data.task_id, retry=data.retry)
        return R.success(data=state)
    except Exception as error:
        return _failure(error)


@router.get("/chat/status")
def chat_status(task_id: str):
    try:
        with runtime_activity.operation("持久索引状态检查"):
            state = get_chat_index_service().status(task_id)
        return R.success(data=state)
    except Exception as error:
        return _failure(error)


@router.post("/chat/ask")
def ask_question(data: AskRequest):
    activity = ExitStack()
    try:
        # 无版本的旧客户端返回可恢复错误，不进入任何模型调用。
        if not data.knowledge_token:
            raise ChatKnowledgeError()
        from bilinote_runtime.note_repository.binding import storage_enabled
        repository = None
        if storage_enabled():
            from app.services.note_repository import get_runtime
            from bilinote_runtime.note_repository.contracts import identity
            repository = get_runtime(required=True).repository
            if not all((data.note_revision_id, data.conversation_id, data.assistant_message_id, data.request_id)):
                return R.error(msg="问答信息待确认，请刷新笔记后重试。", code=409, data={"reason": "storage_identity_required"})
            for value in (data.note_revision_id, data.conversation_id, data.assistant_message_id, data.request_id):
                identity(value)
            activity.enter_context(repository.activities.operation(data.task_id))
            if repository.state(data.task_id)["head"] != data.note_revision_id:
                raise ChatKnowledgeError()
        result = chat_service(task_id=data.task_id, question=data.question,
                              history=[message.model_dump() for message in data.history],
                              provider_id=data.provider_id, model_name=data.model_name,
                              knowledge_token=data.knowledge_token)
        if repository is not None:
            try:
                repository.append_message(data.task_id, data.note_revision_id, data.conversation_id, data.assistant_message_id,
                    {"role": "assistant", "content": result["answer"], "sources": result.get("sources", []),
                     "knowledge_token": result["knowledge_token"], "request_id": data.request_id, "context_eligible": True})
            except Exception:
                return R.error(msg="回答已取得，但统一仓库保存尚未确认；请先核对历史，不要直接重复请求", code=409,
                               data={"reason": "answer_save_uncertain"})
        return R.success(data=result)
    except Exception as error:
        return _failure(error)
    finally:
        activity.close()
