from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.identity import UserDB
from app.models.usp_version import UspVersionMember, UspVersionSettings
from app.modules.admin.api.auth import get_current_active_user_from_token, has_permission_code
from app.modules.admin.api.kb_scope import KB_DEPT_ID
from app.services.permission_service import PERM_KB_ADMIN, PERM_KB_WRITE


router = APIRouter(prefix="/usp", tags=["usp-product"])
VersionId = Annotated[str, Path(min_length=1, max_length=100)]
MemberRole = Literal["负责人", "产品经理", "研发", "测试"]


class MemberBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: MemberRole
    user_id: str = Field(min_length=1, max_length=64)


class MembersUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[MemberBinding] = Field(max_length=200)


class DocumentsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_ids: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(max_length=200)


def can_edit_members(actor: dict[str, Any]) -> bool:
    if set(actor.get("permissions") or []) & {"admin", "*"}:
        return True
    return has_permission_code(actor, PERM_KB_WRITE) or has_permission_code(actor, PERM_KB_ADMIN)


def editable_settings(db: Session, version_id: str, actor: dict[str, Any]) -> UspVersionSettings:
    settings = db.scalar(select(UspVersionSettings).where(UspVersionSettings.version_id == version_id).with_for_update())
    if settings is None:
        settings = UspVersionSettings(version_id=version_id, document_ids=[], members_configured=False)
        db.add(settings)
    settings.updated_by = actor.get("id") or actor["username"]
    return settings


def member_response(db: Session, version_id: str, actor: dict[str, Any], fallback_version_id: str | None = None) -> dict:
    rows = db.execute(
        select(UspVersionMember, UserDB.name, UserDB.username)
        .outerjoin(UserDB, UserDB.id == UspVersionMember.user_id)
        .where(UspVersionMember.version_id == version_id)
        .order_by(UspVersionMember.role, UspVersionMember.user_id)
    ).all()
    if not rows and fallback_version_id and fallback_version_id != version_id:
        settings = db.get(UspVersionSettings, version_id)
        if settings is None or not settings.members_configured:
            return member_response(db, fallback_version_id, actor)
    return {
        "items": [
            {"role": member.role, "user_id": member.user_id, "name": name or username or member.user_id, "username": username or ""}
            for member, name, username in rows
        ],
        "can_edit": can_edit_members(actor),
    }


@router.get("/member-options")
def member_options(
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    rows = db.execute(
        select(UserDB.id, UserDB.username, UserDB.name)
        .where(UserDB.department_id == KB_DEPT_ID, UserDB.status == "active")
        .order_by(UserDB.name, UserDB.username)
    ).all()
    return {
        "department_id": KB_DEPT_ID,
        "department_name": "智能规划研究院",
        "items": [{"id": row.id, "username": row.username, "name": row.name or row.username} for row in rows],
    }


@router.get("/versions/{version_id}/members")
def get_members(
    version_id: VersionId,
    fallback_version_id: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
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
    bindings = {(member.role, member.user_id) for member in body.items}
    if len(bindings) != len(body.items):
        raise HTTPException(400, detail="同一角色不能重复选择同一人员")
    user_ids = {member.user_id for member in body.items}
    if user_ids:
        allowed_ids = set(db.scalars(
            select(UserDB.id)
            .where(UserDB.id.in_(user_ids), UserDB.department_id == KB_DEPT_ID, UserDB.status == "active")
            .with_for_update()
        ))
        if allowed_ids != user_ids:
            raise HTTPException(400, detail="仅可选择智能规划研究院在职人员，请刷新人员列表")
    try:
        editable_settings(db, version_id, actor).members_configured = True
        db.execute(delete(UspVersionMember).where(UspVersionMember.version_id == version_id))
        db.add_all([
            UspVersionMember(version_id=version_id, role=member.role, user_id=member.user_id, updated_by=actor.get("id") or actor["username"])
            for member in body.items
        ])
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="人员配置发生冲突，请刷新后重试") from None
    return member_response(db, version_id, actor)


@router.get("/versions/{version_id}/documents")
def get_documents(
    version_id: VersionId,
    db: Session = Depends(get_db),
    actor: dict = Depends(get_current_active_user_from_token),
):
    settings = db.get(UspVersionSettings, version_id)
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
    if len(set(body.document_ids)) != len(body.document_ids):
        raise HTTPException(400, detail="不能重复选择同一需求文档")
    try:
        editable_settings(db, version_id, actor).document_ids = list(body.document_ids)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="版本配置发生冲突，请刷新后重试") from None
    return get_documents(version_id, db, actor)
