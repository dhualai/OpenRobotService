"""主动讨论的存储边界。业务判断由 AI 执行，发布和水位线在同一事务内提交。"""
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func

from app.core.config import settings
from app.models.task import Task, TaskComment
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_proactive_pending import TaskProactivePending

logger = logging.getLogger(__name__)
CLAIM_TTL = 300
QUIET_SECONDS = 10
RETRY_DELAYS = (5, 20)


def record_change(db, comment, deleting=False):
    """与评论同一事务。按工单串行合并发言，编辑已处理的评论也能重新触发。"""
    if not comment.is_public or comment.created_by in ("U老师", "system"):
        return
    with db.no_autoflush:
        db.query(Task.id).filter_by(id=comment.task_id).with_for_update().one()
    db.flush()
    pending = db.get(TaskProactivePending, comment.task_id, with_for_update=True)
    ids = list(pending.comment_ids) if pending else []
    if comment.id in ids:
        ids.remove(comment.id)
    if not deleting:
        ids.append(comment.id)
    if not ids:
        if pending:
            db.delete(pending)
        return
    if pending is None:
        pending = TaskProactivePending(task_id=comment.task_id)
        db.add(pending)
    pending.comment_ids = ids
    pending.failures = 0
    pending.ready_at = int(time.time()) + QUIET_SECONDS


def due_tasks(db, after=0):
    """Redis 丢失或消费者退出后，分页补投到期未确认的工单。"""
    now = int(time.time())
    claimed = Task.metadata_info["ai_proactive_claim_epoch"].as_integer()
    rows = db.query(TaskProactivePending.task_id).join(Task, Task.id == TaskProactivePending.task_id).filter(
        TaskProactivePending.ready_at <= now, TaskProactivePending.task_id > after,
        func.coalesce(claimed, 0) <= now - CLAIM_TTL,
    ).order_by(TaskProactivePending.task_id).limit(100)
    return [row.task_id for row in rows]


def _revision(task, rows, pending):
    # 不依赖秒级 updated_at。旧入口直接写评论或修改工单也会使先前判断失效。
    data = [task.title, task.description, task.attachments, task.task_type.value,
            pending.comment_ids if pending else [],
            [(r.id, r.created_by, r.content, r.attachments, r.reply_to) for r in rows]]
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def enqueue_comment(comment):
    """只传工单号，后续发言延后同一个唤醒。Redis 不可用时由待办扫描补投。"""
    if not comment.is_public or comment.created_by in ("U老师", "system"):
        return
    try:
        from redis.asyncio import Redis
        async with Redis(host=settings.REDIS_HOST, port=settings.REDIS_PORT, db=settings.REDIS_DB,
                         socket_connect_timeout=1, socket_timeout=1) as redis:
            await redis.zadd(settings.PROACTIVE_WORKER_QUEUE + ":scheduled",
                             {str(comment.task_id): int(time.time()) + QUIET_SECONDS})
    except Exception:
        logger.warning("主动讨论入队失败 comment=%s", comment.id, exc_info=True)


class Change(BaseModel):
    operation: Literal["claim", "checkpoint", "release", "finish", "publish", "retry"]
    token: str = Field(default="", max_length=64)
    revision: str = Field(default="", max_length=64)
    expected_checked: int = Field(default=0, ge=0)
    anchor: int = Field(default=0, ge=0)
    action: Literal["skip", "reply", "investigate"] = "skip"
    reason: str = Field(default="", max_length=2000)
    query: str = Field(default="", max_length=2000)
    content: str = Field(default="", max_length=2000)


def snapshot(db, task_id):
    task = db.get(Task, task_id)
    if task is None:
        return None
    meta = task.metadata_info or {}
    # 白名单避免把内部评论、旧版混合摘要、锁令牌或整个 metadata 交给模型。
    public = {key: meta[key] for key in (
        "ai_participation_mode", "ai_proactive_checked_comment_id", "ai_proactive_last_reply_epoch",
        "ai_proactive_reply_day", "ai_proactive_reply_day_count",
    ) if key in meta}
    if meta.get("ai_summary_public_only") is True:
        public["ai_summary"] = meta.get("ai_summary") or ""
    rows = db.query(TaskComment).filter_by(task_id=task_id, is_public=True).order_by(TaskComment.id).all()
    pending = db.get(TaskProactivePending, task_id)
    public_ids = {r.id for r in rows}
    authors = {}
    comments = []
    for row in rows:
        author = row.created_by
        if author not in ("system", "U老师"):
            author = authors.setdefault(author, f"用户{len(authors) + 1}")
        comments.append(dict(id=row.id, author=author, created_by=author, content=row.content,
                             reply_to=row.reply_to if row.reply_to in public_ids else None,
                             is_human=author not in ("system", "U老师"), attachments=row.attachments or []))
    return {
        "task": dict(id=task.id, title=task.title or "", description=task.description or "",
                     status=task.status.value, task_type=task.task_type.value, priority=task.priority.value,
                     project_id=str(task.project_id or ""), project_name=task.project_name,
                     assigned_to=task.assigned_to, created_at=str(task.created_at), attachments=task.attachments or []),
        "metadata": public, "comments": comments, "revision": _revision(task, rows, pending),
        "pending_ids": pending.comment_ids if pending else [], "ready_at": pending.ready_at if pending else 0,
    }


def change(db, task_id, cmd):
    task = db.query(Task).filter_by(id=task_id).populate_existing().with_for_update().first()
    if task is None:
        return {"ok": False}
    meta = dict(task.metadata_info or {})
    now = int(time.time())
    checked = int(meta.get("ai_proactive_checked_comment_id") or 0)
    owner = meta.get("ai_proactive_claim_token")
    live = owner and now - int(meta.get("ai_proactive_claim_epoch") or 0) < CLAIM_TTL
    mode = str(meta.get("ai_participation_mode") or "active").strip().lower()
    active = mode == "active" and task.status.value in ("new", "in_progress", "pending")
    op = cmd.operation
    comment = None
    pending = db.get(TaskProactivePending, task_id, with_for_update=True)
    if op not in ("claim", "checkpoint") and (not cmd.token or owner != cmd.token):
        return {"ok": False}
    if op != "release":
        rows = db.query(TaskComment).filter_by(task_id=task_id, is_public=True).order_by(
            TaskComment.id).populate_existing().with_for_update().all()
        revision = _revision(task, rows, pending)
        expected = cmd.revision if op in ("claim", "checkpoint") else meta.get("ai_proactive_claim_revision")
        if expected and expected != revision:
            # 原有旧版 finish 只消费过期快照里的旧评论，不确认新事务中的待办。
            if op != "finish" or pending or not rows or rows[-1].id <= cmd.anchor:
                return {"ok": False, "reason": "discussion_changed"}
    if op == "claim":
        if not active or not cmd.token or live or checked != cmd.expected_checked:
            return {"ok": False}
        if pending and pending.ready_at > now:
            return {"ok": False}
        meta.update(ai_proactive_claim_token=cmd.token, ai_proactive_claim_epoch=now,
                    ai_proactive_claim_revision=revision)
    else:
        if op == "checkpoint":
            if live or checked != cmd.expected_checked or (cmd.anchor <= checked and not pending):
                return {"ok": False}
        if op == "retry":
            if pending is None:
                pending = TaskProactivePending(task_id=task_id, comment_ids=[cmd.anchor], failures=0)
                db.add(pending)
            pending.failures += 1
            if pending.failures <= len(RETRY_DELAYS):
                pending.ready_at = now + RETRY_DELAYS[pending.failures - 1]
                meta["ai_proactive_last_decision"] = dict(action="retry", reason=cmd.reason[:200], at=now)
            else:
                op = "exhausted"
        if op == "publish":
            if not active or not live or not cmd.content.strip() or (cmd.anchor <= checked and not pending):
                return {"ok": False}
            if not rows or rows[-1].id != cmd.anchor:
                return {"ok": False}
            comment = TaskComment(task_id=task_id, created_by="U老师", content=cmd.content, is_public=True)
            db.add(comment)
            db.flush()
            db.add(TaskAgentReplyOrigin(comment_id=comment.id, trigger="proactive"))
            task.reply_count = (task.reply_count or 0) + 1
            stamp = datetime.fromtimestamp(now, timezone.utc)
            day = stamp.strftime("%Y-%m-%d")
            count = meta.get("ai_proactive_reply_day_count", 0) if meta.get("ai_proactive_reply_day") == day else 0
            meta.update(ai_proactive_reply_day=day, ai_proactive_reply_day_count=int(count or 0) + 1,
                        ai_proactive_last_reply_epoch=now, ai_proactive_last_reply_comment_id=comment.id,
                        ai_proactive_last_reply_at=stamp.strftime("%Y-%m-%d %H:%M:%S UTC"),
                        ai_proactive_last_query=cmd.query[:200])
        if op not in ("release", "retry"):
            if pending:
                db.delete(pending)
            meta["ai_proactive_checked_comment_id"] = max(checked, comment.id if comment else cmd.anchor)
            action = cmd.action if comment else ("failed" if op == "exhausted" else "skip")
            meta["ai_proactive_last_decision"] = dict(action=action, reason=cmd.reason[:200], at=now)
        if op != "checkpoint":
            meta.pop("ai_proactive_claim_token", None)
            meta.pop("ai_proactive_claim_epoch", None)
            meta.pop("ai_proactive_claim_revision", None)
    task.metadata_info = meta
    db.flush()
    return {"ok": True, "comment_id": comment.id if comment else None,
            "retry_at": pending.ready_at if op == "retry" else None}
