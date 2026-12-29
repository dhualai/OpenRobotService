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

# 按 conversation_id 缓存 Agent 实例，保留多轮对话历史
# key: conversation_id, value: KnowledgeBaseAgent
_agent_cache: dict[str, KnowledgeBaseAgent] = {}
# 缓存上限，防止内存泄漏
_MAX_CACHED_AGENTS = 50


def _get_or_create_agent(conversation_id: str, user_bearer: str, task_id: str | None) -> KnowledgeBaseAgent:
    """按 conversation_id 取缓存的 Agent；不存在则新建并缓存。

    如果 task_id 在新会话中指定了，更新已有 Agent 的 task_id。
    """
    if conversation_id in _agent_cache:
        agent = _agent_cache[conversation_id]
        # 更新 task_id（用户可能在不同对话中关联不同工单）
        if task_id:
            agent._task_id = task_id
        return agent

    # 新建 Agent
    agent = KnowledgeBaseAgent(user_bearer=user_bearer, task_id=task_id)

    # 缓存超限时淘汰最旧的
    if len(_agent_cache) >= _MAX_CACHED_AGENTS:
        oldest_key = next(iter(_agent_cache))
        del _agent_cache[oldest_key]

    _agent_cache[conversation_id] = agent
    return agent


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

    请求体：{ message, task_id?, conversation_id? }
    - task_id 存在时，创建完需求文档会自动关联回该工单
    - conversation_id 用于跨请求保留多轮对话历史
    """
    bearer = http_req.headers.get("Authorization", "")
    username = _current_username(http_req)
    if not bearer or not username:
        raise HTTPException(status_code=401, detail="登录已过期，请重新登录")

    # 用 conversation_id 缓存 Agent 实例，保留多轮对话历史
    conv_id = req.conversation_id or f"{username}_{id(req)}"
    agent = _get_or_create_agent(conv_id, user_bearer=bearer, task_id=req.task_id)
    try:
        result = await agent.chat(req.message)
        return {"code": 0, "data": result, "conversation_id": conv_id}
    except Exception as e:
        logger.exception("智库 Agent 对话失败")
        raise HTTPException(status_code=500, detail=f"智库 Agent 内部错误: {e}")
