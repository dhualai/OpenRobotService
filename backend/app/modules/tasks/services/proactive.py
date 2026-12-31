"""主动讨论的存储边界。业务判断由 AI 执行，发布和水位线在同一事务内提交。"""
import hashlib
import json
import logging
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import func, inspect
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.models.task import Task, TaskComment, TaskAgentState
from app.models.task_metadata import invalidate_resolution
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_proactive_pending import TaskProactivePending

logger = logging.getLogger(__name__)
CLAIM_TTL = 300
QUIET_SECONDS = 10
RETRY_DELAYS = (5, 20)
_DEFERRED = "ai_proactive_deferred"


def prepare_comment_change(db, task, comment, visibility):
    """编辑和删除与摘要发布使用相同锁顺序，首次摘要尚无游标也需要版本保护。"""
    from uuid import uuid4
    # _commit_comment 已按工单、评论顺序加锁并刷新。
    if not comment.is_public and not visibility:
        return
    meta = dict(task.metadata_info or {})
    cursor = meta.get("ai_summary_last_comment_id")
    if not isinstance(cursor, int) or comment.id <= cursor:
        for key in ("ai_summary", "ai_summary_last_comment_id", "ai_summary_at", "ai_summary_public_only"):
            meta.pop(key, None)
    invalidate_resolution(meta)
    # 结构化记忆有独立游标。只重置受影响的折叠内容，保留人工纠正及更早的排查记录。
    row = db.query(TaskAgentState).filter_by(task_id=comment.task_id).with_for_update().first()
    if row:
        state = dict(row.state or {})
        if comment.id <= (row.covered_comment_id or 0):
            state = {k: v for k, v in state.items() if k.startswith("_") and k != "_public_only"}
            row.covered_comment_id = row.rounds = 0
        turns = state.get("_investigation_v1")
        if isinstance(turns, list):
            state["_investigation_v1"] = [
                t for t in turns if isinstance(t, dict) and type(t.get("comment")) is int
                and t["comment"] < comment.id
            ]
        row.state = state
    # 游标之后的评论也可能已进入正在生成的下一批摘要。
    meta["ai_summary_revision"] = uuid4().hex
    task.metadata_info = meta
    db.flush()  # 后续待办降级须基于已失效的摘要和最新版本写入。


def _events(pending, meta):
    """兼容旧的 ID 数组。保留变更顺序，最后一次编辑覆盖同评论之前的事件。"""
    events = {}
    for item in (pending.comment_ids if pending else []) + (meta.get(_DEFERRED) or []):
        event = item if isinstance(item, dict) else {"id": item, "at": 0}
        events.pop(event["id"], None)
        if not event.get("deleted"):
            events[event["id"]] = event
    return list(events.values())


def _save_pending(db, task_id, pending, events, ready_at):
    if not events:
        if pending is not None:
            db.delete(pending)
        return None
    if pending is None:
        pending = TaskProactivePending(task_id=task_id)
        db.add(pending)
    pending.comment_ids = events
    pending.failures = 0
    pending.ready_at = ready_at
    return pending


def transaction_rolled_back(exc):
    """InnoDB 死锁会回滚整个事务，驱动有时只向上报告保存点已丢失。"""
    args = getattr(getattr(exc, "orig", None), "args", ())
    return bool(args and (args[0] == 1213 or (
        args[0] == 1305 and "SAVEPOINT" in str(exc.orig).upper()
    )))


@contextmanager
def _bounded_pending_wait(db):
    """只限制待办的行锁和元数据锁等待，归还连接前还原会话设置。"""
    conn = db.connection()
    if conn.dialect.name != "mysql":
        yield
        return
    row_wait, ddl_wait = conn.exec_driver_sql(
        "SELECT @@SESSION.innodb_lock_wait_timeout, @@SESSION.lock_wait_timeout"
    ).one()
    try:
        conn.exec_driver_sql("SET SESSION innodb_lock_wait_timeout=1, SESSION lock_wait_timeout=1")
        yield
    finally:
        if not conn.invalidated:
            try:
                conn.exec_driver_sql(
                    f"SET SESSION innodb_lock_wait_timeout={int(row_wait)}, SESSION lock_wait_timeout={int(ddl_wait)}"
                )
            except BaseException:
                # 连接池不能复用未还原的会话。
                conn.invalidate()
                raise


def _lock_pending_for_write(db, tid):
    if db.get_bind().dialect.name == "mysql":
        # 对不存在的主键先 FOR UPDATE 会锁住整个空区间，两个不同工单插入时互相等待。
        # 先原子地取得或创建该行，保留已有的事件、重试次数和时间。
        insert = mysql_insert(TaskProactivePending).values(task_id=tid, comment_ids=[], ready_at=0, failures=0)
        db.execute(insert.on_duplicate_key_update(task_id=tid))
    return db.get(TaskProactivePending, tid, with_for_update=True, populate_existing=True)


def record_change(db, comment, deleting=False, defer=False):
    """评论先写入主事务，只有可选待办操作放进保存点。"""
    was_hidden = deleting and getattr(comment, "_was_public", False)
    if not (comment.is_public or was_hidden) or comment.created_by in ("U老师", "system"):
        return
    edited = inspect(comment).persistent and db.is_modified(comment, include_collections=False)
    tid = comment.task_id
    with db.no_autoflush:
        # 同步 ORM 的变更基线，避免合并钩子保留其他会话刚写入的草稿领取令牌。
        task = db.get(Task, tid)
        db.refresh(task, attribute_names=["metadata_info"], with_for_update=True)
    meta = dict(task.metadata_info or {})
    if comment in db.new:
        invalidate_resolution(meta)
        if meta != (task.metadata_info or {}):
            task.metadata_info = meta
    db.flush()  # 评论约束或主库异常必须原样抛出，不能被待办降级吞掉。
    event = {"id": comment.id, "edited": edited, "at": time.time(), "deleted": deleting}
    deferred = [e for e in meta.get(_DEFERRED, []) if e["id"] != comment.id] + [event]
    if defer:
        task.metadata_info = {**meta, _DEFERRED: deferred}
        return
    with _bounded_pending_wait(db):
        try:
            with db.begin_nested():
                pending = _lock_pending_for_write(db, tid)
                events = _events(pending, {_DEFERRED: deferred})
                _save_pending(db, tid, pending, events, int(event["at"]) + QUIET_SECONDS)
                db.flush()
        except SQLAlchemyError as exc:
            if transaction_rolled_back(exc) or not db.is_active or getattr(exc, "connection_invalidated", False):
                raise
            # 保存点回滚后只保留编号和事件时间，表恢复后由同一补偿扫描接管。
            logger.error("主动待办降级 task=%s error=%s", tid, type(exc).__name__)
            task.metadata_info = {**meta, _DEFERRED: deferred}
        else:
            if _DEFERRED in meta:
                meta.pop(_DEFERRED)
                task.metadata_info = meta


def due_tasks(db, after=0):
    """分页恢复待办。缺表期间的事件即使 Redis 同时不可用也可以重新发现。"""
    now = int(time.time())
    claimed = Task.metadata_info["ai_proactive_claim_epoch"].as_integer()
    available = (Task.id > after, func.coalesce(claimed, 0) <= now - CLAIM_TTL)
    due = db.query(Task.id).join(TaskProactivePending, Task.id == TaskProactivePending.task_id).filter(
        *available, TaskProactivePending.ready_at <= now)
    deferred = db.query(Task.id).filter(*available, Task.metadata_info[_DEFERRED].as_string().isnot(None))
    return [row[0] for row in due.union(deferred).order_by(Task.id).limit(100)]


def _revision(task, rows, events):
    # 不依赖秒级 updated_at。旧入口直接写评论或修改工单也会使先前判断失效。
    data = [task.title, task.description, task.attachments, task.task_type.value,
            events,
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
    operation: Literal["claim", "renew", "checkpoint", "release", "finish", "publish", "retry"]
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
    events = _events(pending, meta)
    ready_at = pending.ready_at if pending else 0
    if meta.get(_DEFERRED):
        ready_at = int(meta[_DEFERRED][-1]["at"]) + QUIET_SECONDS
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
        "metadata": public, "comments": comments, "revision": _revision(task, rows, events),
        "pending_ids": [e["id"] for e in events if e["id"] in public_ids],
        "edited_ids": [e["id"] for e in events if e.get("edited") and e["id"] in public_ids],
        "event_times": {str(e["id"]): e["at"] for e in events if e["id"] in public_ids},
        "ready_at": ready_at, "has_deferred": bool(meta.get(_DEFERRED)),
    }


def change(db, task_id, cmd):
    # Worker 持有工单锁期间，等候其他表也会阻塞人工评论。整个写入阶段使用短等待。
    with _bounded_pending_wait(db):
        return _change_locked(db, task_id, cmd)


def _change_locked(db, task_id, cmd):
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
    if op not in ("claim", "checkpoint") and (not cmd.token or owner != cmd.token):
        return {"ok": False}
    if op == "renew":
        if not active or not live:
            return {"ok": False}
        task.metadata_info = {**meta, "ai_proactive_claim_epoch": now}
        db.flush()
        return {"ok": True}
    # 缺表恢复和旧任务重试同样可能是首次写入，避免在空区间上加锁后再插入。
    may_create = op == "retry" or (op == "claim" and meta.get(_DEFERRED))
    pending = (_lock_pending_for_write(db, task_id) if may_create
               else db.get(TaskProactivePending, task_id, with_for_update=True))

    def reject(**details):
        if may_create and pending is not None and not pending.comment_ids:
            db.delete(pending)  # 认领被拒时清除本事务创建的占位行
        return {"ok": False, **details}

    events = _events(pending, meta)
    if op != "release":
        rows = db.query(TaskComment).filter_by(task_id=task_id, is_public=True).order_by(
            TaskComment.id).populate_existing().with_for_update().all()
        revision = _revision(task, rows, events)
        expected = cmd.revision if op in ("claim", "checkpoint") else meta.get("ai_proactive_claim_revision")
        if expected and expected != revision:
            # 原有旧版 finish 只消费过期快照里的旧评论，不确认新事务中的待办。
            if op != "finish" or pending or meta.get(_DEFERRED) or not rows or rows[-1].id <= cmd.anchor:
                return reject(reason="discussion_changed")
    if op == "claim":
        if not active or not cmd.token or live or checked != cmd.expected_checked:
            return reject()
        ready_at = pending.ready_at if pending else 0
        if meta.get(_DEFERRED):
            ready_at = int(meta[_DEFERRED][-1]["at"]) + QUIET_SECONDS
        if ready_at > now:
            return reject()
        if meta.pop(_DEFERRED, None):
            pending = _save_pending(db, task_id, pending, events, ready_at)
        meta.update(ai_proactive_claim_token=cmd.token, ai_proactive_claim_epoch=now,
                    ai_proactive_claim_revision=revision)
    else:
        if op == "checkpoint":
            if live or checked != cmd.expected_checked:
                return {"ok": False}
            if cmd.anchor <= checked and not pending and not meta.get(_DEFERRED):
                return {"ok": False}
        if op == "retry":
            if pending is None:
                pending = TaskProactivePending(task_id=task_id, failures=0)
                db.add(pending)
            if not pending.comment_ids:
                pending.comment_ids = [cmd.anchor]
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
            invalidate_resolution(meta)
            task.reply_count = Task.reply_count + 1
            stamp = datetime.fromtimestamp(now, timezone.utc)
            day = stamp.strftime("%Y-%m-%d")
            count = meta.get("ai_proactive_reply_day_count", 0) if meta.get("ai_proactive_reply_day") == day else 0
            meta.update(ai_proactive_reply_day=day, ai_proactive_reply_day_count=int(count or 0) + 1,
                        ai_proactive_last_reply_epoch=now, ai_proactive_last_reply_comment_id=comment.id,
                        ai_proactive_last_reply_at=stamp.strftime("%Y-%m-%d %H:%M:%S UTC"),
                        ai_proactive_last_query=cmd.query[:200])
        if op not in ("release", "retry"):
            meta.pop(_DEFERRED, None)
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
