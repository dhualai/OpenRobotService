"""USP 产品、版本和工单身份。不要用裸版本号把 ORS 工单关联到 USP。"""
from fastapi import HTTPException
from sqlalchemy import select

from app.models.task import TaskStatus, TaskType
from app.models.usp_version import UspVersion
from app.modules.admin.services.usp_version_schedule import canonical_id, version_indexes


def ticket_version(ticket):
    meta = getattr(ticket, "metadata_info", None) or {}
    raw = meta.get("release_version")
    if (getattr(ticket, "task_type", None) != TaskType.RELEASE or not isinstance(raw, str)
            or not raw.strip() or raw.strip().lower().startswith("ors:")
            or meta.get("release_product", "usp") != "usp" or meta.get("trigger") == "ors_manual"
            or "ors_version" in meta or (getattr(ticket, "external_id", None) or "").startswith("ors-version:")):
        return None
    return canonical_id(raw.strip())


def matches_owner(row, ticket):
    meta = row.version_meta or {}
    key = meta.get("release_task_key")
    if key and key != getattr(ticket, "external_id", None):
        return False
    owner = (meta.get("release_handoff") or {}).get("task_id")
    if not owner and not key:
        owner = (meta.get("release_generation") or {}).get("task_id")
    return not owner or str(owner) == str(ticket.id)


def version_for(db, ticket, *, lock=False):
    version = ticket_version(ticket)
    if not version:
        return None
    row = db.get(UspVersion, version, with_for_update=lock, populate_existing=lock)
    if row is None:
        versions, aliases = version_indexes(list(db.scalars(select(UspVersion))))
        match = aliases.get(version) or versions.get(version)
        if match:
            row = db.get(UspVersion, match.version_id, with_for_update=lock, populate_existing=lock)
    if row and not row.version_id.lower().startswith("ors:") and matches_owner(row, ticket):
        return row
    return None


def paired(db, ticket):
    return version_for(db, ticket) is not None


async def check_ticket_update(db, ticket, updates):
    """通用编辑、状态变更、改派都不能绕开版本单的发布约束。"""
    if not ticket_version(ticket) or not await db.run_sync(paired, ticket):
        return
    target = updates.get("status")
    if target and target != ticket.status and (
        target == TaskStatus.RESOLVED or
        (target in {TaskStatus.CLOSED, TaskStatus.ARCHIVING, TaskStatus.ARCHIVED}
         and ticket.status not in {TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.ARCHIVING})
    ):
        raise HTTPException(422, "请在 Release 编辑器审核并同时发布研发版和客户版，发布成功后自动完成版本单")
    if "metadata_info" in updates:
        old, new = ticket.metadata_info or {}, updates["metadata_info"] or {}
        for key in ("release_product", "release_version", "trigger", "ors_version", "usp_version"):
            if old.get(key) != new.get(key):
                raise HTTPException(422, "请通过版本管理维护版本单关联")
    if updates.get("ticket_type", ticket.task_type) != TaskType.RELEASE:
        raise HTTPException(422, "已关联的 USP 版本单不能通过通用编辑更改工单类型")
    assignee = updates.get("assigned_to")
    if (ticket.curr_step_name == "发布" and ticket.status == TaskStatus.IN_PROGRESS
            and assignee and assignee != ticket.assigned_to):
        await require_publisher(assignee)


async def require_publisher(username):
    import asyncio
    from app.modules.admin.api.usp import can_edit_members
    from app.services.permission_service import PermissionService

    actor = await asyncio.to_thread(PermissionService.get_user_with_roles, username, use_cache=False)
    if not actor or not actor.get("usp_product_access"):
        raise HTTPException(422, "所选发布处理人无 USP 产品访问权限，请更换处理人或联系管理员授权")
    if not can_edit_members(actor):
        raise HTTPException(422, "所选发布处理人缺少智库编辑权限，请更换处理人或联系管理员授权")


def has_text(record):
    return bool(((record or {}).get("content") or "").strip())


def drafts_ready(meta):
    return has_text(meta.get("release_draft")) and has_text(meta.get("customer_release_draft"))
