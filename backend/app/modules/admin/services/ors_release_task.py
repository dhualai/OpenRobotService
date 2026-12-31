from datetime import timezone
from uuid import uuid4

from sqlalchemy import select

from app.models.notification import NotificationOutbox
from app.models.identity import UserDB
from app.models.task import OperationType, Task, TaskOperationLog, TaskStatus, TaskType
from app.modules.admin.services.product_versions import display_version_id
from app.modules.admin.services.usp_version_schedule import local_time, utcnow
from app.modules.admin.services.usp_weekly_release import (
    initial_release_step, manager_configuration, normal_release_steps, release_subtasks,
)


def _version_ids(row):
    previous_ids = (row.version_meta or {}).get("previous_ids", [])
    return {display_version_id(row.version_id)} | {display_version_id(previous_id) for previous_id in previous_ids if previous_id}


def release_task(db, row, *, lock=False):
    key = (row.version_meta or {}).get("release_task_key")
    if not key:
        return None
    query = select(Task).where(Task.source == "manual", Task.external_id == key)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    ticket = db.scalar(query)
    if ticket is not None and (ticket.task_type != TaskType.RELEASE or (ticket.metadata_info or {}).get("trigger") != "ors_manual"):
        raise ValueError("版本单的唯一标识已被其他任务占用，请管理员核对")
    if ticket is not None:
        binding = (ticket.metadata_info or {}).get("ors_version") or {}
        bound_id = display_version_id(str(binding.get("id") or binding)) if isinstance(binding, dict) else display_version_id(str(binding))
        if bound_id not in _version_ids(row):
            raise ValueError(f"版本单 #{ticket.id} 已绑定其他版本 {bound_id}，请核对归属")
    return ticket


def _task_response(db, row, ticket, actor):
    assignee = db.execute(select(UserDB.name, UserDB.username).where(UserDB.id == ticket.assigned_to)).first()
    return {
        "id": str(ticket.id),
        "title": ticket.title,
        "status": ticket.status.value,
        "step_name": ticket.curr_step_name,
        "assignee_id": ticket.assigned_to,
        "assignee_name": (assignee.name or assignee.username) if assignee else ticket.assigned_to,
        "subtasks": release_subtasks(db, row, ticket.id, actor=actor, product="ors"),
    }


def release_task_state(db, row, *, can_edit=False, actor=None):
    ticket = release_task(db, row)
    steps = normal_release_steps(db)
    manager, manager_message = manager_configuration(db, row) if ticket is None else (None, "")
    if ticket is not None:
        message = "已关联系统任务中的版本单"
        eligible = False
        task = _task_response(db, row, ticket, actor)
    else:
        message = manager_message or "可选择起始阶段立即发送版本单并通知产品经理"
        eligible = not manager_message
        task = None
    options = [{"id": str(step.id), "step_name": step.step_name} for step in steps] if steps else [
        {"id": f"default:{index}", "step_name": name}
        for index, name in enumerate(("规划", "构建", "测试", "发布"), 1)
    ]
    state = {
        "version_id": display_version_id(row.version_id),
        "task": task,
        "can_generate": can_edit and eligible,
        "can_edit": can_edit,
        "message": message,
        "steps": options,
        "using_default_steps": not steps,
        "product_manager": {"id": manager.id, "name": manager.name or manager.username} if manager else None,
    }
    if task is None:
        state["subtasks"] = release_subtasks(db, row, actor=actor, product="ors")
    return state


def ensure_release(db, row, *, step_id=None, actor=None, now=None):
    now = now or utcnow()
    ticket = release_task(db, row, lock=True)
    if ticket is not None:
        row.version_meta = {**(row.version_meta or {}), "release_task_key": ticket.external_id, "configuration_locked": True}
        return ticket
    manager, message = manager_configuration(db, row, lock=True)
    if message:
        return None
    step = initial_release_step(db, step_id)
    version_id = display_version_id(row.version_id)
    key = (row.version_meta or {}).get("release_task_key") or f"ors-version:{uuid4().hex}"
    operator = actor["id"] if actor else "system:ors-manual"
    operator_name = (actor.get("name") or actor.get("username") or operator) if actor else "ORS 版本任务"
    row.version_meta = {**(row.version_meta or {}), "release_task_key": key, "configuration_locked": True}
    instant = local_time(now).astimezone(timezone.utc).replace(tzinfo=None)
    version = {"id": version_id, "semver": version_id}
    ticket = Task(
        title=f"ORS 版本单 · {version_id}",
        description=f"ORS {version_id} 版本单。请产品经理从{step.step_name}阶段开始维护版本范围、需求与发布安排，并按既有版本单流程推进。",
        task_type=TaskType.RELEASE,
        status=TaskStatus.IN_PROGRESS,
        created_by=operator,
        assigned_to=manager.id,
        project_name="ORS服务号",
        source="manual",
        external_id=key,
        metadata_info={"trigger": "ors_manual", "release_product": "ors", "ors_version": version, "release_version": version_id},
        created_at=instant,
        updated_at=instant,
        curr_step_id=step.id,
        curr_step_name=step.step_name,
    )
    db.add(ticket)
    db.flush()
    db.add(TaskOperationLog(
        task_id=ticket.id,
        operation_type=OperationType.CREATE,
        operator=operator,
        operator_name=operator_name,
        description=f"手动发送 ORS 版本单，从{step.step_name}阶段指派给{manager.name or manager.username}",
        detail={"version_id": row.version_id, "assigned_to": manager.id, "step_id": step.id},
    ))
    from app.utils.notification_utils import NotificationUtils
    db.add(NotificationOutbox(
        id=uuid4().hex,
        notify_type=NotificationUtils.NEW_TICKET,
        task_id=ticket.id,
        recipient_id=manager.id,
        scheduled_at=instant,
        status="pending",
        idempotency_key=f"{key}:{manager.id}",
        payload={"operator_name": operator_name},
    ))
    db.flush()
    return ticket
