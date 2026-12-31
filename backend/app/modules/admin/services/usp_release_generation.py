"""Durable AI generation for USP version tickets entering the release step."""

import asyncio
import hashlib
import json
import logging
from time import time
from uuid import uuid4

from sqlalchemy import inspect, or_, select

from app.core.db import SessionLocal
from app.models.task import ArchiveReport, Task, TaskStatus, TaskType
from app.models.usp_release import INPUT_TABLES, DeliveryScope
from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_ai
from app.modules.admin.services.usp_release_store import draft_record, published_release
from app.modules.admin.services.usp_release_binding import drafts_ready, has_text, ticket_version, version_for


logger = logging.getLogger(__name__)
RELEASE_STEP = "发布"
MAX_ATTEMPTS = 3


def delivery_snapshot(db, row, task_id):
    """摘要仅覆盖已交付的来源、内容与审核证据，不因阅读或评论计数变化而失效。"""
    from app.modules.admin.services.usp_weekly_release import release_scope
    scope = release_scope(row, task_id)
    statement = select(
        Task.id, Task.task_type, Task.status, Task.title, Task.description,
        Task.metadata_info["resolution_summary"].as_string(),
        Task.metadata_info["resolution_gen_state"].as_string(),
    ).where(Task.id.in_(select(scope.c.id).where(scope.c.can_inherit.is_(True))),
            Task.status.in_(usp_release_ai.COMPLETED_STATUSES),
            Task.metadata_info["ors_version"].as_string().is_(None)).order_by(Task.id)
    rows = [tuple(r) for r in db.execute(statement)]
    if rows and inspect(db.connection()).has_table(ArchiveReport.__tablename__):
        rows.extend(tuple(r) for r in db.execute(select(
            ArchiveReport.task_id, ArchiveReport.submit_status, ArchiveReport.value_point, ArchiveReport.reviewer,
        ).where(ArchiveReport.task_id.in_([r[0] for r in rows])).order_by(ArchiveReport.id)))
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, default=str).encode()).hexdigest()


def retire_drafts(meta):
    previous = {key: meta.pop(key) for key in ("release_draft", "customer_release_draft") if meta.get(key)}
    if previous:
        meta["previous_release_drafts"] = previous


def enqueue(db, ticket, *, legacy_refresh=False):
    from app.modules.admin.services import usp_release_inputs as inputs
    db.flush()
    row = version_for(db, ticket, lock=True)
    if not row:
        return None
    meta = dict(row.version_meta or {})
    # 每次真正进入发布都是新交接。旧 token 必须失效，晚到的结果不得覆盖新一轮。
    previous = meta.get("release_handoff")
    if meta.get("delivery_scope_id") and previous and previous.get("round") == ticket.step_phase_round:
        active = db.get(DeliveryScope, meta["delivery_scope_id"], with_for_update=True)
        if active and not active.invalidated_at and active.task_id == ticket.id:
            return row.version_id
    draft = meta.get("release_draft") or {}
    # 迁移前保留原路径。已有固定清单时禁止因缺表退回实时读取。
    inspector = inspect(db.connection())
    if meta.get("delivery_scope_id") or (not legacy_refresh and all(
            inspector.has_table(m.__tablename__) for m in INPUT_TABLES)):
        snapshot = inputs.freeze(db, row, ticket, meta)
    else:
        snapshot = delivery_snapshot(db, row, ticket.id)
    if previous and (meta.get("delivery_scope_id") or meta.get("release_snapshot") != snapshot):
        retire_drafts(meta)
    elif previous and draft.get("source") == "ai":
        meta.pop("release_draft", None)
        if (meta.get("customer_release_draft") or {}).get("head") == draft.get("head"):
            meta.pop("customer_release_draft", None)
    if (meta.get("evolution_enabled") or not drafts_ready(meta)) and not (meta.get("release_state") or {}).get("sync_pending"):
        meta["release_generation"] = {
            "task_id": str(ticket.id), "status": "pending", "attempts": 0, "retry_at": 0,
        }
    elif (meta.get("release_generation") or {}).get("status") in {"pending", "running"}:
        meta["release_generation"] = {"task_id": str(ticket.id), "status": "superseded"}
    row.version_meta = {**meta, "release_snapshot": snapshot, "configuration_locked": True}
    return row.version_id


def cancel_entry(db, ticket):
    from app.modules.admin.services.usp_release_inputs import invalidate
    db.flush()
    row = version_for(db, ticket, lock=True)
    if row and (row.version_meta or {}).get("delivery_scope_id"):
        meta = dict(row.version_meta)
        invalidate(db, meta)
        row.version_meta = meta


async def enqueue_on_release_step(db, ticket, previous_step):
    if previous_step == RELEASE_STEP and ticket.curr_step_name != RELEASE_STEP and ticket_version(ticket):
        await db.run_sync(cancel_entry, ticket)
    if (ticket.task_type == TaskType.RELEASE and ticket.curr_step_name == RELEASE_STEP
            and previous_step != RELEASE_STEP and ticket_version(ticket)):
        version_id = await db.run_sync(enqueue, ticket)
        if not version_id:
            return None
        from app.modules.admin.services import usp_feature_catalog
        row = await db.get(UspVersion, version_id)
        if not row.version_meta.get("evolution_enabled"):
            try:
                async with db.begin_nested():
                    await db.run_sync(usp_feature_catalog.sync_candidates_for_ticket, ticket)
            except Exception:
                logger.warning("历史功能候选同步失败 version=%s", version_id, exc_info=True)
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
    handoff = meta.get("release_handoff") or {}
    claimed.update(handoff_id=handoff.get("id"), phase_round=handoff.get("round"))
    claimed.update(status="running", lease_until=now + 300, token=uuid4().hex, attempts=claimed["attempts"] + 1)
    version_id = row.version_id
    row.version_meta = {**meta, "release_generation": claimed}
    db.commit()
    return version_id, claimed


def finish_generation(db, job, result):
    # 与推进和发卡一致，先锁工单再锁版本。重命名时通过 token 定位新版本。
    task = (db.get(Task, int(job["task_id"]), with_for_update=True, populate_existing=True)
            if job.get("handoff_id") else None)
    row = db.scalar(select(UspVersion).where(
        UspVersion.version_meta["release_generation"]["token"].as_string() == job["token"],
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        return
    meta = dict(row.version_meta)
    task_id = job["task_id"]
    draft = meta.get("release_draft") or {}
    binding = meta.get("release_handoff") or {}
    if binding or job.get("handoff_id"):
        if (not task or task.status != TaskStatus.IN_PROGRESS or task.curr_step_name != RELEASE_STEP
                or task.step_phase_round != job.get("phase_round") or binding.get("id") != job.get("handoff_id")
                or binding.get("task_id") != task.id or version_for(db, task) is not row):
            row.version_meta = {**meta, "release_generation": {"task_id": task_id, "status": "superseded"}}
            db.commit()
            return
        if not meta.get("delivery_scope_id") and (current := delivery_snapshot(db, row, task.id)) != meta.get("release_snapshot"):
            retire_drafts(meta)
            meta["release_generation"] = {"task_id": task_id, "status": "pending", "attempts": 0, "retry_at": 0}
            row.version_meta = {**meta, "release_snapshot": current}
            db.commit()
            return
    if meta.get("evolution_enabled"):
        if job.get("lease_until", 0) <= time():
            return
        if job.get("analysis_revision") and job["analysis_revision"] != meta["analysis_revision"]:
            meta["release_generation"] = {"task_id": task_id, "status": "pending", "attempts": 0, "retry_at": 0}
            row.version_meta = meta
            db.commit()
            return
    if result and result.get("content", "").strip() and (
        result.get("customer_content", "").strip() or result.get("change_records") or result.get("item_text")
    ):
        manual = meta.get("manual_editions", {})
        if not has_text(draft) and not manual.get("development"):
            meta["release_draft"] = draft_record(
                result["content"], draft.get("tip", published_release(meta).get("tip", "")),
                {"username": "release-ai", "name": "AI Release"}, source="ai", task_ids=result["task_ids"],
                change_records=result.get("change_records", ()), review_items=result.get("review_items", ()),
                feature_changes=result.get("feature_changes", ()), trusted_task_ids=[
                    sid for change in result.get("feature_changes", ()) for sid in change["task_ids"]
                ],
            )
            if result.get("item_text"):
                meta["release_draft"]["item_text"] = result["item_text"]
        elif result.get("review_items"):
            meta["release_draft"] = {**draft, "review_items": result["review_items"]}
        if (not manual.get("customer") and not has_text(meta.get("customer_release_draft"))
                and result.get("customer_content", "").strip()):
            meta["customer_release_draft"] = {
                "content": result["customer_content"], "head": uuid4().hex if has_text(draft) or manual.get("development") else meta["release_draft"]["head"],
            }
        # 只包含内部变更时保留研发稿，客户稿留空，不能触发“已生成”的卡片和通知。
        generated_pair = bool(result.get("customer_content", "").strip())
        meta["release_generation"] = {"task_id": task_id, "status": "completed" if generated_pair else "failed",
                                      "generated_pair": generated_pair}
    elif result and result.get("review_items"):
        # 只有待确认事项，交给人审核，不能把占位文字当作完成的双版。
        meta["release_generation"] = {"task_id": task_id, "status": "failed", "review_items": result["review_items"]}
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
        from app.modules.admin.services import usp_release_analysis
        task_id = job["task_id"]
        await asyncio.wait_for(usp_release_analysis.prepare(SessionLocal, version_id, job), timeout=100)
        if job.get("analysis_revision"):
            result = await asyncio.wait_for(usp_release_analysis.compose(SessionLocal, version_id, job), timeout=170)
        else:
            with SessionLocal() as db:
                result = await asyncio.wait_for(
                    usp_release_ai.generate_release_draft(
                        db, None, version_id, [task_id], job_token=job["token"],
                    ),
                    timeout=240,
                )
                if not (result.get("customer_content") or result.get("review_items") or result.get("change_records")):
                    result = None
                    logger.warning("USP Release 未返回客户版，按生成失败重试 version=%s", version_id)
    except Exception:
        logger.exception("USP Release 草稿生成失败 version=%s task=%s", version_id, job["task_id"])
    with SessionLocal() as db:
        finish_generation(db, job, result)
