"""AI 回答反馈 API（1203 v1）——服务号「我要摇人」回答后的「不满意」反馈。

v1 只收集反馈：原因 + 文字 + 可选截图；问题/回答/来源快照随反馈留档，供工作台
分析知识缺口。不提供用户侧补充答案入口（表里已预留 supplement/reward 字段）。
"""
import json
import os
import uuid as uuid_lib
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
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
# 纯反应占位行的 reason（没有填写反馈详情，只点了 👍/👎）
REACTION_REASONS = ("like", "dislike")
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

    # 幂等：同一用户对同一条回答只保留一行。
    # 1204：若已存在的是「纯 👍/👎 反应占位行」（reason=like/dislike），
    # 这次详细反馈把它补全成正式反馈（不新增行）；已有正式反馈则直接返回原 id。
    existing_row: Optional[AiAnswerFeedback] = None
    if req.message_id:
        existing_row = (await db.execute(
            select(AiAnswerFeedback)
            .where(AiAnswerFeedback.user_id == uid,
                   AiAnswerFeedback.message_id == req.message_id)
            .order_by(AiAnswerFeedback.created_at.desc())
            .limit(1)
        )).scalars().first()
        if existing_row and existing_row.reason not in REACTION_REASONS:
            return {"code": 0, "data": {"id": existing_row.id, "duplicated": True}}

    images = [u.strip() for u in (req.images or [])
              if isinstance(u, str) and u.strip()][:MAX_IMAGES]
    payload = dict(
        conversation_id=req.conversation_id,
        message_id=req.message_id,
        session_id=(req.session_id or "").strip()[:64],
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
    if existing_row is not None:
        for k, v in payload.items():
            if v is not None or k in ("content", "images", "sources", "dialog_context"):
                setattr(existing_row, k, v)
        await db.commit()
        return {"code": 0, "data": {"id": existing_row.id, "duplicated": False,
                                    "updated": True}}

    row = AiAnswerFeedback(
        user_id=uid,
        username=str(user.get("username") or ""),
        user_name=str(user.get("name") or ""),
        **payload,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {"code": 0, "data": {"id": row.id, "duplicated": False}}


class ReactionCreate(BaseModel):
    message_id: int
    conversation_id: Optional[int] = None
    session_id: str = Field("", max_length=64)
    # like / dislike / ""（取消）；只记态度，不需要 reason/content
    sentiment: str = Field("", max_length=16)
    answer_excerpt: str = Field("", max_length=4000)


async def _latest_reaction_row(db: AsyncSession, uid: str, message_id: int):
    return (await db.execute(
        select(AiAnswerFeedback)
        .where(AiAnswerFeedback.user_id == uid,
               AiAnswerFeedback.message_id == message_id)
        .order_by(AiAnswerFeedback.created_at.desc())
        .limit(1)
    )).scalars().first()


@router.post("/reaction", summary="回答 👍/👎（可取消）")
async def set_reaction(
    req: ReactionCreate,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """点击 👍/👎 的即时记录；点踩后仍会弹详细反馈弹窗，提交时合并到同一行。"""
    sentiment = (req.sentiment or "").strip().lower()
    if sentiment not in ("like", "dislike", ""):
        raise HTTPException(400, "sentiment 不合法")
    uid = str(user.get("id") or user.get("user_id") or "")
    if not uid:
        raise HTTPException(401, "无法识别当前用户")

    row = await _latest_reaction_row(db, uid, req.message_id)
    if sentiment == "":
        if row is None:
            return {"code": 0, "data": {"message_id": req.message_id, "sentiment": None}}
        if row.reason in REACTION_REASONS:
            await db.delete(row)
            await db.commit()
        # 已有详细反馈：取消态度不改动反馈内容（详细反馈本身即点踩语义）
        return {"code": 0, "data": {"message_id": req.message_id, "sentiment": None}}

    if row is None:
        row = AiAnswerFeedback(
            conversation_id=req.conversation_id,
            message_id=req.message_id,
            session_id=(req.session_id or "").strip()[:64],
            user_id=uid,
            username=str(user.get("username") or ""),
            user_name=str(user.get("name") or ""),
            answer_excerpt=(req.answer_excerpt or "").strip()[:4000] or None,
            reason=sentiment,          # 占位；提交详细反馈时会被真实原因覆盖
            status="reaction",          # 工作台列表不计入（仅统计态度）
        )
        db.add(row)
    else:
        if row.reason in REACTION_REASONS:
            row.reason = sentiment
        else:
            # 已有详细反馈：本身就是点踩语义，无法再表达点赞；按 dislike 返回让前端回正
            return {"code": 0, "data": {"message_id": req.message_id, "sentiment": "dislike"}}
        if not row.answer_excerpt and req.answer_excerpt:
            row.answer_excerpt = req.answer_excerpt.strip()[:4000]
    await db.commit()
    return {"code": 0, "data": {"message_id": req.message_id, "sentiment": sentiment}}


@router.get("/reactions", summary="当前会话下我对各回答的 👍/👎 状态")
async def my_reactions(
    conversation_id: int = Query(..., description="会话 ID"),
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    uid = str(user.get("id") or user.get("user_id") or "")
    if not uid:
        raise HTTPException(401, "无法识别当前用户")
    rows = (await db.execute(
        select(AiAnswerFeedback.message_id, AiAnswerFeedback.reason)
        .where(AiAnswerFeedback.user_id == uid,
               AiAnswerFeedback.conversation_id == conversation_id,
               AiAnswerFeedback.message_id.isnot(None))
        .order_by(AiAnswerFeedback.created_at.asc())
    )).all()
    reactions: Dict[str, str] = {}
    for mid, reason in rows:
        if mid is not None and reason:
            # 占位行 like=点赞；dislike 和所有详细原因都表达「不满意」
            reactions[str(mid)] = "like" if reason == "like" else "dislike"
    return {"code": 0, "data": {"reactions": reactions}}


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
