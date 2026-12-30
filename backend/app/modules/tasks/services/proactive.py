"""主动讨论的存储边界。业务判断由 AI 执行，发布和水位线在同一事务内提交。"""
import logging
import time
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field

from app.core.config import settings
from app.models.task import Task, TaskComment
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin

logger = logging.getLogger(__name__)
CLAIM_TTL = 300


async def enqueue_comment(comment):
    """只传公开评论的标识。Redis 短暂不可用时不回滚已提交的评论。"""
    if not comment.is_public or comment.created_by in ("U老师", "system"):
        return
    try:
        from redis.asyncio import Redis
        async with Redis(host=settings.REDIS_HOST, port=settings.REDIS_PORT, db=settings.REDIS_DB,
                         socket_connect_timeout=1, socket_timeout=1) as redis:
            await redis.lpush(settings.PROACTIVE_WORKER_QUEUE, f"{comment.task_id}:{comment.id}")
    except Exception:
        logger.warning("主动讨论入队失败 comment=%s", comment.id, exc_info=True)


class Change(BaseModel):
    operation: Literal["claim", "checkpoint", "release", "finish", "publish"]
    token: str = Field(default="", max_length=64)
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
    authors = {}
    comments = []
    for row in rows:
        author = row.created_by
        if author not in ("system", "U老师"):
            author = authors.setdefault(author, f"用户{len(authors) + 1}")
        comments.append(dict(id=row.id, author=author, created_by=author, content=row.content,
                             is_human=author not in ("system", "U老师"), attachments=row.attachments or []))
    return {
        "task": dict(id=task.id, title=task.title or "", description=task.description or "",
                     status=task.status.value, task_type=task.task_type.value, priority=task.priority.value,
                     project_id=str(task.project_id or ""), project_name=task.project_name,
                     assigned_to=task.assigned_to, created_at=str(task.created_at), attachments=task.attachments or []),
        "metadata": public, "comments": comments,
    }


def change(db, task_id, cmd):
    task = db.query(Task).filter_by(id=task_id).with_for_update().first()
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
    if op == "claim":
        if not active or not cmd.token or live or checked != cmd.expected_checked:
            return {"ok": False}
        meta.update(ai_proactive_claim_token=cmd.token, ai_proactive_claim_epoch=now)
    else:
        if op == "checkpoint":
            if checked != cmd.expected_checked or cmd.anchor <= checked:
                return {"ok": False}
        elif not cmd.token or owner != cmd.token:
            return {"ok": False}
        if op == "publish":
            if not active or not live or not cmd.content.strip() or cmd.anchor <= checked:
                return {"ok": False}
            latest = db.query(TaskComment.id).filter_by(task_id=task_id, is_public=True).order_by(
                TaskComment.id.desc()).with_for_update().first()
            if not latest or latest.id != cmd.anchor:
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
        if op != "release":
            meta["ai_proactive_checked_comment_id"] = max(checked, comment.id if comment else cmd.anchor)
            meta["ai_proactive_last_decision"] = dict(action=cmd.action if comment else "skip",
                                                      reason=cmd.reason[:200], at=now)
        if op != "checkpoint":
            meta.pop("ai_proactive_claim_token", None)
            meta.pop("ai_proactive_claim_epoch", None)
    task.metadata_info = meta
    db.flush()
    return {"ok": True, "comment_id": comment.id if comment else None}
