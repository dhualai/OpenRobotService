import asyncio
from unittest.mock import AsyncMock, Mock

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
    monkeypatch.setattr(worker, "_claim_request", lambda *_: True)
    monkeypatch.setattr(worker, "_summarize_resolution", AsyncMock(side_effect=TimeoutError()))
    save = Mock()
    monkeypatch.setattr(worker, "_save_resolution_draft", save)
    asyncio.run(worker._process_one(1520, None, "abc"))
    save.assert_called_once_with(1520, None, "abc")


def test_database_fallback_and_redis_replay(monkeypatch):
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
        assert db.get(Task, 1520).metadata_info["resolution_summary"] == "已恢复"
    engine.dispose()
