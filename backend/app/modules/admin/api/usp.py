from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.integrations.api import verify_sync_api_key
from app.models.identity import UserDB
from app.models.task import TaskStatus
from app.models.usp_version import UspVersion, UspVersionMember
from app.models.ors_version import OrsVersion
from app.modules.admin.api.auth import get_current_active_user_from_token, has_permission_code
from app.core.usp_access import eligible_usp_member_ids, resolve_usp_organization, usp_member_filter
from app.modules.admin.api import kb_browse
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.services import usp_release_completion, usp_release_content, usp_release_store
from app.modules.admin.services.usp_release_changes import Change
from app.modules.admin.services.usp_release_features import MAX_CHANGES, ReleaseFeatureChange, rename_published_changes
from app.modules.admin.services import usp_version_schedule as version_schedule
from app.modules.admin.services.usp_version_releases import release_directory, release_file
from app.modules.admin.services.product_versions import version_product
from app.services.permission_service import PERM_KB_ADMIN, PERM_KB_WRITE
from app.modules.tasks.usp_participant_sync import (
    DEFAULT_PARTICIPANT_ROLES,
    fetch_default_participants,
)


router = APIRouter(prefix="/usp", tags=["usp-product"], dependencies=[Depends(require_usp_access)])
# 只读参考数据（版本列表 / 部门人员候选）：快速提单对所有登录用户开放，
# 不能受 USP 产品编辑权限（require_usp_access）限制，否则非 USP 所属部门
# 用户提单时版本面板 403（生产 1211 实锤：/p/app/call → /usp/versions 403）。
# 仍要求登录；编辑类接口继续走上面的受保护 router。
public_router = APIRouter(prefix="/usp", tags=["usp-product"])
VersionId = Annotated[str, Path(min_length=1, max_length=100)]
MemberRole = Literal["负责人", "产品经理", "研发", "前端", "后端", "算法", "数据", "测试"]
DefaultForTaskType = Literal["requirement", "fix"]


class MemberBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: MemberRole
    user_id: str = Field(min_length=1, max_length=64)
    # 该成员是否默认加入某些类型的工单：["requirement"] / ["fix"] / ["requirement","fix"] / [] / 未传
    default_for: list[DefaultForTaskType] = Field(default_factory=list, max_length=2)


class MembersUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[MemberBinding] = Field(max_length=200)


class DocumentsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ids: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(max_length=200)


class ReleaseTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str | None = Field(default=None, max_length=32, pattern=r"^(?:[1-9][0-9]{0,18}|default:[1-4])$")


class VersionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str = Field(min_length=1, max_length=100)


class VersionRename(VersionCreate):
    fallback_version_id: str | None = Field(default=None, min_length=1, max_length=100)


class ReleaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(max_length=131072)
    tip: str = Field(max_length=10000)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    publish: bool = False
    customer_content: str | None = Field(default=None, max_length=131072)
    publish_customer: bool = False
    change_records: list[Change] | None = Field(default=None, max_length=MAX_CHANGES)
    feature_changes: list[ReleaseFeatureChange] | None = Field(default=None, max_length=MAX_CHANGES)


class KnowledgeReleaseUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    content: str = Field(max_length=131072)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class ReleaseDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_ids: list[Annotated[str, Field(pattern=r"^[0-9]{1,19}$")]] = Field(min_length=1, max_length=30)


@dataclass(frozen=True)
class MemberConfiguration:
    members: list[dict[str, str]]
    members_configured: bool


def normalize_version_id(version_id: str, *, allow_legacy: bool = False) -> str:
    if version_product(version_id) != "usp":
        raise HTTPException(422, detail="不能跨产品访问版本配置")
    parts = version_schedule.version_parts(version_id)
    if parts:
        return ".".join(map(str, parts))
    if allow_legacy:
        return version_id
    raise HTTPException(422, detail="版本号须为非负的年.月.周（可带 v 前缀），月份从 0 到 11，允许历史周号及人工跳号")


def can_edit_members(actor: dict[str, Any]) -> bool:
    if set(actor.get("permissions") or []) & {"admin", "*"}:
        return True
    return has_permission_code(actor, PERM_KB_WRITE) or has_permission_code(actor, PERM_KB_ADMIN)


def stored_version_ids(db: Session) -> set[str]:
    return {version_id for version_id in db.scalars(select(UspVersion.version_id).union(select(UspVersionMember.version_id))) if version_product(version_id) == "usp"}


def version_alias_ids(db: Session, version_id: str) -> list[str]:
    stored_ids = stored_version_ids(db)
    return sorted(alias for alias in stored_ids if alias != version_id and normalize_version_id(alias, allow_legacy=True) == version_id)


def document_settings(db: Session, version_id: str) -> UspVersion | None:
    settings = db.get(UspVersion, version_id)
    if settings is not None:
        return settings
    for alias in version_alias_ids(db, version_id):
        candidate = db.get(UspVersion, alias)
        if candidate is None:
            continue
        if settings is not None and settings.document_ids != candidate.document_ids:
            raise HTTPException(409, detail="存在不同的历史版本文档配置，请确认后重新保存")
        settings = candidate
    return settings


def stored_member_configuration(db: Session, version_id: str, *, lock: bool = False) -> MemberConfiguration | None:
    model = OrsVersion if version_product(version_id) == "ors" else UspVersion
    settings = db.scalar(select(model).where(model.version_id == version_id).with_for_update().execution_options(populate_existing=True)) if lock else db.get(model, version_id)
    if version_product(version_id) == "ors":
        return MemberConfiguration(members=list(settings.members or []), members_configured=settings.members_configured) if settings else None
    query = (select(UspVersionMember.role, UspVersionMember.user_id, UspVersionMember.updated_by, UspVersionMember.default_for)
             .where(UspVersionMember.version_id == version_id)
             .order_by(UspVersionMember.role, UspVersionMember.user_id))
    if lock:
        query = query.with_for_update()
    members = [
        {"role": row.role, "user_id": row.user_id, "updated_by": row.updated_by, "default_for": list(row.default_for or [])}
        for row in db.execute(query)
    ]
    if settings is None and not members:
        return None
    return MemberConfiguration(members=members, members_configured=bool(settings and settings.members_configured))


def replace_compatibility_members(db: Session, version_id: str, members: list[dict]) -> None:
    db.execute(delete(UspVersionMember).where(UspVersionMember.version_id == version_id))
    for member in members:
        db.add(UspVersionMember(version_id=version_id, **member))


def legacy_member_version_id(db: Session, version_id: str, *, lock: bool = False) -> str | None:
    selected_id = None
    selected_bindings = None
    for alias in version_alias_ids(db, version_id):
        settings = stored_member_configuration(db, alias, lock=lock)
        members = settings.members if settings else []
        if not members and (settings is None or not settings.members_configured):
            continue
        bindings = {(member["role"], member["user_id"]) for member in members}
        if selected_bindings is not None and selected_bindings != bindings:
            raise HTTPException(409, detail="存在不同的历史版本人员配置，请确认后重新保存")
        if selected_id is None:
            selected_id = alias
        selected_bindings = bindings
    return selected_id


def editable_settings(db: Session, version_id: str, actor: dict[str, Any], *, preserve_documents: bool = True) -> UspVersion:
    settings = db.scalar(select(UspVersion).where(UspVersion.version_id == version_id).with_for_update())
    if settings is None:
        source_ids = [version_id, *version_alias_ids(db, version_id)]
        existing = db.scalars(select(UspVersion).where(UspVersion.version_id.in_(source_ids)).with_for_update()).all()
        existing_members = db.scalars(select(UspVersionMember).where(UspVersionMember.version_id.in_(source_ids)).with_for_update()).all()
        if not existing and not existing_members:
            raise HTTPException(404, detail="版本不存在或已改号，请刷新版本列表后重试")
        previous = document_settings(db, version_id) if preserve_documents else next(iter(existing), None)
        settings = UspVersion(version_id=version_id, members=[], document_ids=list(previous.document_ids) if previous and preserve_documents else [], members_configured=False, version_meta=dict(previous.version_meta or {}) if previous else None)
        db.add(settings)
    settings.updated_by = actor.get("id") or actor["username"]
    settings.version_meta = {**(settings.version_meta or {}), "configuration_locked": True}
    return settings


def member_settings(db: Session, version_id: str, fallback_version_id: str | None = None, *, lock: bool = False) -> MemberConfiguration | None:
    settings = stored_member_configuration(db, version_id, lock=lock)
    if version_product(version_id) == "ors":
        return settings
    members = settings.members if settings else []
    if not members:
        if settings is None or not settings.members_configured:
            alias = legacy_member_version_id(db, version_id, lock=lock)
            if alias is not None:
                return stored_member_configuration(db, alias, lock=lock)
            if fallback_version_id and fallback_version_id != version_id:
                return member_settings(db, fallback_version_id, lock=lock)
    return settings


def member_response(db: Session, version_id: str, actor: dict[str, Any], fallback_version_id: str | None = None) -> dict:
    settings = member_settings(db, version_id, fallback_version_id)
    members = settings.members if settings else []
    user_ids = {member["user_id"] for member in members}
    users = {user.id: user for user in db.execute(select(UserDB.id, UserDB.name, UserDB.username).where(UserDB.id.in_(user_ids)))} if user_ids else {}
    items = []
    for member in sorted(members, key=lambda item: (item["role"], item["user_id"])):
        user = users.get(member["user_id"])
        items.append({
            "role": member["role"],
            "user_id": member["user_id"],
            "name": (user.name or user.username or member["user_id"]) if user else member["user_id"],
            "username": (user.username or "") if user else "",
            "default_for": list(member.get("default_for") or []),
        })
    return {
        "items": items,
        "can_edit": can_edit_members(actor),
    }


def managed_version_ids(db: Session) -> list[str]:
    stored_ids = stored_version_ids(db)
    versions = set()
    for stored_id in stored_ids:
        try:
            versions.add(normalize_version_id(stored_id))
        except HTTPException:
            continue
    return sorted(versions, key=lambda version: tuple(int(part) for part in version.split(".")), reverse=True)


@public_router.get("/versions")
def get_versions(
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    return {
        **version_schedule.version_listing(db, version_schedule.utcnow()),
        "can_edit": can_edit_members(actor),
    }


@public_router.get("/current-version", summary="AI 查询当前 USP 版本（X-API-Key）")
def get_current_version(
    db: Session = Depends(get_db),
    _: str = Depends(verify_sync_api_key),
):
    """给 AI 进程查询「后台管理 → USP 调度产品」维护的当前 USP 版本。"""
    listing = version_schedule.version_listing(db, version_schedule.utcnow())
    current_id = listing.get("current_version_id")
    current = next(
        (item for item in listing.get("items", []) if item.get("version_id") == current_id),
        None,
    ) or {}
    planned = [
        {
            "version_id": item.get("version_id"),
            "development_start": item.get("development_start"),
        }
        for item in listing.get("items", [])
        if item.get("status") == "计划中"
    ][:3]
    return {
        "current_version_id": current_id,
        "status": current.get("status"),
        "development_start": current.get("development_start"),
        "release": current.get("release"),
        "planned_versions": planned,
        "next_refresh_at": listing.get("next_refresh_at"),
    }


@router.post("/versions")
def create_version(
    body: VersionCreate,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能维护版本")
    version_id = normalize_version_id(body.version_id)
    try:
        rows = version_schedule.lock_version_rows(db)
        _, aliases = version_schedule.version_indexes(rows)
        if version_id in managed_version_ids(db) or version_id in aliases:
            raise HTTPException(409, detail="目标版本已存在或已归属其他版本，请选择其他版本号")
        db.add(UspVersion(version_id=version_id, members=[], document_ids=[], members_configured=False, updated_by=actor.get("id") or actor["username"], version_meta=version_schedule.manual_metadata(None, version_schedule.utcnow())))
        version_schedule.inherit_members(db, version_schedule.utcnow())
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="目标版本已存在或版本配置发生冲突，请刷新后重试") from None
    return {**get_versions(db, actor), "version_id": version_id}


@router.post("/versions/{version_id}/skip")
def skip_version(
    version_id: VersionId,
    body: VersionCreate,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能维护版本")
    current_id = normalize_version_id(version_id)
    target_id = normalize_version_id(body.version_id)
    now = version_schedule.utcnow()
    try:
        version_schedule.skip_current_version(db, now, kb_browse.KB_ROOT, current_id, target_id, actor.get("id") or actor["username"])
        listing = version_schedule.version_listing(db, now)
        db.commit()
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="版本配置发生冲突，请刷新后重试") from None
    return {**listing, "can_edit": True, "version_id": target_id}


@router.patch("/versions/{version_id}")
def rename_version(
    version_id: VersionId,
    body: VersionRename,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能维护版本")
    version_id = normalize_version_id(version_id)
    if body.fallback_version_id:
        normalize_version_id(body.fallback_version_id, allow_legacy=True)
    target_id = normalize_version_id(body.version_id)
    if version_id == target_id:
        raise HTTPException(400, detail="新版本号与原版本号相同")
    try:
        rows = version_schedule.lock_version_rows(db)
        _, aliases = version_schedule.version_indexes(rows)
        alias_owner = aliases.get(target_id)
        if alias_owner is not None and version_schedule.canonical_id(alias_owner.version_id) != version_id:
            raise HTTPException(409, detail="目标版本号已归属其他版本，不能重复使用")
        all_members = list(db.scalars(select(UspVersionMember).order_by(UspVersionMember.version_id, UspVersionMember.role, UspVersionMember.user_id).with_for_update()))
        source_ids = [version_id, *version_alias_ids(db, version_id)]
        source_rows = [row for row in rows if row.version_id in source_ids]
        source_members = [row for row in all_members if row.version_id in source_ids]
        if not source_rows and not source_members:
            raise HTTPException(404, detail="原版本不存在，请刷新后重试")
        if target_id in managed_version_ids(db):
            targets = [row for row in rows if version_schedule.canonical_id(row.version_id) == target_id]
            member_ids = {row.version_id for row in all_members}
            if len(targets) != 1 or targets[0].version_id != target_id or not version_schedule.is_placeholder(targets[0], member_ids):
                raise HTTPException(409, detail="目标版本已存在，不能覆盖已有配置")
            db.delete(targets[0])
            db.flush()
        settings = document_settings(db, version_id)
        document_ids = list(settings.document_ids) if settings else []
        members = member_response(db, version_id, actor, body.fallback_version_id)["items"]
        member_source = member_settings(db, version_id, body.fallback_version_id)
        members_configured = bool(members) or bool(member_source and member_source.members_configured)
        updated_by = actor.get("id") or actor["username"]
        bindings = [{"role": member["role"], "user_id": member["user_id"], "updated_by": updated_by} for member in members]
        meta = version_schedule.manual_metadata(settings, version_schedule.utcnow(), source_ids)
        meta["previous_ids"] = [alias for alias in meta.get("previous_ids", []) if version_schedule.canonical_id(alias) != target_id]
        rename_published_changes(db, meta, version_id, target_id)
        db.add(UspVersion(version_id=target_id, members=bindings, document_ids=document_ids, members_configured=members_configured, updated_by=updated_by, version_meta=meta))
        db.flush()
        replace_compatibility_members(db, target_id, bindings)
        db.flush()
        db.execute(delete(UspVersionMember).where(UspVersionMember.version_id.in_(source_ids)))
        db.execute(delete(UspVersion).where(UspVersion.version_id.in_(source_ids)))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="版本配置发生冲突，请刷新后重试") from None
    return {**get_versions(db, actor), "version_id": target_id}


@router.get("/versions/{version_id}/release")
def get_release(
    version_id: VersionId,
    db: Session = Depends(get_db),
    actor: dict = Depends(require_usp_access),
):
    version_id = normalize_version_id(version_id, allow_legacy=True)
    settings = document_settings(db, version_id)
    if settings is None:
        return {"version_id": version_id, "content": None, "tip": "", "can_edit": False, "public_notice": usp_release_content.PUBLIC_NOTICE}
    return release_response(db, settings, actor)


def release_response(db, settings, actor):
    product = version_product(settings.version_id)
    can_edit = can_edit_members(actor)
    if product == "usp":
        result = usp_release_store.release_view(settings, can_edit=can_edit, db=db)
        if can_edit:
            task = usp_release_completion.linked_task(db, settings, include_completed=True)
            if task and task.status == TaskStatus.IN_PROGRESS:
                result["release_task_id"] = str(task.id)
            elif task and result.get("published_at") and result.get("customer_published_at"):
                result["resolved_release_task_id"] = str(task.id)
            if result.get("release_task_id") or (settings.version_meta or {}).get("release_handoff"):
                result["release_requires_both"] = True
    else:
        result = usp_release_content.read_release(db, settings, kb_browse.KB_ROOT)
        result["can_edit"] = can_edit
    result["media_sigs"] = release_media_signatures(result, product=product)
    return result


def release_media_signatures(document, *, product="usp"):
    folder = release_directory(kb_browse.KB_ROOT, product=product)
    if not folder or not document.get("path"):
        return {}
    signatures = {}
    for virtual_path, signature in kb_browse._media_sigs_for(document.get("content") or "", document["path"]).items():
        try:
            candidate = kb_browse._resolve(virtual_path)
        except HTTPException:
            continue
        if candidate.is_relative_to(folder.resolve()) and candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif"} and candidate.is_file():
            signatures[virtual_path] = signature
    return signatures


def require_release_editor(actor):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能编辑 Release、版本 tip 或生成 AI 草稿")


def release_settings(db, version_id):
    settings = document_settings(db, normalize_version_id(version_id, allow_legacy=True))
    if settings is None:
        raise HTTPException(404, detail="版本不存在或已改号，请刷新版本列表后重试")
    return settings


@router.get("/versions/{version_id}/release/generation-status")
def get_release_generation_status(
    version_id: VersionId, task_id: int, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    """工单入口只读取当前交接的生成状态，不读取双版正文或触发归属查询。"""
    meta = release_settings(db, version_id).version_meta or {}
    job = meta.get("release_generation") or {}
    binding = meta.get("release_handoff") or {}
    if str(job.get("task_id")) != str(task_id) or binding.get("task_id", task_id) != task_id:
        return {"status": None}
    return {"status": job.get("status")}


@router.get("/versions/{version_id}/release-task")
def get_weekly_release_task(
    version_id: VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    from app.modules.admin.services.usp_weekly_release import release_task_state

    try:
        return release_task_state(db, release_settings(db, version_id), version_schedule.utcnow(), can_edit=can_edit_members(actor), actor=actor)
    except ValueError as error:
        raise HTTPException(409, detail=str(error)) from None


@router.post("/versions/{version_id}/release-task")
def trigger_weekly_release_task(
    version_id: VersionId, body: ReleaseTaskCreate | None = None,
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    from app.modules.admin.services.usp_weekly_release import ensure_release, release_task_state

    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能触发版本单")
    now = version_schedule.utcnow()
    try:
        version_schedule.sync_versions(db, now, kb_browse.KB_ROOT)
        db.flush()
        settings = release_settings(db, version_id)
        state = release_task_state(db, settings, now, can_edit=True, actor=actor)
        if state["task"] is not None:
            return state
        if not state["can_generate"]:
            raise HTTPException(409, detail=state["message"])
        ticket = ensure_release(db, settings.version_id, now, step_id=body.step_id if body else None, actor=actor)
        if ticket is None:
            raise HTTPException(409, detail="版本单配置已变更，请刷新后重试")
        db.commit()
        return release_task_state(db, release_settings(db, version_id), now, can_edit=True, actor=actor)
    except IntegrityError:
        db.rollback()
        state = release_task_state(db, release_settings(db, version_id), now, can_edit=True, actor=actor)
        if state["task"] is not None:
            return state
        raise HTTPException(409, detail="版本单配置发生并发变更，请刷新后重试") from None
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, detail=str(error)) from None


def release_write_db(db: Session = Depends(get_db)):
    # 等锁前的版本查询不能固定 MySQL 的一致性快照。只调整本次写事务。
    if db.get_bind().dialect.name == "mysql" and not db.in_transaction():
        db.connection(execution_options={"isolation_level": "READ COMMITTED"})
    return db


class AttributionUpdate(BaseModel):
    target: str | None = Field(default=None, pattern="^(draft|published)$")
    draft_revision: str | None = Field(default=None, max_length=64)
    model_config = ConfigDict(extra="forbid")

    analysis_id: str = Field(max_length=32)
    analysis_revision: int = Field(ge=1)
    publication_id: str | None = Field(default=None, max_length=32)
    item_id: str = Field(max_length=64)
    decision: str = Field(pattern="^(assign_existing|create|keep)$")
    reason: str = Field(min_length=1, max_length=500)
    feature_id: str | None = Field(default=None, max_length=64)
    platform: str = Field(default="", max_length=100)
    name: str = Field(default="", max_length=120)


@router.post("/versions/{version_id}/release/attribution")
def update_attribution(version_id: VersionId, body: AttributionUpdate,
                       db: Session = Depends(release_write_db), actor: dict = Depends(require_usp_access)):
    from app.modules.admin.services.usp_release_review import revise
    require_release_editor(actor)
    row = usp_release_content.locked_row(db, release_settings(db, version_id))
    revise(db, row, body, actor)
    db.commit()
    return release_response(db, row, actor)


@router.post("/versions/{version_id}/release/publications/{publication_id}/retry")
def retry_publication(version_id: VersionId, publication_id: str,
                      db: Session = Depends(release_write_db), actor: dict = Depends(require_usp_access)):
    from app.modules.admin.services.usp_release_review import retry
    require_release_editor(actor)
    row = usp_release_content.locked_row(db, release_settings(db, version_id))
    retry(db, row, publication_id)
    db.commit()
    return release_response(db, row, actor)


@router.put("/versions/{version_id}/release")
def put_release(
    version_id: VersionId, body: ReleaseUpdate,
    db: Session = Depends(release_write_db), actor: dict = Depends(require_usp_access),
    background_tasks: BackgroundTasks = None,
):
    require_release_editor(actor)
    settings = release_settings(db, version_id)
    task = None
    try:
        if body.publish or body.publish_customer:
            settings, task = usp_release_completion.lock_publication(db, settings)
            if task or (settings.version_meta or {}).get("release_handoff"):
                usp_release_completion.check_publish(db, task, actor, body)
        usp_release_store.save_draft(
            db, settings, actor, body.content, body.tip, body.revision, publish=body.publish,
            customer_content=body.customer_content, publish_customer=body.publish_customer,
            change_records=[c.model_dump() for c in body.change_records] if body.change_records is not None else None,
            feature_changes=[change.model_dump() for change in body.feature_changes] if body.feature_changes is not None else None,
            commit=False, completing_task=task is not None,
        )
        if task:
            comment = usp_release_completion.complete(db, task, settings, actor)
            # 后台广播使用提交时快照，避免会话关闭或 expire_on_commit 后再触发查询。
            db.expunge(comment)
            db.expunge(task)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Release 或功能表已更新，请刷新后重试") from None
    except Exception:
        db.rollback()
        raise
    result = release_response(db, settings, actor)
    if task:
        result["completed_release_task_id"] = str(task.id)
        if background_tasks is not None:
            background_tasks.add_task(usp_release_completion.broadcast_completion, task.id, task, comment, actor.get("username") or actor.get("id"))
    return result


@router.get("/versions/{version_id}/release/history")
def get_release_history(
    version_id: VersionId,
    before: Annotated[str | None, Query(max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    return usp_release_store.publication_history(
        db, release_settings(db, version_id), kb_browse.KB_ROOT,
        before=before, limit=limit, can_edit=can_edit_members(actor),
    )


def settings_for_release_path(db, path, *, product="usp"):
    physical = kb_browse._real_rel(path)
    try:
        requested = release_file(kb_browse.KB_ROOT, physical, product=product)
    except (TypeError, ValueError):
        return None
    matches = []
    for settings in db.scalars(select(OrsVersion if product == "ors" else UspVersion)):
        if version_product(settings.version_id) != product:
            continue
        reference = (settings.version_meta or {}).get("release")
        if not reference:
            continue
        try:
            if release_file(kb_browse.KB_ROOT, reference.get("path", ""), product=product) == requested:
                matches.append(settings)
        except (TypeError, ValueError):
            continue
    if product == "usp":
        matches = list(version_schedule.canonical_rows(matches).values())
    if len(matches) > 1:
        raise HTTPException(409, detail="该 Release 关联多个版本，请先核对关联")
    return matches[0] if matches else None


@router.get("/knowledge-release")
def get_knowledge_release(
    path: Annotated[str, Query(min_length=1, max_length=1024)],
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
    kb_actor: dict = Depends(kb_browse.require_kb_department),
):
    settings = settings_for_release_path(db, path)
    return release_response(db, settings, actor) if settings else None


@router.put("/knowledge-release")
def put_knowledge_release(
    body: KnowledgeReleaseUpdate,
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
    kb_actor: dict = Depends(kb_browse.require_kb_department),
):
    require_release_editor(actor)
    settings = settings_for_release_path(db, body.path)
    if settings is None:
        raise HTTPException(404, detail="文档尚未关联 USP 版本，不能从此接口修改")
    current = usp_release_store.release_view(settings, can_edit=True)
    tip = current["draft_tip"] if current["draft_tip"] is not None else current["tip"]
    usp_release_store.save_draft(db, settings, actor, body.content, tip, body.revision)
    return release_response(db, settings, actor)


@router.get("/release-work-orders")
def release_work_orders(
    query: Annotated[str, Query(max_length=100)] = "",
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    require_release_editor(actor)
    from app.modules.admin.services.usp_release_ai import work_order_options

    return work_order_options(db, actor, query)


@router.post("/versions/{version_id}/release-draft")
async def release_draft(
    version_id: VersionId, body: ReleaseDraftRequest, request: Request,
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    require_release_editor(actor)
    from app.modules.admin.services.usp_release_ai import generate_release_draft

    settings = release_settings(db, version_id)
    bearer = request.headers.get("Authorization", "")
    auth = {"authorization": bearer} if bearer.startswith("Bearer ") else {}
    return await generate_release_draft(db, actor, settings.version_id, body.task_ids, **auth)


@public_router.get("/member-options")
def member_options(
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    org = resolve_usp_organization(db)
    if org is None:
        return {"department_id": None, "department_name": None, "items": []}
    rows = db.execute(
        select(UserDB.id, UserDB.username, UserDB.name)
        .where(usp_member_filter(org))
        .order_by(UserDB.name, UserDB.username)
    ).all()
    return {
        "department_id": org.department_id,
        "department_name": org.department_name,
        "items": [{"id": row.id, "username": row.username, "name": row.name or row.username} for row in rows],
    }


@public_router.get("/default-participants")
def get_default_participants(
    task_type: Annotated[str, Query(min_length=1, max_length=32, description="工单类型：requirement 或 fix")],
    usp_version: Annotated[str | None, Query(min_length=1, max_length=100, description="USP 版本号；不传则自动取当前版本")] = None,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    """查询某类工单（requirement / fix）的 USP 默认业务角色参与人。

    返回结构：{ 工单角色名: [username...] }，已将 USP 角色映射为工单角色。
    仅返回在 UspVersionMember 中 default_for 包含该 task_type 的成员。
    所有登录用户可调用（public_router），用于工单创建时预填默认参与人。
    """
    normalized_version = normalize_version_id(usp_version, allow_legacy=True) if usp_version else None
    result = fetch_default_participants(db, task_type, normalized_version)
    return result


@router.get("/versions/{version_id}/members")
def get_members(
    version_id: VersionId,
    fallback_version_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    version_id = normalize_version_id(version_id, allow_legacy=True)
    if fallback_version_id:
        normalize_version_id(fallback_version_id, allow_legacy=True)
    return member_response(db, version_id, actor, fallback_version_id)


@router.put("/versions/{version_id}/members")
def put_members(
    version_id: VersionId,
    body: MembersUpdate,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能配置参与人员")
    version_id = normalize_version_id(version_id)
    bindings = {(member.role, member.user_id) for member in body.items}
    if len(bindings) != len(body.items):
        raise HTTPException(400, detail="同一角色不能重复选择同一人员")
    user_ids = {member.user_id for member in body.items}
    for attempt in range(3):
        try:
            version_schedule.lock_version_rows(db)
            if eligible_usp_member_ids(db, user_ids) != user_ids:
                raise HTTPException(400, detail="仅可选择 USP 所属部门在职人员，请刷新人员列表")
            settings = editable_settings(db, version_id, actor)
            settings.members_configured = True
            actor_id = actor.get("id") or actor["username"]
            members_payload = [
                {
                    "role": member.role,
                    "user_id": member.user_id,
                    "updated_by": actor_id,
                    "default_for": list(member.default_for or []),
                }
                for member in body.items
            ]
            settings.members = members_payload
            settings.version_meta = {key: value for key, value in (settings.version_meta or {}).items() if key != "members_inherited_from"}
            replace_compatibility_members(db, version_id, members_payload)
            version_schedule.inherit_members(db, version_schedule.utcnow())
            db.commit()
            break
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, detail="人员配置发生冲突，请刷新后重试") from None
        except OperationalError as error:
            db.rollback()
            if not error.orig.args or error.orig.args[0] not in (1205, 1213):
                raise
            if attempt == 2:
                raise HTTPException(409, detail="人员配置正在并发更新，请稍后重试") from None
        except HTTPException:
            db.rollback()
            raise
    return member_response(db, version_id, actor)


@router.get("/versions/{version_id}/documents")
def get_documents(
    version_id: VersionId,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    version_id = normalize_version_id(version_id, allow_legacy=True)
    settings = document_settings(db, version_id)
    return {"document_ids": settings.document_ids if settings else [], "can_edit": can_edit_members(actor)}


@router.put("/versions/{version_id}/documents")
def put_documents(
    version_id: VersionId,
    body: DocumentsUpdate,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    if not can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能配置版本文档")
    version_id = normalize_version_id(version_id)
    if len(set(body.document_ids)) != len(body.document_ids):
        raise HTTPException(400, detail="不能重复选择同一需求文档")
    try:
        settings = editable_settings(db, version_id, actor, preserve_documents=False)
        members = stored_member_configuration(db, version_id)
        settings.document_ids = list(body.document_ids)
        if members is not None:
            settings.members = list(members.members)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="版本配置发生冲突，请刷新后重试") from None
    return get_documents(version_id, db, actor)
