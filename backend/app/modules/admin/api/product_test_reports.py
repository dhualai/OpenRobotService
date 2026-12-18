from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.db import get_db
from app.modules.admin.api import auth, ors, usp
from app.modules.admin.api.usp_scope import require_usp_access
from app.modules.admin.schemas.product_test_reports import ReportManifest
from app.modules.admin.services import product_report_uploads as uploads
from app.modules.admin.services import product_test_reports as reports
from app.modules.admin.services.product_report_auth import fail, limit_upload, machine_actor, require_enabled


router = APIRouter(tags=["product-test-reports"])
BASE = "/{product}/versions/{version_id}/test-reports"


def writer(request: Request, product: str):
    return machine_actor(request, product, "test-reports:write")


async def reader(request: Request, product: str, db: Session = Depends(get_db)):
    require_enabled()
    if product not in {"usp", "ors"}:
        fail(404, "VERSION_NOT_FOUND", "产品不存在")
    if request.headers.get("Authorization", "").startswith("Bearer orsr_"):
        return machine_actor(request, product, "test-reports:read")
    actor = await auth.get_current_active_user_from_token(request)
    return require_usp_access(actor=actor, db=db)


@router.get("/{product}/test-report-versions")
def version_options(request: Request, product: str, db: Session = Depends(get_db)):
    machine_actor(request, product, "versions:read")
    return ors.get_versions(db, {}) if product == "ors" else usp.get_versions(db, {})


@router.post(BASE, openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {"type": "object", "required": ["manifest"], "properties": {"manifest": {"type": "string", "description": "UTF-8 JSON ReportManifest"}, "files": {"type": "array", "items": {"type": "string", "format": "binary"}}}}}}}})
async def upload_report(request: Request, product: str, version_id: str, actor: dict = Depends(writer), db: Session = Depends(get_db)):
    await run_in_threadpool(limit_upload, actor)
    await run_in_threadpool(reports.require_schema, db)
    size = request.headers.get("Content-Length")
    if size and (not size.isdigit() or int(size) > uploads.MAX_TOTAL_BYTES + uploads.MAX_MANIFEST_BYTES + 1024 * 1024):
        fail(413, "PAYLOAD_TOO_LARGE", "请求体超过大小限制")
    if not request.headers.get("Content-Type", "").lower().startswith("multipart/form-data"):
        fail(400, "INVALID_MULTIPART", "必须使用multipart/form-data")
    try:
        async with uploads.report_form(request) as form:
            if len(form.getlist("manifest")) != 1 or set(form.keys()) - {"manifest", "files"}:
                fail(400, "INVALID_MULTIPART", "只接受一个manifest和files附件字段")
            raw = form.get("manifest")
            if not isinstance(raw, str):
                fail(400, "INVALID_MULTIPART", "manifest必须是JSON字符串表单字段")
            if len(raw.encode("utf-8")) > uploads.MAX_MANIFEST_BYTES:
                fail(413, "PAYLOAD_TOO_LARGE", "manifest超过4 MiB")
            try:
                manifest = ReportManifest.model_validate_json(raw)
            except ValidationError as error:
                fail(422, "VALIDATION_ERROR", "报告字段校验失败", [{"path": ".".join(str(part) for part in item["loc"]), "message": item["msg"]} for item in error.errors(include_input=False, include_url=False)])
            files = form.getlist("files")
            if any(not isinstance(file, UploadFile) for file in files):
                fail(400, "INVALID_MULTIPART", "files必须为文件字段")
            contents = await uploads.read_files(manifest, files)
            body, status = await run_in_threadpool(reports.save_report, db, product, version_id, actor, manifest, contents)
            return JSONResponse(body, status_code=status)
    except StarletteHTTPException as error:
        if error.status_code == 400 and not isinstance(error.detail, dict):
            fail(400, "INVALID_MULTIPART", "表单解析失败或字段数量超过限制")
        raise


@router.get(BASE)
def list_reports(product: str, version_id: str, environment: Annotated[str | None, Query(max_length=64)] = None, target_version: Annotated[str | None, Query(max_length=100)] = None, status: Literal["passed", "failed", "error", "incomplete"] | None = None, limit: Annotated[int, Query(ge=1, le=100)] = 20, cursor: Annotated[str | None, Query(max_length=1024)] = None, actor: dict = Depends(reader), db: Session = Depends(get_db)):
    return reports.list_reports(db, product, version_id, environment, target_version, status, limit, cursor)


@router.get(BASE + "/{report_id}")
def report_detail(product: str, version_id: str, report_id: str, actor: dict = Depends(reader), db: Session = Depends(get_db)):
    row, canonical = reports.report_row(db, product, version_id, report_id)
    return reports.public_info(row, canonical, detail=True)


@router.get(BASE + "/{report_id}/artifacts/{artifact_id}")
def download_artifact(product: str, version_id: str, report_id: str, artifact_id: str, actor: dict = Depends(reader), db: Session = Depends(get_db)):
    row, _ = reports.report_row(db, product, version_id, report_id)
    artifact = next((item for item in row.artifacts if item["artifact_id"] == artifact_id), None)
    if artifact is None:
        fail(404, "ARTIFACT_NOT_FOUND", "报告下未找到该附件")
    data = uploads.download(artifact)
    return Response(data, media_type="application/octet-stream", headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(artifact['filename'], safe='')}", "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
