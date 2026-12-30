"""Durable AI generation for USP version tickets entering the release step."""

import asyncio
import logging
from time import time
from uuid import uuid4

from sqlalchemy import or_, select

from app.core.db import SessionLocal
from app.models.task import TaskType
from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_ai
from app.modules.admin.services.usp_release_store import draft_record, published_release
from app.modules.admin.services.usp_version_schedule import canonical_id, version_indexes


logger = logging.getLogger(__name__)
RELEASE_STEP = "发布"
MAX_ATTEMPTS = 3


def _locked_version(db, version_id):
    return db.scalar(select(UspVersion).where(UspVersion.version_id == version_id)
                     .with_for_update().execution_options(populate_existing=True))


def enqueue(db, ticket):
    ticket_meta = ticket.metadata_info or {}
    raw_version = ticket_meta.get("release_version")
    if not isinstance(raw_version, str) or ticket_meta.get("release_product", "usp") != "usp":
        return
    version_id = canonical_id(raw_version.strip())
    row = _locked_version(db, version_id)
    if row is None:
        versions, aliases = version_indexes(list(db.scalars(select(UspVersion))))
        matched = aliases.get(version_id) or versions.get(version_id)
        if matched is not None:
            row = _locked_version(db, matched.version_id)
    if row is None or row.version_id.lower().startswith("ors:"):
        logger.warning("版本单 %s 未关联已有 USP 版本，未启动 Release 草稿生成", ticket.id)
        return
    meta = dict(row.version_meta or {})
    job = meta.get("release_generation") or {}
    if meta.get("release_draft") or (meta.get("release_state") or {}).get("sync_pending"):
        return row.version_id
    if job.get("status") in {"pending", "running"} or (
        job.get("task_id") == str(ticket.id) and job.get("status") != "failed"
    ):
        return row.version_id
    meta["release_generation"] = {
        "task_id": str(ticket.id), "status": "pending", "attempts": 0, "retry_at": 0,
    }
    row.version_meta = {**meta, "configuration_locked": True}
    return row.version_id


async def enqueue_on_release_step(db, ticket, previous_step):
    if (ticket.task_type == TaskType.RELEASE and ticket.curr_step_name == RELEASE_STEP
            and previous_step != RELEASE_STEP):
        version_id = await db.run_sync(enqueue, ticket)
        from app.modules.admin.services import usp_feature_catalog
        await db.run_sync(usp_feature_catalog.sync_candidates_for_ticket, ticket)
        return version_id


def claim_generation(db):
    now = int(time())
    job = UspVersion.version_meta["release_generation"]
    row = db.scalar(select(UspVersion).where(or_(
        (job["status"].as_string() == "pending") & (job["retry_at"].as_integer() <= now),
        (job["status"].as_string() == "running") & (job["lease_until"].as_integer() <= now),
    )).order_by(UspVersion.version_id).limit(1).with_for_update())
    if row is None:
        return None
    meta = dict(row.version_meta)
    claimed = dict(meta["release_generation"])
    claimed.pop("actor", None)  # Jobs queued before generation became actor-independent.
    if claimed["attempts"] >= MAX_ATTEMPTS:
        meta["release_generation"] = {"task_id": claimed["task_id"], "status": "failed"}
        row.version_meta = meta
        db.commit()
        return None
    claimed.update(status="running", lease_until=now + 300, token=uuid4().hex, attempts=claimed["attempts"] + 1)
    version_id = row.version_id
    row.version_meta = {**meta, "release_generation": claimed}
    db.commit()
    return version_id, claimed


def finish_generation(db, job, result):
    # A version rename can move a claimed job to its new canonical ID.
    row = db.scalar(select(UspVersion).where(
        UspVersion.version_meta["release_generation"]["token"].as_string() == job["token"],
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        return
    meta = dict(row.version_meta)
    task_id = job["task_id"]
    if result is not None and not meta.get("release_draft"):
        meta["release_draft"] = draft_record(
            result["content"], published_release(meta).get("tip", ""),
            {"username": "release-ai", "name": "AI Release"}, source="ai", task_ids=result["task_ids"],
            change_records=result.get("change_records", ()),
            feature_changes=result.get("feature_changes", ()), trusted_task_ids=[
                task_id for change in result.get("feature_changes", ()) for task_id in change["task_ids"]
            ],
        )
        if result.get("customer_content") and not meta.get("customer_release_draft"):
            meta["customer_release_draft"] = {
                "content": result["customer_content"], "head": meta["release_draft"]["head"],
            }
        meta["release_generation"] = {"task_id": task_id, "status": "completed"}
    elif meta.get("release_draft"):
        meta["release_generation"] = {"task_id": task_id, "status": "superseded"}
    elif job["attempts"] < MAX_ATTEMPTS:
        meta["release_generation"] = {**job, "status": "pending", "retry_at": int(time()) + 60, "token": None}
    else:
        meta["release_generation"] = {"task_id": task_id, "status": "failed"}
    row.version_meta = meta
    db.commit()


async def process_next_generation():
    with SessionLocal() as db:
        claimed = claim_generation(db)
    if claimed is None:
        return
    version_id, job = claimed
    result = None
    try:
        task_id = job["task_id"]
        with SessionLocal() as db:
            result = await asyncio.wait_for(
                usp_release_ai.generate_release_draft(
                    db, None, version_id, [task_id], job_token=job["token"],
                ),
                timeout=120,
            )
            if not result.get("customer_content"):
                result = None
                logger.warning("USP Release 未返回客户版，按生成失败重试 version=%s", version_id)
    except Exception:
        logger.exception("USP Release 草稿生成失败 version=%s task=%s", version_id, job["task_id"])
    with SessionLocal() as db:
        finish_generation(db, job, result)
