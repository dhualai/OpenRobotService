"""USP 发布交接。独立状态只由本模块领取，不参与普通提醒的工作时间排程。"""
import asyncio
from datetime import datetime, timedelta
import logging
from uuid import uuid4

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models.notification import NotificationOutbox
from app.models.task import Task, TaskStatus, TaskType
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
    # enqueue 已锁定版本。仅信任服务器登记的交接，不能用草稿引用的来源工单来决定完成谁。
    row.version_meta = {**(row.version_meta or {}), "release_handoff": {
        "id": event_id, "task_id": ticket.id, "round": ticket.step_phase_round,
    }}
    if not keys:
        return keys
    db.add(NotificationOutbox(
        id=event_id, notify_type=NotificationUtils.STEP_NOTIFICATION, task_id=ticket.id,
        recipient_id=str(new_owner.id), scheduled_at=now,
        status=WAIT, idempotency_key=f"usp-release:{ticket.id}:{event_id}",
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
    """在短事务里锁定本轮并领取新处理人通知，网络调用一律在提交后执行。"""
    with sessions.begin() as db:
        ticket = db.get(Task, task_id, with_for_update=True)
        event = db.scalar(select(NotificationOutbox).where(
            NotificationOutbox.id == event_id, *_due(now)).with_for_update())
        if not event:
            return None
        data = dict(event.payload)
        if event.status == CARD_ONLY:
            # 兼容升级前仅等待补发卡片的记录，保留已有通知结果。
            event.status = data.get("delivery_status", "cancelled")
            return None
        if not _current_phase(ticket, data):
            event.status = "cancelled"
            return None
        version = _version(db, ticket, data["version"])
        if not version:
            event.status = "cancelled"
            return None
        meta = version.version_meta or {}
        job = meta.get("release_generation") or {}
        binding = meta.get("release_handoff") or {}
        if binding and binding.get("id") != event.id:
            event.status = "cancelled"
            return None
        ready = job.get("status") == "completed" and job.get("generated_pair", drafts_ready(meta))
        if (ready and binding and not meta.get("delivery_scope_id")
                and meta.get("release_snapshot") and not data.get("comment_id")):
            # 生成提交后到通知前也可能补进新的交付。旧稿只供对照，不通知就绪。
            from app.modules.admin.services.usp_release_generation import delivery_snapshot, enqueue
            if delivery_snapshot(db, version, task_id) != meta["release_snapshot"]:
                enqueue(db, ticket, legacy_refresh=True)
                event.scheduled_at = now + POLL
                return None
        generating = job.get("status") in ("pending", "running")
        if not ready and generating and now < datetime.fromisoformat(data["deadline"]):
            event.scheduled_at = now + POLL
            return None

        if ticket.assigned_to not in (event.recipient_id, data["username"]):
            # 普通转派有自己的即时提醒，旧交接不得重复通知。
            event.status = data.get("delivery_status", "cancelled")
            event.payload = data
            return None
        if event.attempt_count >= MAX_SENDS:
            event.status = "failed"
            return None
        if ready:
            action = "Release 已生成，请审核"
        elif generating:
            action = "Release 仍在生成，请跟进"
        elif job.get("status") == "failed":
            action = "Release 生成失败，请手动处理"
        else:
            action = "请核对 Release 发布状态"
        token = uuid4().hex
        event.payload = {**data, "lease": token}
        event.status = SENDING
        event.scheduled_at = now + LEASE
        event.attempt_count += 1
        return token, action


def _delivery_payload(sessions, event_id, task_id, token, action):
    # 领取通知与实际发送之间也可能发生转派。复查当前负责人和领取令牌，释放锁后再联网。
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
        event.status = final


async def process_due(sessions=SessionLocal, now=None):
    for event_id, task_id in await asyncio.to_thread(_list_due, sessions, now or datetime.utcnow()):
        try:
            delivery = await asyncio.to_thread(_prepare, sessions, event_id, task_id, now or datetime.utcnow())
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
