"""用户自助知识补充（ORS-1332）。

与后台「知识补充」共用 kb_supplement_questions / kb_supplement_drafts：
- source=gap：漏斗缺口知识点（原有链路）
- source=user：用户自助投稿（本模块）
用户只负责提交标题/正文（可选关联 USP 版本），审核人复用后台审核页；
通过后仍走 kb_supplement.approve_question 的落盘 + 按篇增量入库 + 奖励链路。
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_db as get_db
from app.models.ai_feedback import AiAnswerFeedback
from app.models.kb_supplement import KbSupplementDraft, KbSupplementQuestion
from app.models.usp_version import UspVersion
from app.models.wxpay import RewardRecord
from app.modules.admin.services.product_versions import version_product
from app.modules.call.api.auth import get_current_active_user_from_token

router = APIRouter(prefix="/kb", tags=["call-kb"])
logger = logging.getLogger(__name__)

SIMILAR_THRESHOLD = float(os.getenv("KB_SIMILAR_THRESHOLD", "0.55"))
TITLE_THRESHOLD = float(os.getenv("KB_SIMILAR_TITLE_THRESHOLD", "0.72"))
DAILY_LIMIT = int(os.getenv("KB_SELF_SUPPLEMENT_DAILY_LIMIT", "5"))
MAX_TITLE = 100
MAX_CONTENT = 20000
ALLOWED_STATUSES = ("open", "submitted", "reviewing", "ticketed", "approved", "rejected")


def _uid(user: Dict[str, Any]) -> str:
    return str(user.get("id") or user.get("user_id") or "")


def _uname(user: Dict[str, Any]) -> str:
    return str(user.get("name") or user.get("username") or "")


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip().lower())


def _qid(title: str) -> str:
    return "u_" + hashlib.sha256(_norm(title).encode("utf-8")).hexdigest()[:24]


def _snippet(text: Optional[str], limit: int = 240) -> str:
    value = re.sub(r"\s+", " ", (text or "")).strip()
    return value[:limit]


def _http_detail(code: str, message: str, **extra: Any) -> Dict[str, Any]:
    return {"code": code, "message": message, **extra}


async def _ai_similar(request: Request, query: str, top_k: int) -> List[dict]:
    auth = request.headers.get("Authorization", "")
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(
                f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/kb/similar",
                params={"q": query, "top_k": top_k},
                headers={"Authorization": auth} if auth else {},
            )
            response.raise_for_status()
            payload = response.json()
            items = payload.get("items") if isinstance(payload, dict) else None
            return [item for item in (items or []) if isinstance(item, dict)]
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[kb-self] AI 相似检索失败: {type(exc).__name__}: {str(exc)[:200]}")
        return []


async def _db_similar(
    db: AsyncSession,
    query: str,
    *,
    top_k: int = 5,
    exclude_qid: str = "",
) -> List[dict]:
    rows = (await db.execute(
        select(KbSupplementQuestion)
        .where(KbSupplementQuestion.status.in_(ALLOWED_STATUSES))
        .order_by(KbSupplementQuestion.updated_at.desc())
        .limit(1000)
    )).scalars().all()
    needle = _norm(query)
    if not needle:
        return []
    items = []
    for row in rows:
        if exclude_qid and row.id == exclude_qid:
            continue
        title = _norm(row.title or "")
        if not title:
            continue
        ratio = difflib.SequenceMatcher(None, needle, title).ratio()
        if needle in title or title in needle:
            ratio = max(ratio, 0.95)
        if ratio < TITLE_THRESHOLD:
            continue
        items.append({
            "kind": "supplement",
            "id": row.id,
            "title": row.title,
            "snippet": _snippet(row.description or row.title),
            "status": row.status,
            "source": row.source or "gap",
            "submitter_name": row.submitter_name or "",
            "usp_version": row.usp_version or "",
            "score": round(ratio, 3),
        })
    items.sort(key=lambda item: item["score"], reverse=True)
    return items[:top_k]


async def _collect_similar(
    request: Request,
    db: AsyncSession,
    query: str,
    *,
    top_k: int = 5,
    exclude_qid: str = "",
) -> Dict[str, Any]:
    kb_items = await _ai_similar(request, query, top_k)
    db_items = await _db_similar(db, query, top_k=top_k, exclude_qid=exclude_qid)
    items = kb_items + db_items
    # 同一标题只留分数最高的一条；来源不同都保留（待审核投稿和已入库文档需要都看到）
    deduped: Dict[tuple, dict] = {}
    for item in items:
        key = (item.get("kind"), _norm(str(item.get("title") or "")))
        if not key[1]:
            continue
        if key not in deduped or float(item.get("score") or 0) > float(deduped[key].get("score") or 0):
            deduped[key] = item
    ordered = sorted(deduped.values(), key=lambda item: float(item.get("score") or 0), reverse=True)[:top_k]
    high = any(
        (item.get("kind") == "kb" and float(item.get("score") or 0) >= SIMILAR_THRESHOLD)
        or (item.get("kind") == "supplement" and float(item.get("score") or 0) >= TITLE_THRESHOLD)
        for item in ordered
    )
    return {"items": ordered, "high_similarity": high, "threshold": SIMILAR_THRESHOLD}


def _valid_version(version: Optional[str]) -> Optional[str]:
    value = (version or "").strip()
    if not value:
        return None
    if not re.fullmatch(r"[vV]?\d+\.\d+(?:\.\d+)?", value):
        raise HTTPException(400, "版本号格式不正确")
    return value.lstrip("vV")


class SupplementCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=MAX_TITLE)
    content: str = Field(..., min_length=10, max_length=MAX_CONTENT)
    related_usp: bool = False
    usp_version: Optional[str] = Field(None, max_length=32)
    duplicate_ack: bool = False
    feedback_id: Optional[str] = Field(None, max_length=36)


class SupplementUpdate(BaseModel):
    content: str = Field(..., min_length=10, max_length=MAX_CONTENT)
    related_usp: bool = False
    usp_version: Optional[str] = Field(None, max_length=32)
    duplicate_ack: bool = False


def _user_item(row: KbSupplementQuestion, reward: Optional[RewardRecord] = None) -> dict:
    return {
        "id": row.id,
        "title": row.title,
        "status": row.status,
        "usp_version": row.usp_version or "",
        "review_comment": row.review_comment or "",
        "reward_cents": int(row.reward_cents or 0),
        "created_at": row.created_at.isoformat() if row.created_at else "",
        "updated_at": row.updated_at.isoformat() if row.updated_at else "",
        "reward": {
            "amount": int(reward.amount or 0) if reward else 0,
            "status": reward.status if reward else "",
        },
    }


@router.get("/similar", summary="用户投稿前相似知识检索")
async def similar_knowledge(
    request: Request,
    q: str = Query(..., min_length=1, max_length=500),
    top_k: int = Query(3, ge=1, le=10),
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    if not _uid(user):
        raise HTTPException(401, "无法识别当前用户")
    query = (q or "").strip()
    if len(query) < 2:
        return {"code": 0, "data": {"items": [], "high_similarity": False, "threshold": SIMILAR_THRESHOLD}}
    return {"code": 0, "data": await _collect_similar(request, db, query, top_k=top_k)}


class AnswerPreviewReq(BaseModel):
    q: str = Field(..., min_length=1, max_length=500)


@router.post("/answer-preview", summary="检索 + 大模型预览 AI 会怎么回答")
async def answer_preview(
    request: Request,
    req: AnswerPreviewReq,
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    if not _uid(user):
        raise HTTPException(401, "无法识别当前用户")
    query = (req.q or "").strip()
    if len(query) < 2:
        return {"code": 0, "data": {"answer": "", "sources": [], "has_knowledge": False}}
    auth = request.headers.get("Authorization", "")
    try:
        async with httpx.AsyncClient(timeout=35) as client:
            response = await client.post(
                f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/kb/answer-preview",
                json={"q": query, "top_k": 3},
                headers={"Authorization": auth} if auth else {},
            )
            response.raise_for_status()
            payload = response.json()
            data = payload if isinstance(payload, dict) else {"answer": "", "sources": [], "has_knowledge": False}
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[kb-self] AI 回答预览失败: {type(exc).__name__}: {str(exc)[:200]}")
        data = {"answer": "", "sources": [], "has_knowledge": False, "degraded": True}
    return {"code": 0, "data": data}


@router.post("/supplements", summary="提交自助知识补充")
async def create_supplement(
    request: Request,
    req: SupplementCreate,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    uid = _uid(user)
    if not uid:
        raise HTTPException(401, "无法识别当前用户")
    title = re.sub(r"\s+", " ", req.title or "").strip()
    content = (req.content or "").strip()
    if len(title) < 2:
        raise HTTPException(400, "标题太短")
    if len(content) < 10:
        raise HTTPException(400, "内容太短，请写清楚现象/步骤/结论")

    # 频率限制：每人每天最多 N 条
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    recent = (await db.execute(
        select(func.count(KbSupplementQuestion.id)).where(
            KbSupplementQuestion.source == "user",
            KbSupplementQuestion.submitter_id == uid,
            KbSupplementQuestion.created_at >= since,
        )
    )).scalar() or 0
    if recent >= DAILY_LIMIT:
        raise HTTPException(429, f"今天提交已达上限（{DAILY_LIMIT} 条），请明天再试")

    usp_version = _valid_version(req.usp_version) if req.related_usp else None
    if usp_version:
        known = {
            str(value).lstrip("vV")
            for value in (await db.execute(select(UspVersion.version_id))).scalars().all()
            if version_product(str(value)) == "usp"
        }
        if usp_version not in known:
            raise HTTPException(400, "关联版本不存在，请刷新版本列表后重试")

    # 服务端重新检索一遍，不信任前端传的 similar_hits
    similar = await _collect_similar(request, db, f"{title}\n{content[:300]}", top_k=3)
    if similar["high_similarity"] and not req.duplicate_ack:
        raise HTTPException(409, detail=_http_detail(
            "DUPLICATE_WARNING",
            "发现相似知识，请先确认后再提交",
            items=similar["items"],
            threshold=similar["threshold"],
        ))

    qid = _qid(title)
    existing = await db.get(KbSupplementQuestion, qid)
    if existing is not None:
        if existing.status in ("submitted", "reviewing", "approved", "ticketed"):
            raise HTTPException(409, detail=_http_detail(
                "ALREADY_EXISTS", "相同标题的知识点已提交或已入库", id=qid))
        if existing.source != "user":
            raise HTTPException(409, detail=_http_detail(
                "ALREADY_EXISTS", "相同标题已被知识库收录，请先查看相似结果", id=qid))
        # 驳回后允许修改重提
        existing.title = title
        existing.description = content[:200]
        existing.usp_version = usp_version
        existing.status = "submitted"
        existing.review_comment = None
        existing.similar_hits = json.dumps(similar["items"], ensure_ascii=False)[:8000]
        existing.duplicate_ack = bool(req.duplicate_ack)
        draft = (await db.execute(
            select(KbSupplementDraft).where(
                KbSupplementDraft.question_id == qid,
                KbSupplementDraft.author_id == uid,
            ).limit(1)
        )).scalars().first()
        if draft is None:
            db.add(KbSupplementDraft(
                question_id=qid, author_id=uid, author_name=_uname(user),
                content_md=content, is_merged=False,
            ))
        else:
            draft.content_md = content
            draft.author_name = _uname(user)
        await db.commit()
        return {"code": 0, "data": {"id": qid, "status": "submitted", "resubmitted": True}}

    row = KbSupplementQuestion(
        id=qid,
        week_date=date.today().strftime("%Y%m%d"),
        env=os.getenv("KB_SUPPLEMENT_ENV", "prod"),
        title=title,
        description=content[:200],
        qtype="用户投稿",
        hit_count=0,
        status="submitted",
        source="user",
        submitter_id=uid,
        submitter_name=_uname(user),
        feedback_id=(req.feedback_id or "").strip() or None,
        usp_version=usp_version,
        similar_hits=json.dumps(similar["items"], ensure_ascii=False)[:8000],
        duplicate_ack=bool(req.duplicate_ack),
    )
    db.add(row)
    db.add(KbSupplementDraft(
        question_id=qid, author_id=uid, author_name=_uname(user),
        content_md=content, is_merged=False,
    ))
    if req.feedback_id:
        feedback = await db.get(AiAnswerFeedback, req.feedback_id)
        if feedback is not None and str(feedback.user_id) == uid:
            feedback.supplement_question_id = qid
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409, detail=_http_detail(
            "ALREADY_EXISTS", "相同标题的知识点已有人提交，请刷新后查看", id=qid))
    return {"code": 0, "data": {"id": qid, "status": "submitted", "resubmitted": False}}


@router.get("/supplements/mine", summary="我的知识投稿")
async def my_supplements(
    status: str = Query("", max_length=24),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    uid = _uid(user)
    if not uid:
        raise HTTPException(401, "无法识别当前用户")
    conditions = [KbSupplementQuestion.source == "user", KbSupplementQuestion.submitter_id == uid]
    if status and status in ALLOWED_STATUSES:
        conditions.append(KbSupplementQuestion.status == status)
    total = (await db.execute(
        select(func.count(KbSupplementQuestion.id)).where(*conditions)
    )).scalar() or 0
    rows = (await db.execute(
        select(KbSupplementQuestion)
        .where(*conditions)
        .order_by(KbSupplementQuestion.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )).scalars().all()
    rewards: Dict[str, RewardRecord] = {}
    ids = [row.id for row in rows]
    if ids:
        reward_rows = (await db.execute(
            select(RewardRecord).where(
                RewardRecord.source_type == "kb_supplement_user",
                RewardRecord.source_id.in_(ids),
            )
        )).scalars().all()
        rewards = {str(item.source_id): item for item in reward_rows}
    return {"code": 0, "data": {
        "items": [_user_item(row, rewards.get(row.id)) for row in rows],
        "total": int(total),
        "page": page,
        "page_size": page_size,
    }}


@router.get("/supplements/{qid}", summary="我的知识投稿详情")
async def my_supplement_detail(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    uid = _uid(user)
    row = await db.get(KbSupplementQuestion, qid)
    if row is None or row.source != "user" or str(row.submitter_id or "") != uid:
        raise HTTPException(404, "投稿不存在")
    draft = (await db.execute(
        select(KbSupplementDraft).where(
            KbSupplementDraft.question_id == qid,
            KbSupplementDraft.author_id == uid,
        ).order_by(KbSupplementDraft.updated_at.desc()).limit(1)
    )).scalars().first()
    data = _user_item(row)
    data["content"] = draft.content_md if draft else ""
    data["related_usp"] = bool(row.usp_version)
    return {"code": 0, "data": data}


@router.put("/supplements/{qid}", summary="修改我的知识投稿（待审核/驳回）")
async def update_supplement(
    qid: str,
    req: SupplementUpdate,
    db: AsyncSession = Depends(get_db),
    user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    uid = _uid(user)
    row = await db.get(KbSupplementQuestion, qid)
    if row is None or row.source != "user" or str(row.submitter_id or "") != uid:
        raise HTTPException(404, "投稿不存在")
    if row.status not in ("submitted", "rejected"):
        raise HTTPException(400, "当前状态不可修改")
    content = (req.content or "").strip()
    if len(content) < 10:
        raise HTTPException(400, "内容太短，请写清楚现象/步骤/结论")
    usp_version = _valid_version(req.usp_version) if req.related_usp else None
    if usp_version:
        known = {
            str(value).lstrip("vV")
            for value in (await db.execute(select(UspVersion.version_id))).scalars().all()
            if version_product(str(value)) == "usp"
        }
        if usp_version not in known:
            raise HTTPException(400, "关联版本不存在，请刷新版本列表后重试")
    draft = (await db.execute(
        select(KbSupplementDraft).where(
            KbSupplementDraft.question_id == qid,
            KbSupplementDraft.author_id == uid,
        ).limit(1)
    )).scalars().first()
    if draft is None:
        db.add(KbSupplementDraft(
            question_id=qid, author_id=uid, author_name=_uname(user),
            content_md=content, is_merged=False,
        ))
    else:
        draft.content_md = content
        draft.author_name = _uname(user)
    row.description = content[:200]
    row.usp_version = usp_version
    row.duplicate_ack = bool(req.duplicate_ack)
    if row.status == "rejected":
        row.status = "submitted"
        row.review_comment = None
    await db.commit()
    return {"code": 0, "data": {"id": qid, "status": row.status}}
