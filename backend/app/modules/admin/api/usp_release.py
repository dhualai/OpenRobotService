"""USP Release 工作台接口。

查看权限与 USP 产品一致（require_usp_access）；编辑与 AI 生成还需智库编辑/管理员权限。
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.models.usp_version import UspVersion
from app.models.usp_release_workbench import (
    UspReleaseDocument,
    UspReleaseItem,
    UspReleaseSourceItem,
)
from app.modules.admin.api.auth import has_permission_code
from app.modules.admin.api.usp_scope import require_usp_access
from app.services.permission_service import PERM_KB_ADMIN, PERM_KB_WRITE


router = APIRouter(prefix="/usp-release", tags=["usp-release"], dependencies=[Depends(require_usp_access)])
VersionId = Annotated[str, Path(min_length=1, max_length=100)]
SourceItemId = Annotated[int, Path(ge=1)]


class ReleaseContentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str | None = Field(default=None, max_length=131072)
    tip: str | None = Field(default=None, max_length=10000)


class SourceItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fixed_version: str | None = Field(default=None, max_length=100)
    found_version: str | None = Field(default=None, max_length=100)
    introduced_version: str | None = Field(default=None, max_length=100)
    affected_versions: str | None = Field(default=None, max_length=255)
    introduced_confidence: str | None = Field(default=None, max_length=32)
    introduced_evidence: str | None = Field(default=None, max_length=4000)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _natural_key(version: str):
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError:
        return (0,)


def _hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _document_dict(document: UspReleaseDocument | None) -> dict[str, Any] | None:
    if document is None:
        return None
    return {
        "version_id": document.version_id,
        "content": document.content,
        "tip": document.tip or "",
        "revision": document.revision,
        "source": document.source,
        "updated_by": document.updated_by,
        "updated_at": document.updated_at,
    }


def _source_dict(source: UspReleaseSourceItem, section: str | None = None) -> dict[str, Any]:
    return {
        "id": source.id,
        "product": source.product,
        "source_system": source.source_system,
        "version_id": source.version_id,
        "release_date": source.release_date,
        "source_type": source.source_type,
        "source_id": source.source_id,
        "source_title": source.source_title,
        "source_status": source.source_status,
        "severity": source.severity,
        "raw_module_label": source.raw_module_label,
        "module": source.module,
        "platform_code": source.platform_code,
        "platform_name": source.platform_name,
        "modifiers": source.modifiers,
        "db_adapter": source.db_adapter,
        "deploy_env": source.deploy_env,
        "fixed_version": source.fixed_version,
        "found_version": source.found_version,
        "introduced_version": source.introduced_version,
        "affected_versions": source.affected_versions,
        "introduced_confidence": source.introduced_confidence,
        "introduced_evidence": source.introduced_evidence,
        "raw_line": source.raw_line,
        "source_section": source.source_section,
        "section": section or source.source_section,
        "source_file": source.source_file,
    }


def _release_item_dict(item: UspReleaseItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "version_id": item.version_id,
        "release_date": item.release_date,
        "section": item.section,
        "title": item.title,
        "summary": item.summary,
        "platform_code": item.platform_code,
        "platform_name": item.platform_name,
        "module": item.module,
        "source_type": item.source_type,
        "source_id": item.source_id,
        "change_type": item.change_type,
        "review_status": item.review_status,
    }


def can_edit_release(actor: dict[str, Any]) -> bool:
    if set(actor.get("permissions") or []) & {"admin", "*"}:
        return True
    return has_permission_code(actor, PERM_KB_WRITE) or has_permission_code(actor, PERM_KB_ADMIN)


def require_release_editor(actor: dict[str, Any]) -> None:
    if not can_edit_release(actor):
        raise HTTPException(403, detail="需要编辑权限才能修改 USP Release")


def _actor_name(actor: dict[str, Any]) -> str:
    return str(actor.get("name") or actor.get("username") or actor.get("id") or "")


def _require_version(db: Session, version_id: str) -> list[UspReleaseSourceItem]:
    sources = list(db.scalars(
        select(UspReleaseSourceItem)
        .where(UspReleaseSourceItem.product == "usp", UspReleaseSourceItem.version_id == version_id)
        .order_by(UspReleaseSourceItem.id)
    ))
    document = db.get(UspReleaseDocument, version_id)
    if not sources and document is None:
        raise HTTPException(404, detail="版本不存在或尚未导入来源数据")
    return sources


# 截止此版本使用历史归档。之后仅接受 USP 产品页确认发布的正文。
ARCHIVE_END = (2, 11, 3)


def _is_archived(version_id: str) -> bool:
    parts = _natural_key(version_id.lstrip("vV"))
    return len(parts) == 3 and parts <= ARCHIVE_END


@router.get("/overview")
def release_overview(db: Session = Depends(get_db)):
    records = {}
    for version, content in db.execute(select(UspReleaseDocument.version_id, UspReleaseDocument.content)):
        if not version.startswith(("v", "V")) and _is_archived(version) and content and content.strip():
            records[version] = {"version_id": version, "content": content, "release_date": ""}

    meta = UspVersion.version_meta
    state = meta["release_state"]
    published = state["published_at"].as_string()
    rows = db.execute(select(
        UspVersion.version_id, state["content"].as_string(), published,
    ).where(
        state["source"].as_string() == "usp_editor", published.is_not(None),
        state["sync_pending"].as_boolean().is_not(True),
        meta["schedule_superseded"].as_boolean().is_not(True),
    ))
    for version, content, date in rows:
        version = version.lstrip("vV")
        if len(_natural_key(version)) == 3 and date and content and content.strip():
            records[version] = {"version_id": version, "content": content, "release_date": date[:10]}
    return {"items": [records[key] for key in sorted(records, key=_natural_key)]}


@router.get("/versions")
def list_versions(
    db: Session = Depends(get_db),
    actor: dict = Depends(require_usp_access),
):
    sources = list(db.scalars(
        select(UspReleaseSourceItem).where(UspReleaseSourceItem.product == "usp").order_by(UspReleaseSourceItem.id)
    ))
    documents = {doc.version_id for doc in db.scalars(select(UspReleaseDocument))}
    grouped: dict[str, dict[str, Any]] = {}
    for source in sources:
        entry = grouped.setdefault(source.version_id, {
            "version_id": source.version_id,
            "release_date": source.release_date,
            "counts": {"total": 0, "requirement": 0, "bug": 0},
            "platforms": Counter(),
        })
        entry["release_date"] = entry["release_date"] or source.release_date
        entry["counts"]["total"] += 1
        if source.source_type == "requirement":
            entry["counts"]["requirement"] += 1
        elif source.source_type == "bug":
            entry["counts"]["bug"] += 1
        entry["platforms"][source.platform_name] += 1
    items = []
    for version_id, entry in grouped.items():
        items.append({
            "version_id": version_id,
            "release_date": entry["release_date"],
            "counts": entry["counts"],
            "platforms": dict(entry["platforms"]),
            "generated": version_id in documents,
        })
    items.sort(key=lambda row: (row["release_date"] or "", _natural_key(row["version_id"])))
    return {"items": items, "can_edit": can_edit_release(actor)}


@router.get("/versions/{version_id}")
def get_version(
    version_id: VersionId,
    db: Session = Depends(get_db),
    actor: dict = Depends(require_usp_access),
):
    sources = _require_version(db, version_id)
    release_items = list(db.scalars(
        select(UspReleaseItem)
        .where(UspReleaseItem.version_id == version_id)
        .order_by(UspReleaseItem.id)
    ))
    section_by_source = {
        (item.source_type, item.source_id): item.section for item in release_items
    }
    document = db.get(UspReleaseDocument, version_id)
    can_edit = can_edit_release(actor)
    can_view_sources = can_edit
    summary = {
        "counts": {
            "total": len(sources),
            "requirement": sum(1 for source in sources if source.source_type == "requirement"),
            "bug": sum(1 for source in sources if source.source_type == "bug"),
        },
        "platforms": dict(Counter(source.platform_name for source in sources)),
    }
    return {
        "version_id": version_id,
        "release_date": sources[0].release_date if sources else "",
        "summary": summary,
        "sources": [
            _source_dict(source, section_by_source.get((source.source_type, source.source_id)))
            for source in sources
        ] if can_view_sources else [],
        "items": [_release_item_dict(item) for item in release_items],
        "document": _document_dict(document),
        "can_edit": can_edit and not _is_archived(version_id),
        "can_view_sources": can_view_sources,
    }


@router.put("/versions/{version_id}/content")
def save_content(
    version_id: VersionId,
    body: ReleaseContentUpdate,
    db: Session = Depends(get_db),
    actor: dict = Depends(require_usp_access),
):
    require_release_editor(actor)
    sources = _require_version(db, version_id)
    # 全景直接读取历史归档。修订走产品页的草稿与发布流程，不能改写原件。
    if _is_archived(version_id):
        raise HTTPException(409, detail="历史 Release 已归档，请在 USP 产品页编辑草稿并确认发布")
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(422, detail="没有需要保存的内容")
    if "content" in updates and not (updates["content"] or "").strip():
        raise HTTPException(422, detail="Release 内容不能为空")
    document = db.get(UspReleaseDocument, version_id)
    now = _now()
    if document is None:
        content = (updates.get("content") or "").strip()
        document = UspReleaseDocument(
            version_id=version_id,
            content=content,
            tip=updates.get("tip"),
            revision=_hash(content),
            source="manual",
            updated_by=_actor_name(actor),
            updated_at=now,
        )
        db.add(document)
    else:
        if "content" in updates:
            document.content = updates["content"].strip()
            document.revision = _hash(document.content)
        if "tip" in updates:
            document.tip = updates["tip"]
        document.source = "manual"
        document.updated_by = _actor_name(actor)
        document.updated_at = now
    db.commit()
    db.refresh(document)
    return {
        "version_id": version_id,
        "document": _document_dict(document),
        "can_edit": can_edit_release(actor),
        "source_count": len(sources),
    }


@router.patch("/source-items/{item_id}")
def update_source_item(
    item_id: SourceItemId,
    body: SourceItemUpdate,
    db: Session = Depends(get_db),
    actor: dict = Depends(require_usp_access),
):
    require_release_editor(actor)
    item = db.get(UspReleaseSourceItem, item_id)
    if item is None:
        raise HTTPException(404, detail="来源工单不存在")
    updates = body.model_dump(exclude_unset=True)
    for key, value in updates.items():
        if value is not None:
            setattr(item, key, value.strip() if isinstance(value, str) else value)
    db.commit()
    db.refresh(item)
    return _source_dict(item)
