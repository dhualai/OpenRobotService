"""Read-only body projection for the USP Release generator."""
from __future__ import annotations

from secrets import compare_digest
from time import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import JSON, select, text
from sqlalchemy.orm import Session

from app.api.v1.auth import require_user
from app.api.v1.catalog import crypto
from app.infra.db import get_db
from app.infra.models import (
    Document, Module, ModuleVersion, ProductRelease, ReleaseCover,
    Requirement, RequirementDoc, RequirementFeatureLink,
)
from app.policy import Principal, can_browse_module, can_read_requirements, can_view_product
from app.services.topology import module_view
from app.settings import get_settings

router = APIRouter()


class Reference(BaseModel):
    kind: Literal["module", "requirement"]
    id: str = Field(min_length=1, max_length=80)
    version: str = Field(max_length=32)
    revision: str = Field(min_length=1, max_length=64)


class Batch(BaseModel):
    release: str = Field(min_length=1, max_length=100)
    documents: list[Reference] = Field(min_length=1, max_length=25)


def _internal_scope(db, release, request):
    secret = get_settings().usp_release_internal_token
    supplied = request.headers.get("X-Release-Service", "")
    if not secret or not secret.get_secret_value().strip() or not compare_digest(
        supplied.encode(), secret.get_secret_value().encode()
    ):
        raise HTTPException(403)
    if release.lower().startswith("ors:"):
        raise HTTPException(403)
    row = db.execute(text("""
        SELECT document_ids, version_meta FROM usp_version_settings WHERE version_id=:release
    """).columns(document_ids=JSON, version_meta=JSON), {"release": release}).first()
    meta = (row.version_meta or {}) if row else {}
    job = meta.get("release_generation") or {}
    if (job.get("status") != "running" or not job.get("token") or (job.get("lease_until") or 0) <= time()
            or not compare_digest(request.headers.get("X-Release-Job", "").encode(), job["token"].encode())):
        raise HTTPException(403)
    reqs = set(row.document_ids or ())
    modules = set()
    for link in (meta.get("topology_document_links") or {}).get("technical", []):
        if link.get("type") == "requirement":
            reqs.add(link["id"])
        elif link.get("type") == "module":
            modules.add(link["id"])
    if reqs:
        modules.update(db.scalars(select(RequirementFeatureLink.feature_id).join(
            Requirement, Requirement.id == RequirementFeatureLink.requirement_id
        ).where(RequirementFeatureLink.product == "usp", Requirement.product == "usp",
                Requirement.status == "done", Requirement.id.in_(reqs))))
    version = release.removeprefix("v")
    pins = {}
    for mid, ver in db.execute(select(ReleaseCover.module_id, ReleaseCover.module_version).join(
        ProductRelease, ProductRelease.id == ReleaseCover.release_id
    ).where(ProductRelease.product == "usp", ProductRelease.semver.in_([version, "v" + version]))):
        if pins.setdefault(mid, ver) != ver:
            pins[mid] = None
    return reqs, modules, pins


def _read(db, batch, response, *, principal=None, scope=None):
    response.headers["Cache-Control"] = "no-store"
    cipher = crypto()
    pages = []
    for ref in batch.documents:
        if ref.kind == "requirement":
            if ref.version or (scope is not None and ref.id not in scope[0]):
                continue
            if principal is not None and not can_read_requirements(principal):
                continue
            row = db.execute(select(Requirement.title, RequirementDoc.body_blob).join(
                RequirementDoc, RequirementDoc.requirement_id == Requirement.id
            ).where(Requirement.product == "usp", Requirement.id == ref.id,
                    Requirement.status == "done", RequirementDoc.content_hash == ref.revision)).first()
            if not row:
                continue
            title, blob = row
            aad = f"requirement:{ref.id}"
        else:
            row = db.execute(select(Module, ModuleVersion.admin_protected, Document.body_blob).join(
                ModuleVersion, (ModuleVersion.module_id == Module.id) & (ModuleVersion.product == Module.product)
            ).join(Document, (Document.module_id == Module.id) & (Document.product == Module.product)
                   & (Document.version == ModuleVersion.semver)).where(
                Module.product == "usp", Module.id == ref.id, Module.kind == "feature",
                ModuleVersion.lifecycle_band == "done", ModuleVersion.semver == ref.version,
                Document.content_hash == ref.revision,
            )).first()
            if not row:
                continue
            module, protected, blob = row
            if principal is not None and not can_browse_module(principal, module_view(module)):
                continue
            if scope is not None:
                _, modules, pins = scope
                if module.encrypted or module.admin_protected or protected:
                    continue
                if ref.id not in modules and ref.id not in pins:
                    continue
                if pins.get(ref.id, module.current_version) != ref.version:
                    continue
            title = cipher.decrypt_text(module.title_blob, aad=f"module.title:usp:{ref.id}") if module.title_blob else ref.id
            aad = f"document:usp:{ref.id}:{ref.version}"
        pages.append({**ref.model_dump(), "title": title, "markdown": cipher.decrypt_text(blob, aad=aad)[:65536]})
    return {"items": pages}


@router.post("/products/usp/release-evidence")
def manual(batch: Batch, response: Response, principal: Principal = Depends(require_user), db: Session = Depends(get_db)):
    if not can_view_product(principal, "usp"):
        raise HTTPException(403)
    return _read(db, batch, response, principal=principal)


@router.post("/internal/usp-release", include_in_schema=False)
def automatic(batch: Batch, request: Request, response: Response, db: Session = Depends(get_db)):
    return _read(db, batch, response, scope=_internal_scope(db, batch.release, request))
