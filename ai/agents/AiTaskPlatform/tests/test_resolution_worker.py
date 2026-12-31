import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
import redis.asyncio as redis

from ai.agents.AiTaskPlatform.services import resolution_worker as worker


def test_redis_failure_reconnects_and_processes_next_job(monkeypatch):
    stop = asyncio.Event()
    bad, good = AsyncMock(), AsyncMock()
    bad.brpop.side_effect = redis.ResponseError("MISCONF")
    good.brpop.return_value = (b"queue", b"1520:abc")
    monkeypatch.setattr(redis, "from_url", Mock(side_effect=[bad, good]))
    process = AsyncMock(side_effect=lambda *_: stop.set())
    monkeypatch.setattr(worker, "_process_one", process)
    asyncio.run(asyncio.wait_for(worker._consumer("queue", None, stop), 3))
    process.assert_awaited_once_with(1520, None, "abc")
    bad.aclose.assert_awaited_once()
    good.aclose.assert_awaited_once()


def test_late_results_cannot_replace_saved_or_cancelled_work():
    pending = {"resolution_gen_state": "pending", "resolution_request_id": "new"}
    assert worker._can_save(pending, "new")
    assert not worker._can_save(pending, "old")
    assert not worker._can_save(pending, None)
    assert not worker._can_save({}, "new")
    assert not worker._can_save({"resolution_gen_state": "confirmed"}, None)
    assert not worker._can_save({"resolution_summary": "有效草案"}, None)


def test_generation_error_records_failure(monkeypatch):
    monkeypatch.setattr(worker, "_claim_request", lambda *_: "owner")
    monkeypatch.setattr(worker, "_summarize_resolution", AsyncMock(side_effect=TimeoutError()))
    save = Mock()
    monkeypatch.setattr(worker, "_save_resolution_draft", save)
    asyncio.run(worker._process_one(1520, None, "abc"))
    save.assert_called_once_with(1520, None, "abc", "owner")


@pytest.fixture
def requests_db(monkeypatch):
    import sys
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from sqlalchemy import JSON, Column, Integer, create_engine
    from sqlalchemy.orm import declarative_base, sessionmaker
    from sqlalchemy.pool import StaticPool

    base = declarative_base()

    class Task(base):
        __tablename__ = "tasks"
        id = Column(Integer, primary_key=True)
        metadata_info = Column(JSON)

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setitem(sys.modules, "app.core.db", SimpleNamespace(SessionLocal=session))
    monkeypatch.setitem(sys.modules, "app.models.task", SimpleNamespace(Task=Task))
    now = datetime.now(timezone.utc)
    meta = {
        "resolution_gen_state": "pending",
        "resolution_request_id": "abc",
        "resolution_requested_at": now.isoformat(),
    }
    with session.begin() as db:
        db.add(Task(id=1520, metadata_info=meta))
        db.add(Task(id=1521, metadata_info={**meta, "resolution_claimed": True}))
        db.add(
            Task(
                id=1522,
                metadata_info={**meta, "resolution_requested_at": (now - timedelta(minutes=5)).isoformat()},
            )
        )
    yield session, Task
    engine.dispose()


def test_database_fallback_and_redis_replay(monkeypatch, requests_db):
    session, Task = requests_db
    assert worker._pending_requests(10) == [(1520, "abc")]
    assert not worker._claim_request(1522, "abc")
    assert not worker._claim_request(1520, "stale")
    stop = asyncio.Event()

    async def summarize(*args):
        assert not worker._claim_request(1520, "abc")
        stop.set()
        return "已恢复", True

    generate = AsyncMock(side_effect=summarize)
    monkeypatch.setattr(worker, "_summarize_resolution", generate)
    asyncio.run(asyncio.wait_for(worker._scan_pending(None, stop, 10), 3))
    asyncio.run(worker._process_one(1520, None, "abc"))
    generate.assert_awaited_once()
    assert not worker._pending_requests(10)
    with session() as db:
        assert db.get(Task, 1520).metadata_info["resolution_draft"] == "已恢复"


def test_expired_claim_recovers_and_fences_previous_owner(requests_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    session, Task = requests_db
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(worker, "_utcnow", lambda: now)
    old = worker._claim_request(1520, "abc")
    assert old and not worker._claim_request(1520, "abc")
    now += timedelta(seconds=worker.CLAIM_SECONDS + 1)
    assert set(worker._pending_requests(10)) == {(1520, "abc"), (1521, "abc")}
    assert not worker._renew_claim(1520, "abc", old)
    new = worker._claim_request(1520, "abc")
    assert new and new != old
    worker._save_resolution_draft(1520, "obsolete", "abc", old)
    worker._save_resolution_draft(1520, None, "abc", old)
    with session() as db:
        assert db.get(Task, 1520).metadata_info["resolution_gen_state"] == "pending"
    worker._save_resolution_draft(1520, "recovered", "abc", new)
    with session() as db:
        meta = db.get(Task, 1520).metadata_info
        assert meta["resolution_draft"] == "recovered" and "resolution_summary" not in meta
        assert not any(key.startswith("resolution_claim") for key in meta)


def test_renewal_preserves_live_work_and_request_deadline(requests_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(worker, "_utcnow", lambda: now)
    token = worker._claim_request(1520, "abc")
    now += timedelta(seconds=worker.CLAIM_SECONDS - 1)
    assert worker._renew_claim(1520, "abc", token)
    now += timedelta(seconds=2)
    assert (1520, "abc") not in worker._pending_requests(10)
    assert not worker._claim_request(1520, "abc")
    now += timedelta(seconds=31)
    assert not worker._pending_requests(10)
    assert not worker._claim_request(1520, "abc")


def test_interrupted_consumer_recovered_by_scan(requests_db, monkeypatch):
    from datetime import datetime, timedelta, timezone
    session, Task = requests_db
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(worker, "_utcnow", lambda: now)
    started = asyncio.Event()
    stop = asyncio.Event()

    async def generate(task_id, *_):
        if not started.is_set():
            started.set()
            await asyncio.Event().wait()
        stop.set()
        return "recovered", True

    async def interrupt_and_restart():
        nonlocal now
        monkeypatch.setattr(worker, "_summarize_resolution", generate)
        job = asyncio.create_task(worker._process_one(1520, None, "abc"))
        await asyncio.wait_for(started.wait(), 2)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        assert not worker._pending_requests(10)
        now += timedelta(seconds=worker.CLAIM_SECONDS + 1)
        await asyncio.wait_for(worker._scan_pending(None, stop, 1), 3)

    with session.begin() as db:
        db.delete(db.get(Task, 1521))
    asyncio.run(interrupt_and_restart())
    with session() as db:
        assert db.get(Task, 1520).metadata_info["resolution_draft"] == "recovered"
