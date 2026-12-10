"""工作台「问答反馈」管理 API（1203 v1）。

列表 / 处理状态 / 一键采纳为知识补充（工作台侧把好反馈转成待补充知识点，
复用现有知识补充的提工单 + 审核 + 即时入库链路）。
"""
import hashlib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_db as get_db
from app.models.ai_feedback import AiAnswerFeedback
from app.models.kb_supplement import KbSupplementQuestion
from app.modules.admin.api.auth import get_current_active_user_from_token
from app.modules.admin.api.kb_scope import is_kb_superuser

router = APIRouter(prefix="/ai-feedbacks", tags=["admin-ai-feedback"])

OPERATORS = {x.strip() for x in os.getenv("KB_SUPPLEMENT_OPERATORS", "胡健楠").split(",")
             if x.strip()}
REVIEWERS = {x.strip() for x in os.getenv(
    "KB_SUPPLEMENT_REVIEWERS",
    "董华来,罗昊,胡健楠,贾爽,张文星,耿洪秀,张俊磊,白永奇",
).split(",") if x.strip()}

STATUSES = ("pending", "accepted", "rejected")
REASON_LABELS = {
    "unsolved": "没解决我的问题",
    "wrong": "答案不对",
    "incomplete": "信息不全",
    "other": "其他",
}


def _can_manage(user: Dict[str, Any]) -> bool:
    if "admin" in (user.get("permissions") or []):
        return True
    if is_kb_superuser(user):
        return True
    names = {str(user.get("name") or ""), str(user.get("username") or "")}
    return bool(names & (OPERATORS | REVIEWERS))


def _require_manager(user: Dict[str, Any]) -> Dict[str, Any]:
    if not _can_manage(user):
        raise HTTPException(403, "仅知识库管理员可查看问答反馈")
    return user


def _parse_json(raw: Optional[str]):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _out(row: AiAnswerFeedback) -> Dict[str, Any]:
    return {
        "id": row.id,
        "conversation_id": row.conversation_id,
        "message_id": row.message_id,
        "session_id": row.session_id,
        "user_id": row.user_id,
        "username": row.username or "",
        "user_name": row.user_name or "",
        "question": row.question or "",
        "answer_excerpt": row.answer_excerpt or "",
        "sources": _parse_json(row.sources) or [],
        "dialog_context": _parse_json(row.dialog_context) or [],
        "reason": row.reason,
        "reason_label": REASON_LABELS.get(row.reason, row.reason),
        # 1204：👍 占位行 reason='like'；其余（点踩占位/详细反馈）一律 dislike
        "sentiment": "like" if row.reason == "like" else "dislike",
        "content": row.content or "",
        "images": _parse_json(row.images) or [],
        "status": row.status,
        "supplement_question_id": row.supplement_question_id or "",
        "reward_cents": int(row.reward_cents or 0),
        "review_comment": row.review_comment or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
    }


@router.get("", summary="问答反馈列表")
async def list_feedbacks(
    status: str = Query("", description="pending/accepted/rejected；空=全部"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    _require_manager(user)
    # 1204：纯 👍/👎 反应行（status=reaction）只做态度统计，不改动现有反馈工作台
    stmt = (select(AiAnswerFeedback)
            .where(AiAnswerFeedback.status != "reaction")
            .order_by(AiAnswerFeedback.created_at.desc()))
    if status:
        if status not in STATUSES:
            raise HTTPException(400, "状态不合法")
        stmt = stmt.where(AiAnswerFeedback.status == status)
    rows = (await db.execute(stmt.offset(offset).limit(limit))).scalars().all()

    counts = dict((await db.execute(
        select(AiAnswerFeedback.status, func.count())
        .where(AiAnswerFeedback.status != "reaction")
        .group_by(AiAnswerFeedback.status))).all())
    return {
        "code": 0,
        "data": {
            "items": [_out(r) for r in rows],
            "counts": {s: int(counts.get(s, 0)) for s in STATUSES},
            "total": sum(int(v) for v in counts.values()),
        },
    }


class StatusReq(BaseModel):
    status: str = Field(..., max_length=24)
    comment: str = Field("", max_length=512)


@router.post("/{fid}/status", summary="更新反馈处理状态")
async def update_status(
    fid: str,
    req: StatusReq,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    _require_manager(user)
    if req.status not in STATUSES:
        raise HTTPException(400, "状态不合法")
    row = await db.get(AiAnswerFeedback, fid)
    if not row:
        raise HTTPException(404, "反馈不存在")
    row.status = req.status
    row.review_comment = (req.comment or "").strip()[:512] or None
    row.reviewer_id = str(user.get("id") or user.get("user_id") or "")
    row.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    return {"code": 0, "data": _out(row)}


@router.post("/{fid}/to-supplement", summary="采纳为知识补充（生成待补充知识点）")
async def to_supplement(
    fid: str,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    _require_manager(user)
    row = await db.get(AiAnswerFeedback, fid)
    if not row:
        raise HTTPException(404, "反馈不存在")
    if row.supplement_question_id:
        q = await db.get(KbSupplementQuestion, row.supplement_question_id)
        if q:
            return {"code": 0, "data": {"question_id": q.id, "created": False}}

    title = (row.question or "").strip()
    if not title:
        title = f"用户反馈：{(row.answer_excerpt or '')[:40]}"
    title = title[:200]
    desc_lines = [
        f"【用户反馈】{REASON_LABELS.get(row.reason, row.reason)}："
        f"{(row.content or '（未填写具体描述）')}",
    ]
    if row.answer_excerpt:
        desc_lines.append(f"【当时的 AI 回答】{row.answer_excerpt[:800]}")
    description = "\n\n".join(desc_lines)[:4000]

    qid = "fb" + hashlib.md5(fid.encode("utf-8")).hexdigest()[:16]
    env = "prod" if str(settings.APP_ENV).lower() in ("prod", "production") else "test"
    q = await db.get(KbSupplementQuestion, qid)
    if q is None:
        q = KbSupplementQuestion(
            id=qid,
            week_date=datetime.now().strftime("%Y%m%d"),
            env=env,
            title=title,
            description=description,
            qtype="其他",
            hit_count=1,
            status="open",
            pushed_at=datetime.now(timezone.utc),
        )
        db.add(q)
    row.status = "accepted"
    row.supplement_question_id = qid
    row.reviewer_id = str(user.get("id") or user.get("user_id") or "")
    row.reviewed_at = datetime.now(timezone.utc)
    await db.commit()
    return {"code": 0, "data": {"question_id": qid, "created": True}}
