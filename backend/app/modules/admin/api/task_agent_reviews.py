"""开发者界面的 TaskAgent 参与统计和人工审核。"""

from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, distinct, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db
from app.models.task import Task, TaskComment, TaskStatus, TaskType
from app.models.task_agent_review import TaskAgentReview
from app.modules.admin.api.auth import require_permission
from app.modules.admin.api.dispatch_dev import PERM

router = APIRouter(prefix="/dispatch-dev/task-agent", tags=["admin-dispatch-dev"])

Outcome = Literal["resolved", "root_cause", "advanced", "no_progress", "misleading", "undetermined", "out_of_scope"]
ADVANCED = ("resolved", "root_cause", "advanced")
JUDGED = (*ADVANCED, "no_progress", "misleading")
BEIJING_OFFSET = timedelta(hours=8)


class ReviewRequest(BaseModel):
    outcome: Outcome
    evidence: str = Field(max_length=1000)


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
    now = _utc_now()
    today = (now + BEIJING_OFFSET).date()
    current_week = today - timedelta(days=today.weekday())
    ticket_filters = [*_eligible_ticket(), Task.created_at <= now]
    reply_filters = [*_published_reply(), TaskComment.created_at <= now]
    if scope == "week":
        week = week or current_week - timedelta(weeks=1)
        if week.weekday() != 0 or not current_week - timedelta(weeks=8) <= week <= current_week:
            raise HTTPException(status_code=422, detail="请选择本周或近 8 个完整周的周一")
        # 工单和回复时间以 UTC 存储，周界按北京时间计算。
        start = datetime.combine(week, time.min) - BEIJING_OFFSET
        end = start + timedelta(weeks=1)
        ticket_filters.extend((Task.created_at >= start, Task.created_at < end))
        reply_filters.extend((TaskComment.created_at >= start, TaskComment.created_at < end))
    elif week is not None:
        raise HTTPException(status_code=422, detail="整体累计无需指定统计周")
    cohort = (
        select(Task.id)
        .where(*ticket_filters)
        .subquery()
    )
    tickets = await db.scalar(select(func.count()).select_from(cohort))
    replies = (
        select(
            TaskComment.id.label("comment_id"),
            TaskComment.task_id,
            TaskComment.created_at,
            TaskAgentReview.outcome,
            TaskAgentReview.evidence,
        )
        .join(cohort, cohort.c.id == TaskComment.task_id)
        .outerjoin(TaskAgentReview, TaskAgentReview.comment_id == TaskComment.id)
        .where(*reply_filters)
        .subquery()
    )
    counts = (await db.execute(select(
        func.count(distinct(replies.c.task_id)).label("participated"),
        func.count(distinct(case((replies.c.outcome.in_(JUDGED), replies.c.task_id)))).label("judged_tickets"),
        func.count(distinct(case((replies.c.outcome.in_(ADVANCED), replies.c.task_id)))).label("advanced_tickets"),
        func.count(distinct(case((replies.c.outcome == "resolved", replies.c.task_id)))).label("resolved_tickets"),
        func.count().label("replies"),
        func.count(case((replies.c.outcome.is_(None), 1))).label("unreviewed"),
        func.count(case((replies.c.outcome == "undetermined", 1))).label("undetermined"),
        func.count(case((replies.c.outcome == "misleading", 1))).label("misleading"),
    ).select_from(replies))).mappings().one()

    listing = select(replies)
    if pending_only:
        listing = listing.where(or_(replies.c.outcome.is_(None), replies.c.outcome == "undetermined"))
    rows = (await db.execute(
        listing.order_by(replies.c.comment_id.desc()).offset(offset).limit(limit)
    )).mappings().all()
    return {"code": 0, "data": {
        "week_start": week.isoformat() if week else None,
        "current_week_start": current_week.isoformat(),
        "counts": {"tickets": tickets, **counts},
        "items": [
            {
                **row,
                "task_id": str(row.task_id),
                "comment_id": str(row.comment_id),
                "created_at": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
            }
            for row in rows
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
    if not evidence:
        raise HTTPException(status_code=422, detail="请填写判定依据")

    # 同一回复的审核串行保存，兼容重复提交和首次并发写入。
    reply = await db.scalar(
        select(TaskComment.id)
        .join(Task, Task.id == TaskComment.task_id)
        .where(TaskComment.id == comment_id, *_published_reply(), *_eligible_ticket())
        .with_for_update()
    )
    if reply is None:
        raise HTTPException(status_code=404, detail="找不到可审核的 U 老师公开回复")

    review = await db.get(TaskAgentReview, comment_id)
    if review is None:
        review = TaskAgentReview(comment_id=comment_id)
        db.add(review)
    review.outcome = body.outcome
    review.evidence = evidence
    review.reviewer_id = str(user.get("id") or user["username"])
    review.reviewed_at = _utc_now()
    await db.commit()
    return {"code": 0, "data": {"comment_id": str(comment_id)}}
