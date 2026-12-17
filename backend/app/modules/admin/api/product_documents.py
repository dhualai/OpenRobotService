from contextlib import contextmanager
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.db import get_db
from app.modules.admin.api import ors, usp
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.services import product_documents as documents


router = APIRouter(prefix="/{product}/versions/{version_id}/managed-documents", tags=["product-documents"], dependencies=[Depends(require_usp_access)])
Product = Literal["usp", "ors"]


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["technical", "test", "bug"]
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(max_length=65536)
    source_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @field_validator("kind")
    @classmethod
    def normalize_kind(cls, value):
        return "test" if value == "bug" else value

    @field_validator("title")
    @classmethod
    def nonempty_title(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("文档标题不能为空")
        return value


class TopologyReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["requirement", "module"]
    id: str = Field(min_length=1, max_length=200)

    @field_validator("id")
    @classmethod
    def valid_id(cls, value):
        if not value.strip() or value != value.strip() or any(ord(character) < 32 or ord(character) == 127 for character in value):
            raise ValueError("无效的拓扑文档 ID")
        return value


class TopologyLinksInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["technical", "test"]
    items: list[TopologyReference] = Field(max_length=200)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


def resolve(db, product, version_id):
    return ors.version_row(db, version_id) if product == "ors" else usp.release_settings(db, version_id)


def require_editor(actor):
    if not usp.can_edit_members(actor):
        raise HTTPException(403, detail="需要智库编辑或管理员权限才能维护版本文档及生成 AI 草稿")


@contextmanager
def transaction(db):
    try:
        yield
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, detail="文档保存冲突，请刷新比较后重试") from None
    except Exception:
        db.rollback()
        raise


@router.get("")
def list_documents(product: Product, version_id: usp.VersionId, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    row = resolve(db, product, version_id)
    links = documents.topology_links_of(row)
    return {"items": [documents.document_info(row, item) for item in documents.documents_of(row)], "can_edit": usp.can_edit_members(actor), "topology_links": links, "topology_revisions": {kind: documents.topology_revision(items) for kind, items in links.items()}}


@router.post("")
def create_document(product: Product, version_id: usp.VersionId, body: DocumentInput, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    require_editor(actor)
    with transaction(db):
        return documents.save_document(db, resolve(db, product, version_id), actor, body)


@router.put("/topology-links")
def update_topology_links(product: Product, version_id: usp.VersionId, body: TopologyLinksInput, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    require_editor(actor)
    with transaction(db):
        return documents.save_topology_links(db, resolve(db, product, version_id), actor, body)


@router.put("/{document_id}")
def update_document(product: Product, version_id: usp.VersionId, document_id: str, body: DocumentInput, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    require_editor(actor)
    with transaction(db):
        return documents.save_document(db, resolve(db, product, version_id), actor, body, document_id)


@router.post("/import")
async def import_document(product: Product, version_id: usp.VersionId, request: Request, file: UploadFile = File(...), db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    require_editor(actor)
    with transaction(db):
        return await documents.import_document(db, resolve(db, product, version_id), actor, file, request.headers.get("Authorization", ""))


@router.post("/summary")
async def summarize_document(product: Product, version_id: usp.VersionId, body: DocumentInput, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    require_editor(actor)
    resolve(db, product, version_id)
    return await documents.summarize(product, version_id, body)


@router.get("/sources/{source_id}")
async def download_source(product: Product, version_id: usp.VersionId, source_id: str, db: Session = Depends(get_db), actor: dict = Depends(require_usp_access)):
    source = documents.source_for(resolve(db, product, version_id), source_id)
    content = await run_in_threadpool(documents.original_bytes, source)
    return Response(content, media_type="application/octet-stream", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(source['filename'], safe='')}", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
