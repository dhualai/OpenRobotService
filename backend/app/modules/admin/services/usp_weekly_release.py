from collections import defaultdict
from datetime import timedelta, timezone
import logging
from uuid import uuid4

from sqlalchemy import and_, func, or_, select

from app.core.user_identity import user_keys
from app.models.identity import UserDB
from app.models.notification import NotificationOutbox
from app.models.task import ArchiveReport, OperationType, RelationType, Task, TaskOperationLog, TaskRelation, TaskStatus, TaskStep, TaskType
from app.models.usp_version import UspVersion
from app.core.usp_access import resolve_usp_organization, usp_member_filter
from app.modules.admin.services.usp_version_schedule import SYSTEM_EDITOR, canonical_id, canonical_rows, current_slot, local_time, lock_version_rows, slot_for_row, version_listing


logger = logging.getLogger(__name__)
DEFAULT_RELEASE_STEPS = ("规划", "构建", "测试", "发布")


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


def _version_ids(row):
    previous_ids = (row.version_meta or {}).get("previous_ids", [])
    return {canonical_id(row.version_id)} | {canonical_id(previous_id) for previous_id in previous_ids if previous_id}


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
        if bound_id not in _version_ids(row):
            if key:
                raise ValueError(f"版本单 #{ticket.id} 已绑定其他版本 {bound_id}，请核对归属")
            return None
    return ticket


def manager_configuration(db, row, *, lock=False):
    from app.modules.admin.api.usp import member_settings

    settings = member_settings(db, row.version_id, lock=lock)
    managers = {member["user_id"] for member in (settings.members if settings else []) if member.get("role") == "产品经理"}
    if len(managers) != 1:
        return None, "请在该版本参与人员中配置且仅配置一位产品经理，系统会自动重试生成版本单"
    org = resolve_usp_organization(db, lock=lock)
    query = select(UserDB.id, UserDB.name, UserDB.username).where(UserDB.id.in_(managers), usp_member_filter(org))
    manager = db.execute(query.with_for_update() if lock else query).first()
    if manager is None:
        return None, "该版本产品经理须为 USP 所属部门在职人员，请重新配置"
    return manager, ""


def normal_release_steps(db, *, lock=False):
    query = select(TaskStep).where(TaskStep.task_type == TaskType.RELEASE, TaskStep.sequence >= 0).order_by(TaskStep.sequence, TaskStep.id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return list(db.scalars(query))


def initial_release_step(db, step_id=None):
    steps = normal_release_steps(db, lock=True)
    if not steps:
        steps = [TaskStep(task_type=TaskType.RELEASE, step_name=name, sequence=index)
                 for index, name in enumerate(DEFAULT_RELEASE_STEPS, 1)]
        db.add_all(steps)
        db.flush()
    if step_id is None:
        return steps[0]
    for step in steps:
        if str(step.id) == step_id:
            return step
        if (step_id == f"default:{step.sequence}" and 1 <= step.sequence <= len(DEFAULT_RELEASE_STEPS)
                and step.step_name == DEFAULT_RELEASE_STEPS[step.sequence - 1]):
            return step
    raise ValueError("选择的版本单阶段已失效，请刷新后重新选择正常阶段")


def _subtask_progress(child, steps):
    if child.status in (TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.ARCHIVING, TaskStatus.ARCHIVED):
        return 100
    if child.status == TaskStatus.NEW:
        return 0
    if child.status != TaskStatus.IN_PROGRESS or child.curr_step_id not in steps:
        return None
    current = steps[child.curr_step_id]
    completed = sum(sequence < current for sequence in steps.values())
    return (100 * completed + len(steps) // 2) // len(steps)


def _subtask_relations(db, task_ids, release_id):
    endpoints = task_ids | ({release_id} if release_id is not None else set())
    query = select(TaskRelation.source_task_id, TaskRelation.target_task_id, TaskRelation.relation_type).where(
        TaskRelation.source_task_id.in_(endpoints), TaskRelation.target_task_id.in_(endpoints),
    )
    directions = {
        RelationType.SUBTASK: ("child", "parent"),
        RelationType.PREDECESSOR: ("predecessor", "successor"),
        RelationType.DUPLICATE: ("duplicate", "duplicate"),
    }
    relations = defaultdict(set)
    for source, target, relation_type in db.execute(query):
        if source == target:
            continue
        outgoing, incoming = directions[relation_type]
        if source in task_ids:
            relations[source].add((outgoing, target))
        if target in task_ids:
            relations[target].add((incoming, source))
    return relations


def release_scope(row, release_id=None, *, product="usp", audit=False):
    """版本页与自动生成共用同一组显式绑定及递归子任务。"""
    version = Task.metadata_info["ors_version" if product == "ors" else "usp_version"]
    version_number = func.coalesce(
        func.nullif(func.trim(version["semver"].as_string()), ""),
        func.nullif(func.trim(version["id"].as_string()), ""),
        func.nullif(func.trim(version.as_string()), ""),
    )
    aliases = {prefix + number for number in _version_ids(row) for prefix in ("", "v", "V")}
    bound_here = version_number.in_(aliases)
    can_inherit = or_(bound_here, version_number.is_(None))
    matches = bound_here
    if release_id is not None:
        child_ids = select(TaskRelation.target_task_id).where(
            TaskRelation.source_task_id == release_id,
            TaskRelation.relation_type == RelationType.SUBTASK,
        )
        matches = or_(matches, Task.id.in_(child_ids))
    eligible = (
        Task.task_type.in_((TaskType.REQUIREMENT, TaskType.BUG, TaskType.FIX)),
        Task.status != TaskStatus.DRAFT,
        Task.metadata_info["usp_version_pending"].as_boolean().is_not(True),
    )
    if audit:
        can_inherit = and_(can_inherit, *eligible[1:], Task.metadata_info["ors_version"].as_string().is_(None))
        eligible = eligible[:1]
    selected = select(Task.id, can_inherit.label("can_inherit")).where(*eligible, matches).cte(
        "usp_release_children", recursive=True
    )
    selected = selected.union(
        select(Task.id, can_inherit)
        .join(TaskRelation, TaskRelation.target_task_id == Task.id)
        .join(selected, selected.c.id == TaskRelation.source_task_id)
        .where(*eligible, TaskRelation.relation_type == RelationType.SUBTASK, selected.c.can_inherit,
               True if audit else can_inherit)
    )
    return selected


def release_subtasks(db, row, release_id=None, *, actor=None, product="usp"):
    selected = release_scope(row, release_id, product=product)
    children = db.execute(
        select(Task.id, Task.title, Task.task_type, Task.status, Task.curr_step_id, Task.curr_step_name, Task.assigned_to)
        .join(selected, selected.c.id == Task.id)
        .order_by(Task.id)
    ).all()
    if not children:
        return []

    steps_by_type = defaultdict(dict)
    step_query = select(TaskStep.task_type, TaskStep.id, TaskStep.sequence).where(
        TaskStep.task_type.in_({child.task_type for child in children}), TaskStep.sequence >= 0,
    )
    for task_type, step_id, sequence in db.execute(step_query):
        steps_by_type[task_type][step_id] = sequence

    reviewer_keys = user_keys(actor)
    if actor and actor.get("wechat_openid"):
        reviewer_keys.add(actor["wechat_openid"])
    assigned_ids = {child.id for child in children if child.assigned_to}
    anonymous = set(db.scalars(select(ArchiveReport.task_id).where(
        ArchiveReport.task_id.in_(assigned_ids), ArchiveReport.reviewer.in_(reviewer_keys),
        ArchiveReport.submit_status != "approved",
    ))) if assigned_ids and reviewer_keys else set()
    assignee_ids = {child.assigned_to for child in children if child.assigned_to and child.id not in anonymous}
    assignees = {actor_id: name or username for actor_id, name, username in db.execute(
        select(UserDB.id, UserDB.name, UserDB.username).where(UserDB.id.in_(assignee_ids))
    )} if assignee_ids else {}
    relations = _subtask_relations(db, {child.id for child in children}, release_id)
    return [
        {"id": str(child.id), "title": child.title, "ticket_type": child.task_type.value, "status": child.status.value,
         "step_name": child.curr_step_name,
         "assignee_name": None if child.id in anonymous else assignees.get(child.assigned_to, child.assigned_to),
         "progress_percent": _subtask_progress(child, steps_by_type[child.task_type]),
         "relations": [{"kind": kind, "task_id": str(task_id)} for kind, task_id in sorted(relations[child.id])]}
        for child in children
    ]


def release_task_state(db, row, now, *, can_edit=False, actor=None):
    ticket = release_task(db, row)
    steps = normal_release_steps(db)
    manager, manager_message = manager_configuration(db, row) if ticket is None else (None, "")
    task = None
    if ticket is not None:
        assignee = db.execute(select(UserDB.name, UserDB.username).where(UserDB.id == ticket.assigned_to)).first()
        task = {"id": str(ticket.id), "title": ticket.title, "status": ticket.status.value,
                "step_name": ticket.curr_step_name, "assignee_id": ticket.assigned_to,
                "assignee_name": (assignee.name or assignee.username) if assignee else ticket.assigned_to,
                "subtasks": release_subtasks(db, row, ticket.id, actor=actor)}
        message = "已关联系统任务中的版本单"
        eligible = False
    elif not can_schedule(db, row, now):
        message = "自动生成当前及计划中版本的版本单；历史版本不补建，当前版本仍按周一 09:00（北京时间）切换"
        eligible = False
    else:
        message = manager_message
        eligible = not message
        message = message or "系统会自动生成该版本的版本单并通知产品经理，也可选择起始阶段立即发送"
    options = [{"id": str(step.id), "step_name": step.step_name} for step in steps] if steps else [
        {"id": f"default:{index}", "step_name": name} for index, name in enumerate(DEFAULT_RELEASE_STEPS, 1)
    ]
    state = {"version_id": canonical_id(row.version_id), "task": task, "can_generate": can_edit and eligible,
             "can_edit": can_edit, "message": message, "steps": options, "using_default_steps": not steps,
             "product_manager": {"id": manager.id, "name": manager.name or manager.username} if manager else None}
    if task is None:
        state["subtasks"] = release_subtasks(db, row, actor=actor)
    return state


def ensure_weekly_release(db, now):
    rows = canonical_rows(lock_version_rows(db)).values()
    candidates = sorted((row for row in rows if can_schedule(db, row, now)), key=lambda row: row.version_id)
    for candidate in candidates:
        version_id = candidate.version_id
        try:
            with db.begin_nested():
                ensure_release(db, version_id, now)
        except Exception:
            logger.exception("USP 版本单生成失败 version=%s，将重试；该版本建单及通知已回滚", version_id)


def ensure_release(db, version_id, now, *, step_id=None, actor=None):
    lock_version_rows(db)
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
    manager, message = manager_configuration(db, row, lock=True)
    if message:
        logger.info("USP 版本单等待配置 version=%s: %s", row.version_id, message)
        return None
    step = initial_release_step(db, step_id)
    from app.utils.notification_utils import NotificationUtils

    start = slot_for_row(row)
    instant = local_time(now).astimezone(timezone.utc).replace(tzinfo=None)
    deadline = (start + timedelta(days=7)).astimezone(timezone.utc).replace(tzinfo=None)
    key = (row.version_meta or {}).get("release_task_key") or f"usp-version:{uuid4().hex}"
    operator = actor["id"] if actor else SYSTEM_EDITOR
    operator_name = (actor.get("name") or actor.get("username") or operator) if actor else "USP 版本任务"
    row.version_meta = {**(row.version_meta or {}), "release_task_key": key, "configuration_locked": True}
    ticket = Task(title=f"USP 版本单 · {version['semver']}",
                  description=f"USP {version['semver']} 版本单（计划开发周：{start.date().isoformat()}）。请产品经理从{step.step_name}阶段开始维护版本范围、需求与发布安排，并按既有版本单流程推进。",
                  task_type=TaskType.RELEASE, status=TaskStatus.IN_PROGRESS, created_by=operator,
                  assigned_to=manager.id, project_name="USP产品", source="manual", external_id=key,
                  metadata_info={"trigger": "usp_weekly", "week_start": start.isoformat(), "usp_version": version,
                                 "release_version": version["semver"]}, created_at=instant, updated_at=instant,
                  curr_step_id=step.id, curr_step_name=step.step_name, curr_step_endtime=deadline, deadline_at=deadline)
    db.add(ticket)
    db.flush()
    db.add(TaskOperationLog(task_id=ticket.id, operation_type=OperationType.CREATE, operator=operator,
                            operator_name=operator_name, description=f"{'手动发送' if actor else '自动生成'}版本单，从{step.step_name}阶段指派给{manager.name or manager.username}",
                            detail={"version_id": row.version_id, "assigned_to": manager.id, "step_id": step.id}))
    db.add(NotificationOutbox(id=uuid4().hex, notify_type=NotificationUtils.NEW_TICKET, task_id=ticket.id,
                              recipient_id=manager.id, scheduled_at=instant, status="pending",
                              idempotency_key=f"{key}:{manager.id}",
                              payload={"operator_name": operator_name}))
    db.flush()
    return ticket
