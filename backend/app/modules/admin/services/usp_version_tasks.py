import asyncio
from datetime import datetime
import logging
from pathlib import Path
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.ors_version import OrsVersion
from app.modules.admin.api import kb_browse
from app.modules.admin.services.usp_release_content import read_release
from app.modules.admin.services.usp_release_generation import process_next_generation
from app.modules.admin.services.usp_release_handoff import handoff_loop
from app.modules.admin.services.usp_version_schedule import next_refresh, sync_versions, utcnow
from app.modules.admin.services.usp_weekly_release import ensure_weekly_release


logger = logging.getLogger(__name__)
_scheduler_task = None
_handoff_task = None
_reconcile_task = None


def run_once(*, now: datetime | None = None, kb_root: Path | None = None) -> None:
    root = kb_root if kb_root is not None else kb_browse.KB_ROOT
    instant = now or utcnow()
    with SessionLocal() as db:
        try:
            sync_versions(db, instant, root, scan_history=False)
            db.commit()
        except Exception:
            db.rollback()
            raise
    with SessionLocal() as db:
        try:
            ensure_weekly_release(db, instant)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("USP 当前及计划版本单生成失败，将重试；建单及通知已回滚")
    with SessionLocal() as db:
        pending_ids = list(db.scalars(select(OrsVersion.version_id).where(OrsVersion.version_meta["release_state"]["sync_pending"].as_boolean().is_(True))))
        for version_id in pending_ids:
            try:
                row = db.get(OrsVersion, version_id)
                if row is not None:
                    result = read_release(db, row, root)
                    if result.get("sync_warning"):
                        logger.warning("ORS Release 同步等待核对 version=%s: %s", version_id, result["sync_warning"])
            except Exception:
                db.rollback()
                logger.exception("ORS Release 同步恢复失败，将重试 version=%s", version_id)


async def scheduler_loop():
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            logger.exception("USP 周版本同步失败，将重试；未提交的版本变更已回滚")
        try:
            await process_next_generation()
        except Exception:
            logger.exception("USP Release 草稿队列处理失败，将重试")
        now = utcnow()
        await asyncio.sleep(min(60, max(1, (next_refresh(now) - now).total_seconds())))


def start_scheduler():
    global _scheduler_task, _handoff_task, _reconcile_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(scheduler_loop())
    if _handoff_task is None or _handoff_task.done():
        _handoff_task = asyncio.create_task(handoff_loop())
    if _reconcile_task is None or _reconcile_task.done():
        from app.modules.admin.services.usp_release_reconcile import loop
        _reconcile_task = asyncio.create_task(loop())


def stop_scheduler():
    global _scheduler_task, _handoff_task, _reconcile_task
    for task in (_scheduler_task, _handoff_task, _reconcile_task):
        if task is not None:
            task.cancel()
    _scheduler_task = _handoff_task = _reconcile_task = None
