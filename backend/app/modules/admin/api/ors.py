from contextlib import contextmanager
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.identity import UserDB
from app.models.ors_version import OrsVersion
from app.modules.admin.api import kb_browse, usp
from app.modules.admin.api.kb_scope import KB_DEPT_ID
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.services import usp_release_ai, usp_release_content
from app.modules.admin.services.product_versions import display_version_id, ors_version_key
from app.modules.admin.services.usp_version_schedule import local_time, utcnow


router = APIRouter(prefix="/ors", tags=["ors-product"], dependencies=[Depends(require_usp_access)])


def version_rows(db, *, lock=False):
    query = select(OrsVersion).order_by(OrsVersion.version_id)
    return list(db.scalars(query.with_for_update() if lock else query))


def version_row(db, version_id, *, lock=False):
    query = select(OrsVersion).where(func.lower(OrsVersion.version_id) == ors_version_key(version_id).lower())
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise HTTPException(404, detail="ORS 版本不存在或已改号，请刷新后重试")
    return row


def version_conflicts(rows, version_id, *, owner=None):
    identity = version_id.casefold()
    return any(row is not owner and identity in {display_version_id(row.version_id).casefold(), *(previous.casefold() for previous in (row.version_meta or {}).get("previous_ids", []))} for row in rows)


@contextmanager
def configuration_transaction(db):
    try:
        yield
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="ORS 版本配置发生冲突，请刷新后重试") from None
    except Exception:
        db.rollback()
        raise


def updated_by(actor):
    return actor.get("id") or actor["username"]


def mark_configured(row, actor):
    row.updated_by = updated_by(actor)
    row.version_meta = {**(row.version_meta or {}), "configuration_locked": True}


@router.get("/versions")
def get_versions(db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    rows = version_rows(db)
    current = next((display_version_id(row.version_id) for row in rows if (row.version_meta or {}).get("is_current")), None)
    items = []
    for row in rows:
        meta = row.version_meta or {}
        version_id = display_version_id(row.version_id)
        items.append({"version_id": version_id, "status": "当前" if version_id == current else "历史" if meta.get("was_current") else "计划中", "release": meta.get("release"), "created_at": meta.get("created_at", "")})
    items.sort(key=lambda item: (item["created_at"], item["version_id"]), reverse=True)
    return {"items": items, "current_version_id": current, "can_edit": usp.can_edit_members(actor)}


@router.post("/versions")
def create_version(body: usp.VersionCreate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    key = ors_version_key(body.version_id)
    with configuration_transaction(db):
        rows = version_rows(db, lock=True)
        if version_conflicts(rows, body.version_id):
            raise HTTPException(409, detail="ORS 版本号已存在或已归属其他版本")
        is_current = not rows
        db.add(OrsVersion(version_id=key, members=[], members_configured=False, document_ids=[], updated_by=updated_by(actor), version_meta={"product": "ors", "origin": "manual", "created_at": local_time(utcnow()).isoformat(), "is_current": is_current, "was_current": is_current}))
    return {**get_versions(db, actor), "version_id": body.version_id}


@router.patch("/versions/{version_id}")
def rename_version(version_id: usp.VersionId, body: usp.VersionCreate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    key = ors_version_key(body.version_id)
    if body.version_id.casefold() == version_id.casefold():
        raise HTTPException(400, detail="新版本号与原版本号相同")
    with configuration_transaction(db):
        rows = version_rows(db, lock=True)
        row = version_row(db, version_id, lock=True)
        if version_conflicts(rows, body.version_id, owner=row):
            raise HTTPException(409, detail="目标 ORS 版本已存在或已归属其他版本")
        previous_id = display_version_id(row.version_id)
        row.version_id = key
        row.version_meta = {**(row.version_meta or {}), "previous_ids": [previous for previous in dict.fromkeys([*(row.version_meta or {}).get("previous_ids", []), previous_id]) if previous.casefold() != body.version_id.casefold()]}
        mark_configured(row, actor)
    return {**get_versions(db, actor), "version_id": body.version_id}


@router.put("/versions/{version_id}/current")
def set_current_version(version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    with configuration_transaction(db):
        rows = version_rows(db, lock=True)
        target = version_row(db, version_id, lock=True)
        for row in rows:
            row.version_meta = {**(row.version_meta or {}), "is_current": row is target, "was_current": bool((row.version_meta or {}).get("was_current") or row is target)}
            row.updated_by = updated_by(actor)
    return {**get_versions(db, actor), "version_id": display_version_id(target.version_id)}


@router.get("/member-options")
def member_options(db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    return usp.member_options(db, actor)


@router.get("/versions/{version_id}/members")
def get_members(version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    row = version_row(db, version_id)
    return usp.member_response(db, row.version_id, actor)


@router.put("/versions/{version_id}/members")
def put_members(version_id: usp.VersionId, body: usp.MembersUpdate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    if len({(member.role, member.user_id) for member in body.items}) != len(body.items):
        raise HTTPException(400, detail="同一角色不能重复选择同一人员")
    with configuration_transaction(db):
        row = version_row(db, version_id, lock=True)
        user_ids = {member.user_id for member in body.items}
        allowed = set(db.scalars(select(UserDB.id).where(UserDB.id.in_(user_ids), UserDB.department_id == KB_DEPT_ID, UserDB.status == "active").with_for_update())) if user_ids else set()
        if allowed != user_ids:
            raise HTTPException(400, detail="仅可选择智能规划研究院在职人员，请刷新人员列表")
        row.members = [{"role": member.role, "user_id": member.user_id, "updated_by": updated_by(actor)} for member in body.items]
        row.members_configured = True
        mark_configured(row, actor)
    return get_members(version_id, db, actor)


@router.get("/versions/{version_id}/documents")
def get_documents(version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    row = version_row(db, version_id)
    return {"document_ids": row.document_ids or [], "can_edit": usp.can_edit_members(actor)}


@router.put("/versions/{version_id}/documents")
def put_documents(version_id: usp.VersionId, body: usp.DocumentsUpdate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    if len(set(body.document_ids)) != len(body.document_ids):
        raise HTTPException(400, detail="不能重复选择同一需求文档")
    with configuration_transaction(db):
        row = version_row(db, version_id, lock=True)
        row.document_ids = list(body.document_ids)
        mark_configured(row, actor)
    return get_documents(version_id, db, actor)


@router.get("/versions/{version_id}/release")
def get_release(version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    return usp.release_response(db, version_row(db, version_id), actor)


@router.get("/versions/{version_id}/release-task")
def get_release_task(version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    from app.modules.admin.services.ors_release_task import release_task_state

    return release_task_state(db, version_row(db, version_id), can_edit=usp.can_edit_members(actor), actor=actor)


@router.post("/versions/{version_id}/release-task")
def trigger_release_task(
    version_id: usp.VersionId, body: usp.ReleaseTaskCreate | None = None,
    db: Session = Depends(get_db), actor: dict = Depends(require_usp_access),
):
    from app.modules.admin.services.ors_release_task import ensure_release, release_task_state

    if not usp.can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能触发 ORS 版本单")
    try:
        row = version_row(db, version_id, lock=True)
        state = release_task_state(db, row, can_edit=True, actor=actor)
        if state["task"] is not None:
            return state
        if not state["can_generate"]:
            raise HTTPException(409, detail=state["message"])
        ticket = ensure_release(db, row, step_id=body.step_id if body else None, actor=actor)
        if ticket is None:
            raise HTTPException(409, detail="版本单配置已变更，请刷新后重试")
        db.commit()
        return release_task_state(db, version_row(db, version_id), can_edit=True, actor=actor)
    except IntegrityError:
        db.rollback()
        state = release_task_state(db, version_row(db, version_id), can_edit=True, actor=actor)
        if state["task"] is not None:
            return state
        raise HTTPException(409, detail="版本单配置发生并发变更，请刷新后重试") from None
    except ValueError as error:
        db.rollback()
        raise HTTPException(409, detail=str(error)) from None


@router.put("/versions/{version_id}/release")
def put_release(version_id: usp.VersionId, body: usp.ReleaseUpdate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    row = version_row(db, version_id)
    usp_release_content.save_release(db, row, kb_browse.KB_ROOT, actor, body.content, body.tip, body.revision, source="ors")
    return usp.release_response(db, row, actor)


@router.get("/versions/{version_id}/release/history")
def get_release_history(version_id: usp.VersionId, before: Annotated[str | None, Query(max_length=64)] = None, limit: Annotated[int, Query(ge=1, le=100)] = 20, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    return usp_release_content.release_history(db, version_row(db, version_id), kb_browse.KB_ROOT, before=before, limit=limit)


@router.get("/release-work-orders")
def release_work_orders(query: Annotated[str, Query(max_length=100)] = "", db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    return usp_release_ai.work_order_options(db, actor, query)


@router.post("/versions/{version_id}/release-draft")
async def release_draft(version_id: usp.VersionId, body: usp.ReleaseDraftRequest, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    usp.require_release_editor(actor)
    row = version_row(db, version_id)
    return await usp_release_ai.generate_release_draft(db, actor, display_version_id(row.version_id), body.task_ids, product="ors")


@router.get("/knowledge-release")
def get_knowledge_release(path: Annotated[str, Query(min_length=1, max_length=1024)], db: Session = Depends(get_db), actor: dict = Depends(require_usp_access), kb_actor: dict = Depends(kb_browse.require_kb_department)):
    row = usp.settings_for_release_path(db, path, product="ors")
    return usp.release_response(db, row, actor) if row else None


@router.put("/knowledge-release")
def put_knowledge_release(body: usp.KnowledgeReleaseUpdate, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access), kb_actor: dict = Depends(kb_browse.require_kb_department)):
    usp.require_release_editor(actor)
    row = usp.settings_for_release_path(db, body.path, product="ors")
    if row is None:
        raise HTTPException(404, detail="文档尚未关联 ORS 版本，不能从此接口修改")
    current = usp_release_content.read_release(db, row, kb_browse.KB_ROOT)
    usp_release_content.save_release(db, row, kb_browse.KB_ROOT, actor, body.content, current["tip"], body.revision, source="knowledge_base")
    return usp.release_response(db, row, actor)
