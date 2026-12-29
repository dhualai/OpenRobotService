"""智库 Agent 平台 FastAPI 路由

挂载方式::

    from ai.agents.AiKnowledgeBasePlatform.router import router as kb_agent_router
    app.include_router(kb_agent_router, prefix="/api/ai/knowledge", tags=["智库Agent"])
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ai.core.logging import get_logger

from .agent import KnowledgeBaseAgent

logger = get_logger(__name__)

router = APIRouter()


def _current_username(request: Request) -> str:
    """从 Authorization 头解出当前登录用户名；无效/缺失返回空串。"""
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if not token:
        return ""
    from app.core.security import decode_token  # 惰性：避免启动期触发 backend 装配

    payload = decode_token(token)
    if not payload:
        return ""
    return (payload.get("sub") or "").strip()


class KnowledgeChatRequest(BaseModel):
    message: str
    task_id: str | None = None
    conversation_id: str | None = None


@router.get("/health")
async def health():
    return {"ok": True, "service": "AiKnowledgeBasePlatform"}


@router.post("/chat")
async def chat(req: KnowledgeChatRequest, http_req: Request):
    """智库 Agent 对话入口。

    请求体：{ message, task_id? }
    - task_id 存在时，创建完需求文档会自动关联回该工单
    """
    bearer = http_req.headers.get("Authorization", "")
    username = _current_username(http_req)
    if not bearer or not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")

    agent = KnowledgeBaseAgent(user_bearer=bearer, task_id=req.task_id)
    try:
        result = await agent.chat(req.message)
        return {"code": 0, "data": result}
    except Exception as e:
        logger.exception("智库 Agent 对话失败")
        raise HTTPException(status_code=500, detail=f"智库 Agent 内部错误: {e}")
