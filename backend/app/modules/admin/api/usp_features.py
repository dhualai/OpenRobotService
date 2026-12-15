"""Authenticated API for the USP feature catalog."""

from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.modules.admin.api.usp import can_edit_members
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.services import usp_feature_catalog as store


router = APIRouter(prefix="/usp/features", tags=["usp-features"])
FeatureId = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9-]{1,64}$")]
VersionId = Annotated[str, StringConstraints(pattern=r"^\d{1,6}\.\d{1,6}\.\d{1,6}$")]
ChangeType = Literal["新增", "补全", "增强", "修复", "回归修复", "依赖变化", "功能变更"]
CandidateId = Annotated[int, Path(ge=1)]


class FeatureFields(BaseModel):
    platform: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    scope: str = Field(default="", max_length=2000)
    implementation_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] | None = None
    first_release_version: Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)] | None = None


class NewFeature(FeatureFields):
    feature_id: FeatureId
    implementation_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class NewChange(BaseModel):
    version_id: VersionId
    feature_id: FeatureId
    related_feature_ids: list[FeatureId] = Field(default_factory=list, max_length=20)
    change_type: ChangeType
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    review_note: str = Field(default="", max_length=2000)
    source_ids: list[Annotated[str, StringConstraints(min_length=3, max_length=150)]] = Field(min_length=1, max_length=30)


class Review(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class CandidateSync(BaseModel):
    version_id: VersionId


class CandidateAssign(BaseModel):
    feature_id: FeatureId
    related_feature_ids: list[FeatureId] = Field(default_factory=list, max_length=20)
    change_type: ChangeType
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    review_note: str = Field(default="", max_length=2000)


class CandidateCreate(BaseModel):
    feature_id: FeatureId
    platform: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    scope: str = Field(default="", max_length=2000)
    implementation_evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    summary: str = Field(default="", max_length=500)
    review_note: str = Field(default="", max_length=2000)
    related_feature_ids: list[FeatureId] = Field(default_factory=list, max_length=20)


class CandidateIgnore(BaseModel):
    reason: str = Field(default="", max_length=500)


def require_editor(actor: dict = Depends(require_usp_access)):
    if not can_edit_members(actor):
        raise HTTPException(403, "需要智库编辑或管理员权限才能维护功能目录")
    return actor


@router.get("")
def list_features(actor: dict = Depends(require_usp_access), db: Session = Depends(get_db)):
    items = [item for item in store.catalog(db) if (item.get("implementation_evidence") or "").strip()]
    can_edit = can_edit_members(actor)
    if not can_edit:
        for feature in items:
            feature["changes"] = [change for change in feature["changes"] if change["confirmed"]]
    return {"items": items, "can_edit": can_edit, "local_pilot": True}


@router.get("/sources")
def list_sources(version_id: VersionId, db: Session = Depends(get_db), _actor: dict = Depends(require_editor)):
    return {"items": [
        {
            "id": store.source_key(row), "type": row["source_type"], "number": str(row["source_id"]),
            "title": row.get("title") or "", "status": row.get("status") or "",
        }
        for row in store.version_work_orders(db, version_id)
    ]}


@router.get("/candidates")
def list_candidates(
    version_id: VersionId | None = Query(default=None),
    db: Session = Depends(get_db), _actor: dict = Depends(require_editor),
):
    return {**store.list_candidates(db, version_id), "can_edit": True}


@router.post("/candidates/sync")
def sync_candidates(body: CandidateSync, db: Session = Depends(get_db), actor: dict = Depends(require_editor)):
    return store.sync_candidates(db, body.version_id, actor, commit=True)


@router.post("/candidates/{candidate_id}/assign")
def assign_candidate(
    candidate_id: CandidateId,
    body: CandidateAssign, db: Session = Depends(get_db), actor: dict = Depends(require_editor),
):
    return store.assign_candidate(db, candidate_id, body.model_dump(), actor)


@router.post("/candidates/{candidate_id}/create")
def create_feature_from_candidate(
    candidate_id: CandidateId,
    body: CandidateCreate, db: Session = Depends(get_db), actor: dict = Depends(require_editor),
):
    return store.create_feature_from_candidate(db, candidate_id, body.model_dump(), actor)


@router.post("/candidates/{candidate_id}/ignore")
def ignore_candidate(
    candidate_id: CandidateId,
    body: CandidateIgnore, db: Session = Depends(get_db), actor: dict = Depends(require_editor),
):
    return store.ignore_candidate(db, candidate_id, body.reason, actor)


@router.post("", status_code=201)
def create_feature(body: NewFeature, db: Session = Depends(get_db), actor: dict = Depends(require_editor)):
    store.save_feature(db, body.feature_id, body.model_dump(exclude={"feature_id"}), create=True, actor=actor)
    return {"feature_id": body.feature_id}


@router.patch("/{feature_id}")
def edit_feature(feature_id: FeatureId, body: FeatureFields, db: Session = Depends(get_db), actor: dict = Depends(require_editor)):
    store.save_feature(db, feature_id, body.model_dump(), create=False, actor=actor)
    return {"feature_id": feature_id}


@router.post("/changes", status_code=201)
def create_change(body: NewChange, db: Session = Depends(get_db), actor: dict = Depends(require_editor)):
    rows = store.version_work_orders(db, body.version_id)
    by_key = {store.source_key(row): row for row in rows}
    if any(source_id not in by_key for source_id in body.source_ids):
        raise HTTPException(422, "来源工单须属于所选 USP 版本")
    sources = [by_key[source_id] for source_id in dict.fromkeys(body.source_ids)]
    change_id = store.add_change(db, {
        "change_id": uuid4().hex,
        "version_id": body.version_id,
        "change_type": body.change_type,
        "summary": body.summary,
        "review_note": body.review_note,
        "feature_id": body.feature_id,
        "related_feature_ids": body.related_feature_ids,
    }, sources, actor)
    return {"change_id": change_id}


@router.post("/changes/{change_id}/review")
def review_change(
    change_id: str, body: Review, db: Session = Depends(get_db), actor: dict = Depends(require_editor),
):
    reviewer = str(actor.get("username") or actor.get("id") or "")
    store.review_change(db, change_id, body.decision, reviewer, body.note)
    return {"change_id": change_id}
