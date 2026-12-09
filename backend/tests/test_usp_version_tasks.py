import asyncio
from datetime import datetime, timezone
import importlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.usp_version import UspVersion, UspVersionMember


def tasks():
    return importlib.import_module("app.modules.admin.services.usp_version_tasks")


def test_background_run_commits_and_failure_rolls_back_all_changes(monkeypatch, tmp_path):
    worker = tasks()
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    UspVersionMember.__table__.create(engine)
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine))
    now = datetime(2026, 12, 9, 4, tzinfo=timezone.utc)
    worker.run_once(now=now, kb_root=tmp_path)
    with Session(engine) as session:
        before = set(session.scalars(select(UspVersion.version_id)))
    assert "2.11.0" in before

    def fail_after_insert(database, instant, root):
        database.add(UspVersion(version_id="9.0.0", document_ids=[], updated_by="must-rollback"))
        database.flush()
        raise RuntimeError("injected failure")

    monkeypatch.setattr(worker, "sync_versions", fail_after_insert)
    with pytest.raises(RuntimeError, match="injected failure"):
        worker.run_once(now=now, kb_root=tmp_path)
    with Session(engine) as session:
        assert set(session.scalars(select(UspVersion.version_id))) == before
    engine.dispose()


def test_scheduler_retries_after_failure_instead_of_stopping(monkeypatch):
    worker = tasks()
    attempts = []

    def run():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("temporary failure")

    async def inline(function):
        function()

    async def sleep(delay):
        assert 0 < delay <= 60
        if len(attempts) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(worker, "run_once", run)
    monkeypatch.setattr(worker.asyncio, "to_thread", inline)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.scheduler_loop())
    assert len(attempts) == 2
