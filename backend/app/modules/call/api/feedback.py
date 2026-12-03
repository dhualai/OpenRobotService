"""AI 回答反馈 API（1203 v1）——服务号「我要摇人」回答后的「不满意」反馈。

v1 只收集反馈：原因 + 文字 + 可选截图；问题/回答/来源快照随反馈留档，供工作台
分析知识缺口。不提供用户侧补充答案入口（表里已预留 supplement/reward 字段）。
"""
import json
import os
import uuid as uuid_lib
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_db as get_db
from app.models.ai_feedback import AiAnswerFeedback
from app.modules.call.api.auth import get_current_active_user_from_token
from app.utils.minio_client import minio_client

router = APIRouter(prefix="/feedback", tags=["call-ai-feedback"])

REASONS = ("unsolved", "wrong", "incomplete", "other")
MAX_IMAGES = 3


class FeedbackCreate(BaseModel):
    conversation_id: Optional[int] = None
    message_id: Optional[int] = None
    session_id: str = Field("", max_length=64)
    question: str = Field("", max_length=2000)
    answer_excerpt: str = Field("", max_length=4000)
    sources: Optional[List[Dict[str, Any]]] = None
    # 前几轮对话快照（可选）：只含当前回答之前的 user/assistant 轮次
    dialog_context: Optional[List[Dict[str, str]]] = None
    reason: str = Field(..., max_length=24)
    content: str = Field("", max_length=2000)
    images: Optional[List[str]] = None


def _feedback_config() -> Dict[str, Any]:
    """入口开关与展示概率（环境变量控制，不用发版）。"""
    enabled = os.getenv("AI_FEEDBACK_ENABLED", "1").strip().lower() not in (
        "0", "false", "off", "no")
    try:
        rate = float(os.getenv("AI_FEEDBACK_RATE", "0.3"))
    except ValueError:
        rate = 0.3
    return {"enabled": enabled, "rate": max(0.0, min(1.0, rate))}


@router.get("/config", summary="回答反馈入口配置（开关/展示概率）")
async def feedback_config() -> Dict[str, Any]:
    return {"code": 0, "data": _feedback_config()}


@router.post("", summary="提交回答反馈")
async def create_feedback(
    req: FeedbackCreate,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    reason = (req.reason or "").strip()
    if reason not in REASONS:
        raise HTTPException(400, "反馈原因不合法")
    uid = str(user.get("id") or user.get("user_id") or "")
    if not uid:
        raise HTTPException(401, "无法识别当前用户")

    # 幂等：同一用户对同一条回答只保留第一条反馈（重复提交直接返回原 id）
    if req.message_id:
        existing = (await db.execute(
            select(AiAnswerFeedback.id)
            .where(AiAnswerFeedback.user_id == uid,
                   AiAnswerFeedback.message_id == req.message_id)
            .order_by(AiAnswerFeedback.created_at.desc())
            .limit(1)
        )).scalar()
        if existing:
            return {"code": 0, "data": {"id": existing, "duplicated": True}}

    images = [u.strip() for u in (req.images or [])
              if isinstance(u, str) and u.strip()][:MAX_IMAGES]
    row = AiAnswerFeedback(
        conversation_id=req.conversation_id,
        message_id=req.message_id,
        session_id=(req.session_id or "").strip()[:64],
        user_id=uid,
        username=str(user.get("username") or ""),
        user_name=str(user.get("name") or ""),
        question=(req.question or "").strip()[:2000] or None,
        answer_excerpt=(req.answer_excerpt or "").strip()[:4000] or None,
        sources=json.dumps(req.sources, ensure_ascii=False)[:8000] if req.sources else None,
        dialog_context=(
            json.dumps(req.dialog_context, ensure_ascii=False)[:8000]
            if req.dialog_context else None
        ),
        reason=reason,
        content=(req.content or "").strip()[:2000] or None,
        images=json.dumps(images, ensure_ascii=False) if images else None,
        status="pending",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 0, "data": {"id": row.id, "duplicated": False}}


@router.post("/images", summary="上传反馈截图（≤5MB，返回可访问 URL）")
async def upload_feedback_image(
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    content_type = (file.content_type or "").lower()
    if not content_type.startswith("image/"):
        raise HTTPException(400, "只支持图片")
    data = await file.read()
    if not data:
        raise HTTPException(400, "空文件")
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "图片不能超过 5MB")
    ext = (file.filename or "").rsplit(".", 1)[-1].lower()
    if ext not in ("png", "jpg", "jpeg", "webp", "gif"):
        ext = "png"
    uid = str(user.get("id") or user.get("user_id") or "anonymous")
    object_path = f"{settings.MINIO_BUCKET}/feedback/{uid}/{uuid_lib.uuid4().hex}.{ext}"
    ok = minio_client.upload_bytes(
        data, object_path, content_type=content_type, raise_on_error=False)
    if not ok:
        raise HTTPException(500, "图片保存失败，请稍后重试")
    return {"code": 0, "data": {"url": f"/api/call/files/{object_path}"}}
