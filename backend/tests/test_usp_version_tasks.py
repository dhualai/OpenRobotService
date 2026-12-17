import asyncio
from datetime import datetime, timezone
import importlib

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.models.usp_version import UspVersion, UspVersionMember
from app.models.ors_version import OrsVersion


def tasks():
    return importlib.import_module("app.modules.admin.services.usp_version_tasks")


def test_background_run_commits_and_failure_rolls_back_all_changes(monkeypatch, tmp_path):
    worker = tasks()
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    OrsVersion.__table__.create(engine)
    UspVersionMember.__table__.create(engine)
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine))
    now = datetime(2026, 12, 9, 4, tzinfo=timezone.utc)
    worker.run_once(now=now, kb_root=tmp_path)
    with Session(engine) as session:
        before = set(session.scalars(select(UspVersion.version_id)))
    assert "2.11.0" in before

    def fail_after_insert(database, instant, root, *, scan_history):
        assert not scan_history
        database.add(UspVersion(version_id="9.0.0", document_ids=[], updated_by="must-rollback"))
        database.flush()
        raise RuntimeError("injected failure")

    monkeypatch.setattr(worker, "sync_versions", fail_after_insert)
    with pytest.raises(RuntimeError, match="injected failure"):
        worker.run_once(now=now, kb_root=tmp_path)
    with Session(engine) as session:
        assert set(session.scalars(select(UspVersion.version_id))) == before
    engine.dispose()


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_background_recovers_interrupted_release_publication_without_a_page_visit(monkeypatch, tmp_path, product):
    from app.modules.admin.services import usp_release_content

    worker = tasks()
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    OrsVersion.__table__.create(engine)
    UspVersionMember.__table__.create(engine)
    monkeypatch.setattr(worker, "SessionLocal", lambda: Session(engine))
    (tmp_path / f"team/{product.upper()}/release_notes/版本历史").mkdir(parents=True)
    version_id = "ors:release-7" if product == "ors" else "2.11.0"
    with Session(engine) as db:
        model = OrsVersion if product == "ors" else UspVersion
        row = model(version_id=version_id, document_ids=[], updated_by="seed", version_meta={"origin": "calendar", "development_start": "2026-12-07T09:00:00+08:00"})
        db.add(row)
        db.commit()
        actor = {"id": "editor", "name": "编辑人员"}
        current = usp_release_content.read_release(db, row, tmp_path)
        saved = usp_release_content.save_release(db, row, tmp_path, actor, "旧正文", "tip", current["revision"])
        path = tmp_path / saved["path"]
        original_link = usp_release_content.os.link

        def exit_before_publish(source, destination):
            if str(source.name).startswith(".usp-candidate-") and destination == path:
                raise SystemExit("worker terminated")
            return original_link(source, destination)

        with monkeypatch.context() as changes:
            changes.setattr(usp_release_content.os, "link", exit_before_publish)
            with pytest.raises(SystemExit):
                usp_release_content.save_release(db, row, tmp_path, actor, "恢复后正文", "tip", saved["revision"])
        db.rollback()
    assert not path.exists()
    worker.run_once(now=datetime(2026, 12, 10, 1, tzinfo=timezone.utc), kb_root=tmp_path)
    with Session(engine) as db:
        pending = db.get(model, version_id).version_meta["release_state"]["sync_pending"]
        if product == "ors":
            assert path.read_text(encoding="utf-8") == "恢复后正文"
            assert not pending
        else:
            assert not path.exists() and pending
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

    async def no_pending_generation():
        return None

    monkeypatch.setattr(worker, "run_once", run)
    monkeypatch.setattr(worker, "process_next_generation", no_pending_generation)
    monkeypatch.setattr(worker.asyncio, "to_thread", inline)
    monkeypatch.setattr(worker.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(worker.scheduler_loop())
    assert len(attempts) == 2
