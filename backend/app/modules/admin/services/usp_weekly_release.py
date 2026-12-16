from datetime import timedelta, timezone
import logging
from uuid import uuid4

from sqlalchemy import select

from app.models.identity import UserDB
from app.models.notification import NotificationOutbox
from app.models.task import OperationType, Task, TaskOperationLog, TaskStatus, TaskStep, TaskType
from app.models.usp_version import UspVersion
from app.modules.admin.api.kb_scope import KB_DEPT_ID
from app.modules.admin.services.usp_version_schedule import SYSTEM_EDITOR, canonical_id, canonical_rows, current_slot, local_time, slot_for_row, version_listing


logger = logging.getLogger(__name__)


def release_key(start):
    return f"usp-weekly:{start.date().isoformat()}"


def is_current_week(db, row, now):
    local = local_time(now)
    start = current_slot(now)
    monday = local.date() - timedelta(days=local.weekday())
    return start.date() == monday and slot_for_row(row) == start and version_listing(db, now)["current_version_id"] == canonical_id(row.version_id)


def can_schedule(db, row, now):
    start = slot_for_row(row)
    return start is not None and (start > current_slot(now) or is_current_week(db, row, now))


def release_task(db, row, *, lock=False):
    start = slot_for_row(row)
    key = (row.version_meta or {}).get("release_task_key")
    if start is None and not key:
        return None
    query = select(Task).where(Task.source == "manual", Task.external_id == (key or release_key(start)))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    ticket = db.scalar(query)
    if ticket is not None and (ticket.task_type != TaskType.RELEASE or (ticket.metadata_info or {}).get("trigger") != "usp_weekly"):
        if key:
            raise ValueError("版本单的唯一标识已被其他任务占用，请管理员核对")
        return None
    if ticket is not None:
        binding = (ticket.metadata_info or {}).get("usp_version") or {}
        bound_id = canonical_id(str(binding.get("id") or "")) if isinstance(binding, dict) else canonical_id(str(binding))
        aliases = {canonical_id(row.version_id)} | {canonical_id(previous_id) for previous_id in (row.version_meta or {}).get("previous_ids", [])}
        if bound_id not in aliases:
            if key:
                raise ValueError(f"版本单 #{ticket.id} 已绑定其他版本 {bound_id}，请核对归属")
            return None
    return ticket


def configuration(db, row, *, lock=False):
    from app.modules.admin.api.usp import member_settings

    settings = member_settings(db, row.version_id, lock=lock)
    managers = {member["user_id"] for member in (settings.members if settings else []) if member.get("role") == "产品经理"}
    if len(managers) != 1:
        return None, None, "请在该版本参与人员中配置且仅配置一位产品经理，系统会自动重试生成版本单"
    query = select(UserDB.id, UserDB.name, UserDB.username).where(
        UserDB.id.in_(managers), UserDB.department_id == KB_DEPT_ID, UserDB.status == "active",
    )
    manager = db.execute(query.with_for_update() if lock else query).first()
    if manager is None:
        return None, None, "该版本产品经理须为智能规划研究院在职人员，请重新配置"
    step = db.scalar(select(TaskStep).where(TaskStep.task_type == TaskType.RELEASE, TaskStep.sequence >= 0)
                     .order_by(TaskStep.sequence, TaskStep.id).limit(1))
    if step is None:
        return None, None, "缺少版本单的正常阶段模板，请管理员配置后重试"
    return manager, step, ""


def release_task_state(db, row, now, *, can_edit=False):
    ticket = release_task(db, row)
    task = None
    if ticket is not None:
        assignee = db.execute(select(UserDB.name, UserDB.username).where(UserDB.id == ticket.assigned_to)).first()
        task = {"id": str(ticket.id), "title": ticket.title, "status": ticket.status.value,
                "step_name": ticket.curr_step_name, "assignee_id": ticket.assigned_to,
                "assignee_name": (assignee.name or assignee.username) if assignee else ticket.assigned_to}
        message = "已关联系统任务中的版本单"
        eligible = False
    elif not can_schedule(db, row, now):
        message = "自动生成当前及计划中版本的版本单；历史版本不补建，当前版本仍按周一 09:00（北京时间）切换"
        eligible = False
    else:
        _, _, message = configuration(db, row)
        eligible = not message
        message = message or "系统会自动生成该版本的版本单并通知产品经理，也可立即触发"
    return {"version_id": canonical_id(row.version_id), "task": task, "can_generate": can_edit and eligible, "message": message}


def ensure_weekly_release(db, now):
    rows = canonical_rows(list(db.scalars(select(UspVersion)))).values()
    candidates = sorted((row for row in rows if can_schedule(db, row, now)), key=lambda row: row.version_id)
    for candidate in candidates:
        version_id = candidate.version_id
        try:
            with db.begin_nested():
                ensure_release(db, version_id, now)
        except Exception:
            logger.exception("USP 版本单生成失败 version=%s，将重试；该版本建单及通知已回滚", version_id)


def ensure_release(db, version_id, now):
    row = db.scalar(select(UspVersion).where(UspVersion.version_id == version_id).with_for_update().execution_options(populate_existing=True))
    if row is None or not can_schedule(db, row, now):
        return None
    ticket = release_task(db, row, lock=True)
    version = {"id": canonical_id(row.version_id), "semver": canonical_id(row.version_id)}
    if ticket is not None:
        meta = dict(ticket.metadata_info or {})
        if meta.get("usp_version") != version:
            meta.update(usp_version=version, release_version=version["semver"])
            ticket.metadata_info = meta
        row.version_meta = {**(row.version_meta or {}), "release_task_key": ticket.external_id, "configuration_locked": True}
        return ticket
    manager, step, message = configuration(db, row, lock=True)
    if message:
        logger.info("USP 版本单等待配置 version=%s: %s", row.version_id, message)
        return None
    from app.utils.notification_utils import NotificationUtils

    start = slot_for_row(row)
    instant = local_time(now).astimezone(timezone.utc).replace(tzinfo=None)
    deadline = (start + timedelta(days=7)).astimezone(timezone.utc).replace(tzinfo=None)
    key = (row.version_meta or {}).get("release_task_key") or f"usp-version:{uuid4().hex}"
    row.version_meta = {**(row.version_meta or {}), "release_task_key": key, "configuration_locked": True}
    ticket = Task(title=f"USP 版本单 · {version['semver']}",
                  description=f"USP {version['semver']} 版本单（计划开发周：{start.date().isoformat()}）。请产品经理从首个阶段开始维护版本范围、需求与发布安排，并按既有版本单流程推进。",
                  task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, created_by=SYSTEM_EDITOR,
                  assigned_to=manager.id, project_name="USP产品", source="manual", external_id=key,
                  metadata_info={"trigger": "usp_weekly", "week_start": start.isoformat(), "usp_version": version,
                                 "release_version": version["semver"]}, created_at=instant, updated_at=instant,
                  curr_step_id=step.id, curr_step_name=step.step_name, curr_step_endtime=deadline, deadline_at=deadline)
    db.add(ticket)
    db.flush()
    db.add(TaskOperationLog(task_id=ticket.id, operation_type=OperationType.CREATE, operator=SYSTEM_EDITOR,
                            operator_name="USP 版本任务", description=f"自动生成版本单，首阶段指派给{manager.name or manager.username}",
                            detail={"version_id": row.version_id, "assigned_to": manager.id, "step_id": step.id}))
    db.add(NotificationOutbox(id=uuid4().hex, notify_type=NotificationUtils.NEW_TICKET, task_id=ticket.id,
                              recipient_id=manager.id, scheduled_at=instant, status="pending",
                              idempotency_key=f"{key}:{manager.id}",
                              payload={"operator_name": "USP 版本任务"}))
    db.flush()
    return ticket
