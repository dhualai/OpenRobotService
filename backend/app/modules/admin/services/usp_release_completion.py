"""USP 两版发布和对应版本单的完成共用发布事务。"""
import logging

from fastapi import HTTPException
from sqlalchemy import and_, func, or_, select, update

from app.core.user_identity import actor_username, user_keys
from app.models.notification import NotificationOutbox
from app.models.task import (OperationType, RelationType, SystemConfig, Task, TaskComment,
                             TaskOperationLog, TaskRelation, TaskStatus, TaskType)
from app.modules.admin.services import usp_release_handoff as handoff
from app.modules.admin.services.usp_version_schedule import canonical_id
from app.modules.tasks.services.task_policy_service import DEFAULT_POLICIES, _str_to_bool
from app.services.working_time_service import NOTIFY_TYPE_OVERDUE, NOTIFY_TYPE_WARNING
from app.utils.notification_utils import NotificationUtils

logger = logging.getLogger(__name__)


def linked_task(db, row, *, lock=False, include_completed=False):
    """只取本轮所绑定的发布单。兼容上线前已进入发布的周版本单和生成任务。"""
    meta = row.version_meta or {}
    binding = meta.get("release_handoff") or {}
    key = meta.get("release_task_key")
    task_id = binding.get("task_id") or (meta.get("release_generation") or {}).get("task_id")
    if not binding and key:
        from app.modules.admin.services.usp_weekly_release import release_task
        try:
            task = release_task(db, row, lock=lock)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
    elif task_id and str(task_id).isdigit():
        task = db.get(Task, int(task_id), with_for_update=lock, populate_existing=lock)
    else:
        return None
    completed = task and task.status in (
        TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.ARCHIVING, TaskStatus.ARCHIVED,
    )
    # 已完成的工单只用于展示，写入路径绝不能再次触发完成动作。
    if task and task.task_type == TaskType.RELEASE and completed and (lock or not include_completed):
        return None
    if (task and task.task_type == TaskType.RELEASE
            and (completed or (task.status == TaskStatus.IN_PROGRESS and task.curr_step_name == "发布"))
            and (not key or task.external_id == key)
            and (not binding or task.step_phase_round == binding.get("round"))
            and handoff._version(db, task, row.version_id) is row):
        return task
    if binding and lock:
        raise HTTPException(409, "版本单已退回、改绑或离开发布阶段，请刷新核对")
    return None


def lock_publication(db, row):
    """与生成、阶段推进保持同一锁顺序。等版本锁时若发生改绑，不能再反向锁新工单。"""
    from app.modules.admin.services.usp_release_content import locked_row

    def binding_key():
        meta = row.version_meta or {}
        return (meta.get("release_task_key"), meta.get("release_handoff"),
                (meta.get("release_generation") or {}).get("task_id"), meta.get("previous_ids"))

    before = binding_key()
    task = linked_task(db, row, lock=True)
    row = locked_row(db, row)
    if binding_key() != before:
        raise HTTPException(409, "版本单绑定已变化，请刷新后核对")
    return row, task


def _check_dependencies(db, task_id):
    # 同步发布事务直接读策略，避免异步策略服务初始化缺省配置时提前提交。
    checks = {
        RelationType.PREDECESSOR: ("block_predecessor_on_resolved", {TaskStatus.RESOLVED, TaskStatus.CLOSED}),
        RelationType.SUBTASK: ("block_subtask_on_resolved", {TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.CANCELED}),
    }
    policy = {name: DEFAULT_POLICIES[name]["value"] for name, _ in checks.values()}
    for name, value in db.execute(select(SystemConfig.config_key, SystemConfig.config_value)
                                  .where(SystemConfig.config_key.in_(policy.keys()))):
        policy[name] = _str_to_bool(value)
    for relation, (name, allowed) in checks.items():
        if policy[name]:
            blocked = db.scalar(select(Task.id).join(TaskRelation, TaskRelation.target_task_id == Task.id)
                                .where(TaskRelation.source_task_id == task_id, TaskRelation.relation_type == relation,
                                       Task.status.not_in(allowed)).limit(1))
            if blocked:
                raise HTTPException(422, f"关联工单 #{blocked} 尚未完成，暂不能发布并完成版本单")


def check_publish(db, task, actor, body):
    from app.modules.admin.api.auth import has_permission_code
    if not (body.publish and body.publish_customer and (body.customer_content or "").strip()):
        raise HTTPException(422, "请审核客户版，研发版和客户版必须一起发布")
    if not task:
        return
    if task.assigned_to not in user_keys(actor) and not has_permission_code(actor, "backend:tasks:operate"):
        raise HTTPException(403, "请由当前版本单处理人或有工单操作权限的人员发布")
    _check_dependencies(db, task.id)


def complete(db, task, row, actor):
    """调用方已锁定版本和工单。写入失败时两版内容和工单一起回滚。"""
    version = canonical_id(row.version_id)
    name = actor.get("name") or actor_username(actor)
    description = f"{name} 已同时发布 USP v{version} 两版说明（研发版、客户版），版本单已处理完成。"
    task.status = TaskStatus.RESOLVED
    task.resolved_at = task.updated_at = func.now()
    task.reply_count = Task.reply_count + 1
    db.add(TaskOperationLog(task_id=task.id, operation_type=OperationType.STATUS_CHANGE,
                            operator=actor_username(actor), operator_name=name, to_status=task.status.value,
                            description=description, detail={"from": TaskStatus.IN_PROGRESS.value,
                                                             "to": task.status.value, "release_version": version}))
    comment = TaskComment(task_id=task.id, created_by="system", is_public=True, content=description)
    db.add(comment)
    db.execute(update(NotificationOutbox).where(
        NotificationOutbox.task_id == task.id,
        or_(
            and_(NotificationOutbox.notify_type.in_((NOTIFY_TYPE_OVERDUE, NOTIFY_TYPE_WARNING)),
                 NotificationOutbox.status.in_(("pending", "sending"))),
            and_(NotificationOutbox.notify_type == NotificationUtils.STEP_NOTIFICATION,
                 NotificationOutbox.status.in_((handoff.WAIT, handoff.SENDING, handoff.CARD_ONLY))),
        ),
    ).values(status="cancelled"))
    db.flush()
    db.refresh(comment)
    db.refresh(task)
    return comment


async def broadcast_completion(task_id, task, comment, operator):
    from app.modules.tasks.api.ws import ws_broadcast_comment, ws_broadcast_task_updated
    try:
        await ws_broadcast_task_updated(task_id, task)
        await ws_broadcast_comment("comment.created", task_id, comment)
    except Exception:
        logger.exception("版本单已完成，实时刷新失败 task=%s", task_id)
    try:
        from app.core.db import AsyncSessionLocal
        from app.modules.tasks.services.ticket_service import TicketService
        async with AsyncSessionLocal() as db:
            await TicketService.notify_status_change(db, task, TaskStatus.RESOLVED, operator, wait=True)
    except Exception:
        logger.exception("版本单完成通知失败 task=%s", task_id)
