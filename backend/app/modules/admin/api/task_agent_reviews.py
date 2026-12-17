"""开发者界面的 TaskAgent 参与统计和人工审核。"""

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db
from app.models.task import Task, TaskComment, TaskStatus, TaskType
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_agent_review import TaskAgentReview
from app.modules.admin.api.auth import require_permission
from app.modules.admin.api.dispatch_dev import PERM
from app.modules.tasks.services.knowledge_review import raw_access_guard
from app.modules.tasks.services.ticket_service import TicketService

router = APIRouter(prefix="/dispatch-dev/task-agent", tags=["admin-dispatch-dev"])

Outcome = Literal["resolved", "root_cause", "advanced", "no_progress", "misleading", "undetermined", "out_of_scope"]
ADVANCED = ("resolved", "root_cause", "advanced")
JUDGED = (*ADVANCED, "no_progress", "misleading")
OPTIONAL_EVIDENCE = ("no_progress", "undetermined", "out_of_scope")
BEIJING_OFFSET = timedelta(hours=8)
EVIDENCE_REFERENCE = re.compile(r"^\[ta-ref:(\d+)\](?:\n|$)")
EVIDENCE_LITERAL = re.compile(r"^\\*\[ta-ref:")


class ReviewRequest(BaseModel):
    outcome: Outcome
    expected_outcome: Outcome | None = Field(
        default=None, description="取单时看到的结论；显式 null 表示该回复当时尚未审核",
    )
    evidence: str = Field(default="", max_length=1000)
    evidence_comment_id: int | None = Field(default=None, ge=1, le=2**63 - 1)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _eligible_ticket():
    return (
        Task.source.in_(("ai", "manual")),
        Task.task_type.in_((TaskType.PROBLEM, TaskType.BUG, TaskType.SUPPORT)),
        Task.status != TaskStatus.DRAFT,
    )


def _published_reply():
    return TaskComment.created_by == "U老师", TaskComment.is_public.is_(True)


def _review_queries(week: date | None, scope: Literal["week", "all"]):
    now = _utc_now()
    today = (now + BEIJING_OFFSET).date()
    current_week = today - timedelta(days=today.weekday())
    ticket_filters = [*_eligible_ticket(), Task.created_at <= now]
    reply_filters = [*_published_reply(), TaskComment.created_at <= now]
    if scope == "week":
        week = week or current_week - timedelta(weeks=1)
        if week.weekday() != 0 or not current_week - timedelta(weeks=8) <= week <= current_week:
            raise HTTPException(status_code=422, detail="请选择本周或近 8 个完整周的周一")
        # 按北京时间的提单周分组，之后的回复和审核结果也回填到该周。
        start = datetime.combine(week, time.min) - BEIJING_OFFSET
        end = start + timedelta(weeks=1)
        ticket_filters.extend((Task.created_at >= start, Task.created_at < end))
    elif week is not None:
        raise HTTPException(status_code=422, detail="整体累计无需指定统计周")
    cohort = (
        select(Task.id)
        .where(*ticket_filters)
        .subquery()
    )
    replies = (
        select(
            TaskComment.id.label("comment_id"),
            TaskComment.task_id,
            TaskComment.created_at,
            TaskAgentReview.outcome,
            TaskAgentReview.evidence,
            func.count().over(partition_by=TaskComment.task_id).label("reply_count"),
            func.max(TaskComment.id).over(partition_by=TaskComment.task_id).label("latest_reply_id"),
            func.max(case((TaskAgentReplyOrigin.trigger == "mention", 1), else_=0))
            .over(partition_by=TaskComment.task_id).label("has_mention"),
            # proactive=ai_summary 后 U老师 自主判断的主动回复，同属「系统自动」来源
            func.max(case((TaskAgentReplyOrigin.trigger.in_(("automatic_diagnosis", "proactive")), 1), else_=0))
            .over(partition_by=TaskComment.task_id).label("has_automatic"),
            func.row_number().over(
                partition_by=TaskComment.task_id,
                order_by=(TaskAgentReview.reviewed_at.desc(), TaskComment.id.desc()),
            ).label("review_rank"),
        )
        .join(cohort, cohort.c.id == TaskComment.task_id)
        .outerjoin(TaskAgentReview, TaskAgentReview.comment_id == TaskComment.id)
        .outerjoin(TaskAgentReplyOrigin, TaskAgentReplyOrigin.comment_id == TaskComment.id)
        .where(*reply_filters)
        .subquery()
    )
    return current_week, week, cohort, replies


def _review_item(row):
    evidence = row.evidence or ""
    reference = EVIDENCE_REFERENCE.match(evidence)
    if reference:
        evidence = evidence[reference.end():]
    elif evidence.startswith("\\") and EVIDENCE_LITERAL.match(evidence[1:]):
        evidence = evidence[1:]
    return {
        "task_id": str(row.task_id),
        "comment_id": str(row.comment_id),
        "reply_count": row.reply_count,
        "outcome": row.outcome,
        "evidence": evidence,
        "evidence_comment_id": reference.group(1) if reference else None,
        "created_at": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }


@router.get("/evaluation", summary="排查分析统计和人工审核列表")
async def evaluation(
    week: date | None = None,
    scope: Literal["week", "all"] = "week",
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    pending_only: bool = False,
    db: AsyncSession = Depends(get_async_db),
    _user: dict = require_permission(PERM),
):
    current_week, week, cohort, replies = _review_queries(week, scope)
    tickets = await db.scalar(select(func.count()).select_from(cohort))
    has_mention = replies.c.has_mention == 1
    has_automatic = replies.c.has_automatic == 1
    # 每张工单只用所选范围内最后保存的审核结果。未审核时，以最新回复作为审核锚点。
    counts = (await db.execute(select(
        func.count().label("participated"),
        func.count(case((replies.c.outcome.in_(JUDGED), 1))).label("judged_tickets"),
        func.count(case((replies.c.outcome.in_(ADVANCED), 1))).label("advanced_tickets"),
        func.count(case((replies.c.outcome == "resolved", 1))).label("resolved_tickets"),
        func.coalesce(func.sum(replies.c.reply_count), 0).label("replies"),
        func.count(case((replies.c.outcome.is_(None), 1))).label("unreviewed"),
        func.count(case((replies.c.outcome == "undetermined", 1))).label("undetermined"),
        func.count(case((replies.c.outcome == "misleading", 1))).label("misleading"),
        func.count(case((has_mention & ~has_automatic, 1))).label("mention_only"),
        func.count(case((~has_mention & has_automatic, 1))).label("automatic_only"),
        func.count(case((has_mention & has_automatic, 1))).label("mixed"),
        func.count(case((~has_mention & ~has_automatic, 1))).label("unknown"),
    ).select_from(replies).where(replies.c.review_rank == 1))).mappings().one()
    counts = dict(counts)
    reply_sources = {key: counts.pop(key) for key in ("mention_only", "automatic_only", "mixed", "unknown")}

    listing = select(replies).where(replies.c.review_rank == 1)
    if pending_only:
        listing = listing.where(or_(replies.c.outcome.is_(None), replies.c.outcome == "undetermined"))
    rows = (await db.execute(
        listing.order_by(replies.c.latest_reply_id.desc()).offset(offset).limit(limit)
    )).mappings().all()
    return {"code": 0, "data": {
        "week_start": week.isoformat() if week else None,
        "current_week_start": current_week.isoformat(),
        "counts": {"tickets": tickets, **counts},
        "reply_sources": reply_sources,
        "items": [_review_item(row) for row in rows],
    }}


@router.get("/evaluation/next", summary="取下一张待审核工单")
async def next_review(
    week: date | None = None,
    scope: Literal["week", "all"] = "all",
    include_deferred: bool = Query(False, description="同时取已标为待判定的工单"),
    before: int | None = Query(None, ge=1, le=2**63 - 1, description="使用上一次结果的 cursor 跳过该工单"),
    db: AsyncSession = Depends(get_async_db),
    _user: dict = require_permission(PERM),
):
    """只读取单。返回的 URL 相对于本请求地址，以保留网关的环境前缀。"""
    _, _, _, replies = _review_queries(week, scope)
    pending = replies.c.outcome.is_(None)
    if include_deferred:
        pending = or_(pending, replies.c.outcome == "undetermined")
    listing = select(replies).where(replies.c.review_rank == 1, pending)
    if before is not None:
        listing = listing.where(replies.c.latest_reply_id < before)
    row = (await db.execute(
        listing.order_by(replies.c.latest_reply_id.desc()).limit(1)
    )).mappings().first()
    if row is None:
        return {"code": 0, "data": None}
    return {"code": 0, "data": {
        **_review_item(row),
        "cursor": str(row.latest_reply_id),
        "context_url": f"tickets/{row.task_id}",
        "review_url": str(row.comment_id),
    }}


@router.get("/evaluation/tickets/{task_id}", summary="审核工单的公开讨论", dependencies=[Depends(raw_access_guard)])
async def review_context(
    task_id: int = Path(ge=1, le=2**63 - 1),
    db: AsyncSession = Depends(get_async_db),
    _user: dict = require_permission(PERM),
):
    teacher_reply = select(TaskComment.id).where(TaskComment.task_id == Task.id, *_published_reply()).exists()
    ticket = (await db.execute(
        select(Task.title, Task.description, Task.status)
        .where(Task.id == task_id, *_eligible_ticket(), teacher_reply)
    )).one_or_none()
    if ticket is None:
        raise HTTPException(status_code=404, detail="找不到可审核的工单")

    comments = (await db.execute(
        select(TaskComment.id, TaskComment.content, TaskComment.created_by, TaskComment.created_at, TaskComment.reply_to)
        .where(TaskComment.task_id == task_id, TaskComment.is_public.is_(True))
        .order_by(TaskComment.created_at, TaskComment.id)
    )).all()
    authors = await TicketService._get_user_map()
    return {"code": 0, "data": {
        "title": ticket.title,
        "description": ticket.description,
        "status": ticket.status.value,
        "comments": [
            {
                "id": str(comment.id),
                "content": comment.content,
                "author": authors.get(comment.created_by, comment.created_by),
                "is_teacher": comment.created_by == "U老师",
                "created_at": comment.created_at.replace(tzinfo=timezone.utc).isoformat(),
                "reply_to": str(comment.reply_to) if comment.reply_to is not None else None,
            }
            for comment in comments
        ],
    }}


@router.put("/evaluation/{comment_id}", summary="保存 U 老师回复的人工审核")
async def save_review(
    body: ReviewRequest,
    comment_id: int = Path(ge=1, le=2**63 - 1),
    db: AsyncSession = Depends(get_async_db),
    user: dict = require_permission(PERM),
):
    evidence = body.evidence.strip()
    if not (evidence or body.evidence_comment_id) and body.outcome not in OPTIONAL_EVIDENCE:
        raise HTTPException(status_code=422, detail="请选择一条讨论作为依据，或填写审核说明")

    # 同一回复的审核串行保存，兼容重复提交和首次并发写入。
    task_id = await db.scalar(
        select(TaskComment.task_id)
        .join(Task, Task.id == TaskComment.task_id)
        .where(TaskComment.id == comment_id, *_published_reply(), *_eligible_ticket())
        .with_for_update()
    )
    if task_id is None:
        raise HTTPException(status_code=404, detail="找不到可审核的 U 老师公开回复")
    if body.evidence_comment_id is not None:
        author = await db.scalar(select(TaskComment.created_by).where(
            TaskComment.id == body.evidence_comment_id, TaskComment.task_id == task_id, TaskComment.is_public.is_(True),
        ))
        if author is None:
            raise HTTPException(status_code=422, detail="判定依据必须是该工单的公开讨论")
        if body.outcome == "resolved" and author == "U老师" and not evidence:
            raise HTTPException(status_code=422, detail="直接解决需要工程师确认记录或补充验证说明")
        evidence = f"[ta-ref:{body.evidence_comment_id}]\n{evidence}".rstrip()
    elif EVIDENCE_LITERAL.match(evidence):
        evidence = "\\" + evidence
    if len(evidence) > 1000:
        raise HTTPException(status_code=422, detail="判定依据不能超过 1000 字")

    review = await db.get(TaskAgentReview, comment_id)
    current_outcome = review.outcome if review else None
    if "expected_outcome" in body.model_fields_set and current_outcome != body.expected_outcome:
        raise HTTPException(status_code=409, detail="审核结论已更新，请刷新后再提交")
    if review is None:
        review = TaskAgentReview(comment_id=comment_id)
        db.add(review)
    review.outcome = body.outcome
    review.evidence = evidence
    review.reviewer_id = str(user.get("id") or user["username"])
    review.reviewed_at = _utc_now()
    await db.commit()
    return {"code": 0, "data": {"comment_id": str(comment_id)}}
