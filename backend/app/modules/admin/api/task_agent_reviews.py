"""开发者界面的 TaskAgent 参与统计和人工审核。"""

import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal, get_args

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db
from app.core.llm_client import LLMError
from app.models.task import ArchiveReport, Task, TaskComment, TaskStatus, TaskType
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_agent_review import TaskAgentReview
from app.modules.admin.api.auth import require_permission
from app.modules.admin.api.dispatch_dev import PERM
from app.modules.admin.services.knowledge_service import actor_identities
from app.modules.admin.services.task_agent_review_ai import generate_ai_review_suggestion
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


def _submitted_ticket():
    return (
        Task.source.in_(("ai", "manual")),
        Task.task_type.in_((TaskType.PROBLEM, TaskType.BUG, TaskType.SUPPORT)),
        Task.status != TaskStatus.DRAFT,
    )


def _eligible_ticket():
    return (*_submitted_ticket(), Task.status != TaskStatus.CANCELED)


def _published_reply():
    return TaskComment.created_by == "U老师", TaskComment.is_public.is_(True)


def _review_scope(week: date | None, scope: Literal["week", "all"]):
    now = _utc_now()
    today = (now + BEIJING_OFFSET).date()
    current_week = today - timedelta(days=today.weekday())
    ticket_filters = [*_submitted_ticket(), Task.created_at <= now]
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
    return current_week, week, ticket_filters, reply_filters


def _review_queries(week: date | None, scope: Literal["week", "all"]):
    current_week, week, ticket_filters, reply_filters = _review_scope(week, scope)
    pool = select(Task.id, Task.created_at, Task.status).where(*ticket_filters).subquery()
    replies = (
        select(
            TaskComment.id.label("comment_id"),
            TaskComment.task_id,
            pool.c.created_at.label("ticket_created_at"),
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
                order_by=(TaskAgentReview.outcome.is_(None), TaskAgentReview.reviewed_at.desc(), TaskComment.id.desc()),
            ).label("review_rank"),
        )
        .join(pool, pool.c.id == TaskComment.task_id)
        .outerjoin(TaskAgentReview, TaskAgentReview.comment_id == TaskComment.id)
        .outerjoin(TaskAgentReplyOrigin, TaskAgentReplyOrigin.comment_id == TaskComment.id)
        .where(pool.c.status != TaskStatus.CANCELED, *reply_filters)
        .subquery()
    )
    return current_week, week, pool, replies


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


def _reply_groups(replies):
    outcome = replies.c.outcome
    mention = replies.c.has_mention == 1
    automatic = replies.c.has_automatic == 1
    advanced = outcome.in_(ADVANCED)
    return {
        "judged_tickets": outcome.in_(JUDGED),
        "advanced_tickets": advanced,
        "resolved_tickets": outcome == "resolved",
        "unreviewed": outcome.is_(None),
        **{key: outcome == key for key in get_args(Outcome)},
        "mention_only": mention & ~automatic,
        "automatic_only": ~mention & automatic,
        "mixed": mention & automatic,
        "unknown": ~mention & ~automatic,
        "mentioned": mention,
        "not_advanced": or_(outcome.is_(None), ~advanced),
        "not_resolved": advanced & (outcome != "resolved"),
    }


@router.get("/evaluation", summary="排查分析统计和人工审核列表")
async def evaluation(
    week: date | None = None,
    scope: Literal["week", "all"] = "week",
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    pending_only: bool = False,
    reply_source: Literal["all", "mentioned", "mention_only", "mixed", "automatic_only", "unknown"] = "all",
    order: Literal["oldest", "newest", "latest_reply"] = "latest_reply",
    db: AsyncSession = Depends(get_async_db),
    _user: dict = require_permission(PERM),
):
    current_week, week, pool, replies = _review_queries(week, scope)
    tickets, canceled = (await db.execute(select(
        func.count(case((pool.c.status != TaskStatus.CANCELED, 1))),
        func.count(case((pool.c.status == TaskStatus.CANCELED, 1))),
    ))).one()
    groups = _reply_groups(replies)
    queue_filter = replies.c.review_rank == 1
    if reply_source != "all":
        queue_filter &= groups[reply_source]
    if pending_only:
        queue_filter &= or_(groups["unreviewed"], groups["undetermined"])
    # 统计和明细共用同一张工单的审核锚点及分类条件。
    counts = (await db.execute(select(
        func.count().label("participated"),
        func.count(case((queue_filter, 1))).label("queue_total"),
        func.coalesce(func.sum(replies.c.reply_count), 0).label("replies"),
        *(func.count(case((groups[key], 1))).label(key) for key in (
            "judged_tickets", "advanced_tickets", "resolved_tickets", "unreviewed",
            *get_args(Outcome), "mention_only", "automatic_only", "mixed", "unknown",
        )),
    ).select_from(replies).where(replies.c.review_rank == 1))).mappings().one()
    counts = dict(counts)
    reply_sources = {key: counts.pop(key) for key in ("mention_only", "automatic_only", "mixed", "unknown")}

    listing = select(replies).where(queue_filter)
    # 按提单时间稳定分页，新增讨论不改变工单位置。旧客户端仍按最新回复排序。
    if order == "oldest":
        listing = listing.order_by(replies.c.ticket_created_at, replies.c.task_id)
    elif order == "newest":
        listing = listing.order_by(replies.c.ticket_created_at.desc(), replies.c.task_id.desc())
    else:
        listing = listing.order_by(replies.c.latest_reply_id.desc())
    rows = (await db.execute(listing.offset(offset).limit(limit))).mappings().all()
    return {"code": 0, "data": {
        "week_start": week.isoformat() if week else None,
        "current_week_start": current_week.isoformat(),
        "queue_total": counts.pop("queue_total"),
        "counts": {"tickets": tickets, **counts},
        "excluded_canceled": canceled,
        "reply_sources": reply_sources,
        "items": [_review_item(row) for row in rows],
    }}


@router.get("/evaluation/drill/{kind}", summary="排查漏斗分类工单明细")
async def evaluation_drill(
    kind: Literal[
        "total", "canceled", "tickets", "unanswered", "participated",
        "automatic_only", "mentioned", "mention_only", "mixed", "unknown",
        "judged_tickets", "not_advanced", "advanced_tickets", "not_resolved", "resolved_tickets",
        "unreviewed", Outcome,
    ],
    week: date | None = None,
    scope: Literal["week", "all"] = "week",
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_async_db),
    user: dict = require_permission(PERM),
):
    _, _, pool, replies = _review_queries(week, scope)
    if kind in ("total", "canceled", "tickets", "unanswered"):
        ids = select(pool.c.id)
        if kind == "canceled":
            ids = ids.where(pool.c.status == TaskStatus.CANCELED)
        elif kind != "total":
            ids = ids.where(pool.c.status != TaskStatus.CANCELED)
        if kind == "unanswered":
            ids = ids.where(~select(replies.c.task_id).where(replies.c.task_id == pool.c.id).exists())
    else:
        ids = select(replies.c.task_id).where(replies.c.review_rank == 1)
        if kind != "participated":
            ids = ids.where(_reply_groups(replies)[kind])
    # 盲审中的工单保留计数，不向审核人暴露原始标题。
    blind = select(ArchiveReport.id).where(
        ArchiveReport.task_id == Task.id, ArchiveReport.submit_status != "approved",
        ArchiveReport.reviewer.in_(await actor_identities(db, user)),
    ).exists()
    items = (await db.execute(
        select(Task.id, case((blind, None), else_=Task.title).label("title"), Task.created_at)
        .where(Task.id.in_(ids))
        .order_by(Task.created_at.desc(), Task.id.desc()).offset(offset).limit(limit)
    )).all()
    return {"code": 0, "data": [
        {"task_id": str(row.id), "title": row.title, "created_at": row.created_at.replace(tzinfo=timezone.utc).isoformat()}
        for row in items
    ]}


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
        select(Task.title, Task.description, Task.status, Task.metadata_info, Task.attachments)
        .where(Task.id == task_id, *_eligible_ticket(), teacher_reply)
    )).one_or_none()
    if ticket is None:
        raise HTTPException(status_code=404, detail="找不到可审核的工单")
    meta = ticket.metadata_info if isinstance(ticket.metadata_info, dict) else {}
    resolution_summary = meta.get("resolution_summary")
    if not isinstance(resolution_summary, str):
        resolution_summary = ""

    comments = (await db.execute(
        select(TaskComment.id, TaskComment.content, TaskComment.created_by, TaskComment.created_at,
               TaskComment.reply_to, TaskComment.attachments, TaskAgentReplyOrigin.trigger)
        .outerjoin(TaskAgentReplyOrigin, TaskAgentReplyOrigin.comment_id == TaskComment.id)
        .where(TaskComment.task_id == task_id, TaskComment.is_public.is_(True))
        .order_by(TaskComment.created_at, TaskComment.id)
    )).all()
    authors = await TicketService._get_user_map()
    return {"code": 0, "data": {
        "title": ticket.title,
        "description": ticket.description,
        "status": ticket.status.value,
        "attachments": ticket.attachments or [],
        "resolution_summary": resolution_summary,
        "comments": [
            {
                "id": str(comment.id),
                "content": comment.content,
                "author": authors.get(comment.created_by, comment.created_by),
                "is_teacher": comment.created_by == "U老师",
                "trigger": comment.trigger,
                "created_at": comment.created_at.replace(tzinfo=timezone.utc).isoformat(),
                "reply_to": str(comment.reply_to) if comment.reply_to is not None else None,
                "attachments": comment.attachments or [],
            }
            for comment in comments
        ],
    }}


@router.post("/evaluation/{comment_id}/ai-suggestion", summary="AI 预判 U 老师回复的审核结论")
async def ai_review_suggestion(
    comment_id: int = Path(ge=1, le=2**63 - 1),
    db: AsyncSession = Depends(get_async_db),
    _user: dict = require_permission(PERM),
):
    target = (await db.execute(
        select(TaskComment.task_id, Task.title, Task.description, Task.metadata_info)
        .join(Task, Task.id == TaskComment.task_id)
        .where(TaskComment.id == comment_id, *_published_reply(), *_eligible_ticket())
    )).one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="找不到可审核的 U 老师公开回复")

    meta = target.metadata_info if isinstance(target.metadata_info, dict) else {}
    resolution_summary = meta.get("resolution_summary")
    if not isinstance(resolution_summary, str):
        resolution_summary = ""

    rows = (await db.execute(
        select(TaskComment.id, TaskComment.content, TaskComment.created_by,
               TaskComment.created_at, TaskComment.attachments, TaskComment.is_public)
        .where(TaskComment.task_id == target.task_id, TaskComment.is_public.is_(True))
        .order_by(TaskComment.created_at, TaskComment.id)
    )).all()
    authors = await TicketService._get_user_map()
    comments = [
        {
            "id": str(row.id),
            "content": row.content or "",
            "author": authors.get(row.created_by, row.created_by),
            "created_by": row.created_by,
            "is_teacher": row.created_by == "U老师",
            "created_at": row.created_at.replace(tzinfo=timezone.utc).isoformat(),
            "attachments": row.attachments or [],
        }
        for row in rows
    ]
    target_comment = next((c for c in comments if c["id"] == str(comment_id)), None)
    if target_comment is None:
        raise HTTPException(status_code=404, detail="找不到可审核的 U 老师公开回复")

    try:
        suggestion = await generate_ai_review_suggestion(
            title=target.title or "",
            description=target.description or "",
            resolution_summary=resolution_summary,
            comments=comments,
            target_comment_id=comment_id,
        )
    except LLMError:
        raise HTTPException(status_code=503, detail="AI 预判暂不可用") from None
    except ValueError:
        raise HTTPException(status_code=502, detail="AI 预判结果无效") from None

    return {"code": 0, "data": {"comment_id": str(comment_id), **suggestion}}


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
