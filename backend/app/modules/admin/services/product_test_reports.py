import base64
import hashlib
import json
import logging
from collections import Counter
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import and_, inspect, or_, select
from sqlalchemy.exc import SQLAlchemyError

from app.models.ors_version import OrsVersion
from app.models.product_test_report import ProductTestReport
from app.models.usp_version import UspVersion, UspVersionMember
from app.modules.admin.services import product_report_uploads as uploads
from app.modules.admin.services import usp_version_schedule as schedule
from app.modules.admin.services.product_versions import display_version_id, version_product
from app.modules.admin.services.product_report_auth import fail


logger = logging.getLogger(__name__)


def require_schema(db):
    try:
        db.execute(select(ProductTestReport).limit(0))
        constraints = inspect(db.get_bind()).get_unique_constraints(ProductTestReport.__tablename__)
        if not any(set(item["column_names"]) == {"source_id", "product", "run_id"} for item in constraints):
            raise ValueError
    except (SQLAlchemyError, ValueError):
        db.rollback()
        fail(503, "SCHEMA_NOT_READY", "测试报告表或唯一约束未准备好，请先执行部署DDL")


def version_identity(db, product, version_id, protect=False):
    if product not in {"usp", "ors"} or not version_id or len(version_id) > 100:
        fail(404, "VERSION_NOT_FOUND", "版本不存在")
    model = OrsVersion if product == "ors" else UspVersion
    key = schedule.canonical_id(version_id) if product == "usp" else version_id
    query = select(model).order_by(model.version_id)
    if product == 'usp':
        query = query.where(~model.version_id.startswith('ors:'))
    if protect:
        query = query.with_for_update().execution_options(populate_existing=True)
    for row in db.scalars(query):
        current = display_version_id(row.version_id) if product == "ors" else schedule.canonical_id(row.version_id)
        original = {current, row.version_id, *((row.version_meta or {}).get("previous_ids") or [])}
        aliases = {display_version_id(item) if product == "ors" else schedule.canonical_id(item) for item in original}
        if key.casefold() in {item.casefold() for item in aliases}:
            if protect and product == 'usp':
                row.version_meta = {**(row.version_meta or {}), 'configuration_locked': True}
            return current, aliases | original
    if product == 'usp' and schedule.version_parts(key):
        members = select(UspVersionMember.version_id).order_by(UspVersionMember.version_id)
        if protect:
            members = members.with_for_update()
        aliases = {item for item in db.scalars(members) if version_product(item) == 'usp' and schedule.canonical_id(item) == key}
        if aliases:
            return key, aliases | {key}
    fail(404, "VERSION_NOT_FOUND", "版本不存在，请先在产品页面选择已有版本")


def summary_of(manifest):
    counts = Counter(item.status for item in manifest.cases)
    summary = {"expected": manifest.expected_case_count, "total": len(manifest.cases), "missing": manifest.expected_case_count - len(manifest.cases), "passed": counts["passed"], "failed": counts["failed"], "errors": counts["error"], "skipped": counts["skipped"], "blocked": counts["blocked"], "pass_rate": round(counts["passed"] / manifest.expected_case_count * 100, 2)}
    states = {item.status for item in [*manifest.stages, *manifest.cases]}
    if manifest.upgrade:
        states.add(manifest.upgrade.status)
        states.update(item.status for item in manifest.upgrade.checks)
    status = "error" if "error" in states else "failed" if "failed" in states else "incomplete" if summary["missing"] or states & {"skipped", "blocked"} else "passed"
    return summary, status


def public_info(row, version_id, detail=False):
    payload = row.payload
    start = datetime.fromisoformat(payload["started_at"])
    finish = datetime.fromisoformat(payload["finished_at"])
    result = {"report_id": row.id, "product": row.product, "version_id": version_id, "run_id": row.run_id, "title": payload["title"], "target_version": payload["target_version"], "environment": payload["environment"], "started_at": payload["started_at"], "finished_at": payload["finished_at"], "duration_ms": int((finish - start).total_seconds() * 1000), "status": row.status, "summary": row.summary, "upgrade": payload["upgrade"], "source_name": row.source_name, "uploaded_by_name": row.source_name, "received_at": row.received_at.replace(tzinfo=timezone.utc).isoformat(), "artifact_count": len(row.artifacts)}
    uploader = payload.get('uploaded_by') or {}
    result.update(uploaded_by_id=uploader.get('id'), uploaded_by_username=uploader.get('username'))
    if detail:
        result.update(schema_version=payload["schema_version"], stages=payload["stages"], cases=payload["cases"], artifacts=[{key: value for key, value in item.items() if key != "object_key"} for item in row.artifacts])
    full = next((item for item in row.artifacts if item["kind"] == "full_report"), None)
    result["full_report"] = {key: value for key, value in full.items() if key != "object_key"} if full else None
    return result


def replay(row, content_hash, aliases, canonical):
    if row.content_hash != content_hash or row.version_id not in aliases:
        fail(409, "RUN_ID_CONFLICT", "该run_id已绑定其他内容或版本，不允许覆盖")
    return {**public_info(row, canonical), "replayed": True}


def save_report(db, product, version_id, actor, manifest, files):
    require_schema(db)
    canonical, aliases = version_identity(db, product, version_id, protect=True)
    payload = manifest.model_dump(mode="json")
    file_hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    content_hash = hashlib.sha256(json.dumps({"manifest": payload, "files": file_hashes}, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    lookup = select(ProductTestReport).where(ProductTestReport.source_id == actor["source_id"], ProductTestReport.product == product, ProductTestReport.run_id == manifest.run_id)
    previous = db.scalar(lookup)
    if previous:
        return replay(previous, content_hash, aliases, canonical), 200
    payload['uploaded_by'] = {'id': actor['id'], 'username': actor['username'], 'name': actor['name']}
    report_id = uuid4().hex
    artifacts = []
    uploaded = []
    commit_attempted = False
    try:
        for item in manifest.artifacts:
            artifact_id = uuid4().hex
            key = f"product-test-reports/{report_id}/{uuid4().hex}"
            uploaded.append(key)
            uploads.put_object(key, files[item.filename])
            artifacts.append({**item.model_dump(), "artifact_id": artifact_id, "object_key": key, "size_bytes": len(files[item.filename]), "sha256": file_hashes[item.filename]})
        summary, status = summary_of(manifest)
        row = ProductTestReport(id=report_id, source_id=actor["source_id"], source_name=actor["name"], product=product, version_id=canonical, run_id=manifest.run_id, content_hash=content_hash, status=status, started_at=manifest.started_at.astimezone(timezone.utc).replace(tzinfo=None), received_at=datetime.now(timezone.utc).replace(tzinfo=None), payload=payload, summary=summary, artifacts=artifacts)
        db.add(row)
        result = {**public_info(row, canonical), "replayed": False}
        commit_attempted = True
        db.commit()
        return result, 201
    except Exception:
        recovered = None
        try:
            db.rollback()
            if commit_attempted:
                recovered = db.scalar(lookup)
        except SQLAlchemyError:
            logger.error("Test report commit outcome needs reconciliation: %s", report_id)
            fail(503, "STORAGE_UNAVAILABLE", "报告保存状态暂未确认，请保持原内容重试")
        if recovered and recovered.id == report_id:
            return replay(recovered, content_hash, aliases, canonical), 200
        for key in uploaded:
            try:
                uploads.remove_object(key)
            except Exception:
                logger.error("Uncommitted test report object requires cleanup: %s", report_id)
        if recovered:
            return replay(recovered, content_hash, aliases, canonical), 200
        fail(503, "STORAGE_UNAVAILABLE", "报告未成功保存，请保持run_id和原内容重试")


def report_row(db, product, version_id, report_id):
    require_schema(db)
    canonical, aliases = version_identity(db, product, version_id)
    row = db.scalar(select(ProductTestReport).where(ProductTestReport.id == report_id, ProductTestReport.product == product, ProductTestReport.version_id.in_(aliases)))
    if row is None:
        fail(404, "REPORT_NOT_FOUND", "该版本下未找到报告")
    return row, canonical


def list_reports(db, product, version_id, environment, target_version, status, limit, cursor):
    require_schema(db)
    canonical, aliases = version_identity(db, product, version_id)
    query = select(ProductTestReport).where(ProductTestReport.product == product, ProductTestReport.version_id.in_(aliases))
    environment_column = ProductTestReport.payload["environment"]["name"].as_string()
    environments = sorted(name for name in db.scalars(select(environment_column).where(ProductTestReport.product == product, ProductTestReport.version_id.in_(aliases)).distinct()) if name)
    if environment:
        query = query.where(ProductTestReport.payload["environment"]["name"].as_string() == environment)
    if target_version:
        query = query.where(ProductTestReport.payload["target_version"].as_string() == target_version)
    if status:
        query = query.where(ProductTestReport.status == status)
    if cursor:
        try:
            decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
            if not isinstance(decoded, list) or len(decoded) != 3 or any(not isinstance(item, str) for item in decoded):
                raise ValueError
            started = datetime.fromisoformat(decoded[0])
            received = datetime.fromisoformat(decoded[1])
            identifier = decoded[2]
            if not isinstance(identifier, str) or len(identifier) != 32 or started.tzinfo or received.tzinfo:
                raise ValueError
            query = query.where(or_(ProductTestReport.started_at < started, and_(ProductTestReport.started_at == started, ProductTestReport.received_at < received), and_(ProductTestReport.started_at == started, ProductTestReport.received_at == received, ProductTestReport.id < identifier)))
        except (ValueError, TypeError, IndexError, UnicodeError):
            fail(422, "VALIDATION_ERROR", "无效的分页游标")
    rows = list(db.scalars(query.order_by(ProductTestReport.started_at.desc(), ProductTestReport.received_at.desc(), ProductTestReport.id.desc()).limit(limit + 1)))
    page = rows[:limit]
    next_cursor = None
    if len(rows) > limit:
        last = page[-1]
        next_cursor = base64.urlsafe_b64encode(json.dumps([last.started_at.isoformat(), last.received_at.isoformat(), last.id]).encode()).decode()
    return {"items": [public_info(row, canonical) for row in page], "next_cursor": next_cursor, "environments": environments}
