"""Authenticated API for the local USP feature catalog."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.usp_release_workbench import UspReleaseSourceItem
from app.modules.admin.api.usp import can_edit_members
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.services import usp_feature_catalog as store


router = APIRouter(prefix="/usp/features", tags=["usp-features"])
FeatureId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9-]{1,64}$")]
VersionId = Annotated[str, StringConstraints(pattern=r"^\d{1,6}\.\d{1,6}\.\d{1,6}$")]


class FeatureFields(BaseModel):
    platform: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    scope: str = Field(default="", max_length=2000)
    implementation_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] | None = None


class NewFeature(FeatureFields):
    feature_id: FeatureId
    implementation_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class NewChange(BaseModel):
    version_id: VersionId
    feature_id: FeatureId
    related_feature_ids: list[FeatureId] = Field(default_factory=list, max_length=20)
    change_type: Literal["新增", "补全", "增强", "修复", "回归修复", "依赖变化", "功能变更"]
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    review_note: str = Field(default="", max_length=2000)
    source_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=30)


class Review(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


def require_editor(actor: dict = Depends(require_usp_access)):
    if not can_edit_members(actor):
        raise HTTPException(403, "需要智库编辑或管理员权限才能维护功能目录")
    if not store.available():
        raise HTTPException(503, "本地功能目录尚未初始化")
    return actor


def source_query(version_id):
    return select(UspReleaseSourceItem).where(
        UspReleaseSourceItem.product == "usp", UspReleaseSourceItem.version_id == version_id,
    )


@router.get("")
def list_features(actor: dict = Depends(require_usp_access)):
    if not store.available():
        return {"items": [], "can_edit": False, "local_pilot": False}
    items = [item for item in store.catalog() if item.get("implementation_evidence")]
    can_edit = can_edit_members(actor)
    if not can_edit:
        for feature in items:
            feature["changes"] = [change for change in feature["changes"] if change["confirmed"]]
    return {"items": items, "can_edit": can_edit, "local_pilot": True}


@router.get("/sources")
def list_sources(version_id: VersionId, db: Session = Depends(get_db), _actor: dict = Depends(require_editor)):
    return {"items": [
        {"id": item.id, "type": item.source_type, "number": item.source_id,
         "title": item.source_title, "status": item.source_status}
        for item in db.scalars(source_query(version_id).order_by(UspReleaseSourceItem.id))
    ]}


@router.post("", status_code=201)
def create_feature(body: NewFeature, _actor: dict = Depends(require_editor)):
    store.save_feature(body.feature_id, body.model_dump(exclude={"feature_id"}), create=True)
    return {"feature_id": body.feature_id}


@router.patch("/{feature_id}")
def edit_feature(feature_id: FeatureId, body: FeatureFields, _actor: dict = Depends(require_editor)):
    store.save_feature(feature_id, body.model_dump(), create=False)
    return {"feature_id": feature_id}


@router.post("/changes", status_code=201)
def create_change(body: NewChange, db: Session = Depends(get_db), _actor: dict = Depends(require_editor)):
    rows = list(db.scalars(source_query(body.version_id).where(UspReleaseSourceItem.id.in_(body.source_ids))))
    if len(rows) != len(set(body.source_ids)):
        raise HTTPException(422, "来源工单须属于所选 USP 版本")
    sources = list(dict.fromkeys((row.source_type, row.source_id, row.source_status, row.source_file) for row in rows))
    if len({source[:2] for source in sources}) != len(sources):
        raise HTTPException(422, "同一来源工单存在冲突记录，请先核对归档")
    change_id = uuid4().hex
    store.add_change({**body.model_dump(), "change_id": change_id}, sources)
    return {"change_id": change_id}


@router.post("/changes/{change_id}/review")
def review_change(change_id: str, body: Review, actor: dict = Depends(require_editor)):
    store.review_change(change_id, body.decision, str(actor["id"]), body.note)
    return {"change_id": change_id}
