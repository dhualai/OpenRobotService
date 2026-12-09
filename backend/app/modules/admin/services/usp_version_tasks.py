import asyncio
from datetime import datetime
import logging
from pathlib import Path

from app.core.db import SessionLocal
from app.modules.admin.api import kb_browse
from app.modules.admin.services.usp_version_schedule import next_refresh, sync_versions, utcnow


logger = logging.getLogger(__name__)
_scheduler_task = None


def run_once(*, now: datetime | None = None, kb_root: Path | None = None) -> None:
    with SessionLocal() as db:
        try:
            sync_versions(db, now or utcnow(), kb_root if kb_root is not None else kb_browse.KB_ROOT)
            db.commit()
        except Exception:
            db.rollback()
            raise


async def scheduler_loop():
    while True:
        try:
            await asyncio.to_thread(run_once)
        except Exception:
            logger.exception("USP 周版本同步失败，将重试；未提交的版本变更已回滚")
        now = utcnow()
        await asyncio.sleep(min(60, max(1, (next_refresh(now) - now).total_seconds())))


def start_scheduler():
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(scheduler_loop())


def stop_scheduler():
    global _scheduler_task
    if _scheduler_task is not None:
        _scheduler_task.cancel()
    _scheduler_task = None
