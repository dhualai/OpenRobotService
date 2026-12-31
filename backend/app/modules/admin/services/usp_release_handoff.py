"""USP 发布交接。独立状态只由本模块领取，不参与普通提醒的工作时间排程。"""
import asyncio
from datetime import datetime, timedelta
import logging
from uuid import uuid4

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models.notification import NotificationOutbox
from app.models.task import Task, TaskComment, TaskStatus, TaskType
from app.models.usp_version import UspVersion
from app.modules.admin.services.usp_version_schedule import canonical_id
from app.modules.admin.services.usp_release_binding import drafts_ready, matches_owner, ticket_version, version_for
from app.services.notification_outbox_service import NotificationOutboxService
from app.utils.notification_utils import NotificationUtils

logger = logging.getLogger(__name__)
WAIT, SENDING, CARD_ONLY = "release_wait", "release_send", "release_card"
POLL = timedelta(seconds=10)
MAX_WAIT = timedelta(minutes=10)
LEASE = timedelta(minutes=2)
MAX_SENDS = 3


async def ws_broadcast_comment(*args):
    from app.modules.tasks.api.ws import ws_broadcast_comment as broadcast
    await broadcast(*args)


def register(db, ticket, version_id, previous, old_owner, new_owner, operator, *, now=None):
    """与推进、生成任务一起提交。返回应从即时通知中剔除的同一用户的所有标识。"""
    if not version_id or ticket.task_type != TaskType.RELEASE or ticket.curr_step_name != "发布":
        return set()
    db.flush()
    row = db.get(UspVersion, version_id, with_for_update=True, populate_existing=True)
    if not row or not ticket_version(ticket) or not matches_owner(row, ticket):
        return set()
    now = now or datetime.utcnow()
    keys = set()
    if previous == "测试" and new_owner:
        keys = {str(key) for key in (new_owner.id, new_owner.username, getattr(new_owner, "wechat_openid", None)) if key}
        if old_owner in keys or operator in keys:
            keys.clear()
    # 打回重开会重置阶段回合。按工单撤销前次仍未完成的交接，避免相同回合再次投递。
    event_id = (row.version_meta or {}).get("release_entry_id") or uuid4().hex
    if ((row.version_meta or {}).get("release_handoff") or {}).get("id") == event_id:
        return keys
    db.execute(update(NotificationOutbox).where(
        NotificationOutbox.task_id == ticket.id,
        NotificationOutbox.notify_type == NotificationUtils.STEP_NOTIFICATION,
        NotificationOutbox.status.in_((WAIT, SENDING, CARD_ONLY)),
    ).values(status="cancelled"))
    # 无交接的进入发布仍保留草稿卡片，绝不新增通知。
    # enqueue 已锁定版本。仅信任服务器登记的交接，不能用草稿引用的来源工单来决定完成谁。
    row.version_meta = {**(row.version_meta or {}), "release_handoff": {
        "id": event_id, "task_id": ticket.id, "round": ticket.step_phase_round,
    }}
    db.add(NotificationOutbox(
        id=event_id, notify_type=NotificationUtils.STEP_NOTIFICATION, task_id=ticket.id,
        recipient_id=str(new_owner.id) if keys else "", scheduled_at=now,
        status=WAIT if keys else CARD_ONLY, idempotency_key=f"usp-release:{ticket.id}:{event_id}",
        payload={"version": version_id, "round": ticket.step_phase_round, "username": ticket.assigned_to,
                 "deadline": (now + MAX_WAIT).isoformat()},
    ))
    return keys


def _version(db, ticket, expected):
    row = version_for(db, ticket)
    if not row:
        return None
    previous = (row.version_meta or {}).get("previous_ids", [])
    return row if canonical_id(expected) in {canonical_id(v) for v in [row.version_id, *previous] if v} else None


def _due(now):
    return (NotificationOutbox.notify_type == NotificationUtils.STEP_NOTIFICATION,
            NotificationOutbox.status.in_((WAIT, SENDING, CARD_ONLY)),
            NotificationOutbox.scheduled_at <= now)


def _list_due(sessions, now):
    with sessions() as db:
        return db.execute(select(NotificationOutbox.id, NotificationOutbox.task_id)
                          .where(*_due(now)).order_by(NotificationOutbox.scheduled_at).limit(50)).all()


def _current_phase(ticket, data):
    return (ticket is not None and ticket.task_type == TaskType.RELEASE and ticket.status == TaskStatus.IN_PROGRESS
            and ticket.curr_step_name == "发布" and ticket.step_phase_round == data["round"])


def _prepare(sessions, event_id, task_id, now):
    """在短事务里锁定本轮、写入卡片并领取投递权，网络调用一律在提交后执行。"""
    with sessions.begin() as db:
        ticket = db.get(Task, task_id, with_for_update=True)
        event = db.scalar(select(NotificationOutbox).where(
            NotificationOutbox.id == event_id, *_due(now)).with_for_update())
        if not event:
            return None, None
        data = dict(event.payload)
        if not _current_phase(ticket, data):
            event.status = "cancelled"
            return None, None
        version = _version(db, ticket, data["version"])
        if not version:
            event.status = "cancelled"
            return None, None
        meta = version.version_meta or {}
        job = meta.get("release_generation") or {}
        binding = meta.get("release_handoff") or {}
        if binding and binding.get("id") != event.id:
            event.status = "cancelled"
            return None, None
        ready = drafts_ready(meta)
        if (ready and binding and not meta.get("delivery_scope_id")
                and meta.get("release_snapshot") and not data.get("comment_id")):
            # 生成提交后到发卡前也可能补进新的交付。旧稿只供对照，不通知就绪。
            from app.modules.admin.services.usp_release_generation import delivery_snapshot, enqueue
            if delivery_snapshot(db, version, task_id) != meta["release_snapshot"]:
                enqueue(db, ticket, legacy_refresh=True)
                event.scheduled_at = now + POLL
                return None, None
        generating = job.get("status") in ("pending", "running")
        if not ready and generating and (event.status == CARD_ONLY or now < datetime.fromisoformat(data["deadline"])):
            event.scheduled_at = now + POLL
            return None, None

        card = None
        if ready and not data.get("comment_id"):
            editions = "研发版、客户版"
            card = TaskComment(task_id=task_id, created_by="system", is_public=True,
                               content=f"USP v{canonical_id(version.version_id)} Release 草稿已就绪（{editions}）")
            db.add(card)
            ticket.reply_count = Task.reply_count + 1
            db.flush()
            db.refresh(card)
            db.expunge(card)
            data["comment_id"] = card.id
        if event.status == CARD_ONLY or ticket.assigned_to not in (event.recipient_id, data["username"]):
            # 普通转派有自己的即时提醒，旧交接不得重复通知。
            event.status = data.get("delivery_status", "cancelled")
            event.payload = data
            return card, None
        if event.attempt_count >= MAX_SENDS:
            event.status = "failed"
            return card, None
        if ready:
            action = "Release 已生成，请审核"
        elif generating:
            action = "Release 仍在生成，请跟进"
        elif job.get("status") == "failed":
            action = "Release 生成失败，请手动处理"
        else:
            action = "请核对 Release 发布状态"
        token = uuid4().hex
        event.payload = {**data, "lease": token, "watch": generating and not ready}
        event.status = SENDING
        event.scheduled_at = now + LEASE
        event.attempt_count += 1
        return card, (token, action)


def _delivery_payload(sessions, event_id, task_id, token, action):
    # 卡片广播与微信发送之间也可能发生转派。复查当前负责人和领取令牌，释放锁后再联网。
    with sessions.begin() as db:
        ticket = db.get(Task, task_id, with_for_update=True)
        event = db.get(NotificationOutbox, event_id, with_for_update=True)
        if not event or event.status != SENDING or event.payload.get("lease") != token:
            return None
        data = event.payload
        if (not _current_phase(ticket, data)
                or ticket.assigned_to not in (event.recipient_id, data["username"])
                or not _version(db, ticket, data["version"])):
            event.status = "cancelled"
            return None
        title, recipient = ticket.title, data["username"]
    payload = NotificationUtils.instantiate_template(
        NotificationUtils.STEP_NOTIFICATION, title[:20], "待发布", action,
        user_names=[recipient], url=f"{NotificationUtils.TICKET_HOST}/{task_id}",
    )
    return payload, recipient


def _send(payload):
    # 微信客户端内部使用同步 I/O，沿用通知线程中的独立事件循环，避免阻塞请求。
    return asyncio.run(asyncio.wait_for(NotificationUtils.send_notification(payload, None), timeout=30))


def resume_card(db, binding):
    """人工补齐时只唤醒原交接的卡片，绝不重新发送已结束的通知。"""
    event = db.get(NotificationOutbox, binding["id"], with_for_update=True, populate_existing=True)
    if not event or event.task_id != binding["task_id"] or event.payload.get("comment_id"):
        return
    if event.status == SENDING:
        event.payload = {**event.payload, "watch": True}
    elif event.status in {"sent", "failed", "cancelled"}:
        event.payload = {**event.payload, "delivery_status": event.status}
        event.status = CARD_ONLY
        event.scheduled_at = min(event.scheduled_at, datetime.utcnow())


def _finish(sessions, event_id, token, result, now):
    with sessions.begin() as db:
        event = db.get(NotificationOutbox, event_id, with_for_update=True)
        if not event or event.status != SENDING or event.payload.get("lease") != token:
            return
        ok, retryable, error = result
        if ok:
            event.sent_at = now
        elif retryable and event.attempt_count < MAX_SENDS:
            event.status = WAIT
            event.scheduled_at = now + timedelta(minutes=event.attempt_count)
            return
        final = "sent" if ok else "failed"
        event.last_error = None if ok else str(error)[:500]
        if event.payload["watch"]:
            # 超时提醒已经投递，后续仅补卡片。
            event.status = CARD_ONLY
            event.payload = {**event.payload, "delivery_status": final}
            event.scheduled_at = now + POLL
        else:
            event.status = final


async def process_due(sessions=SessionLocal, now=None):
    for event_id, task_id in await asyncio.to_thread(_list_due, sessions, now or datetime.utcnow()):
        try:
            card, delivery = await asyncio.to_thread(_prepare, sessions, event_id, task_id, now or datetime.utcnow())
            if card:
                try:
                    await ws_broadcast_comment("comment.created", task_id, card)
                except Exception:
                    logger.exception("Release 卡片已保存，实时刷新失败 task=%s", task_id)
            if not delivery:
                continue
            token, action = delivery
            try:
                target = await asyncio.to_thread(_delivery_payload, sessions, event_id, task_id, token, action)
                if not target:
                    continue
                payload, recipient = target
                sent = await asyncio.to_thread(_send, payload)
                result = NotificationOutboxService._interpret_send_result(sent, recipient)
            except Exception as exc:
                result = (False, True, type(exc).__name__)
            await asyncio.to_thread(_finish, sessions, event_id, token, result, now or datetime.utcnow())
        except Exception:
            logger.exception("处理 USP 发布交接失败 task=%s", task_id)


async def handoff_loop():
    while True:
        try:
            await process_due()
        except Exception:
            logger.exception("扫描 USP 发布交接失败")
        await asyncio.sleep(POLL.total_seconds())
