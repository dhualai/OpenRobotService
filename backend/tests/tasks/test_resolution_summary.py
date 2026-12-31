import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import redis.asyncio as redis
from app.modules.tasks.api.task import get_resolution_summary


def test_poll_retry_and_cancel(monkeypatch):
    ticket = SimpleNamespace(metadata_info={"keep": 1}, title="a", description="b")
    db = AsyncMock()
    result = Mock()
    result.scalar_one_or_none.return_value = ticket
    db.execute.return_value = result
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(redis, "from_url", lambda *a, **kw: client)

    def call(force=False, clear=False):
        return asyncio.run(get_resolution_summary(1520, force, clear, db, {}))["status"]

    assert call() == "idle"
    client.lpush.assert_not_called()
    original = ticket.metadata_info
    assert call(True) == call() == call(True) == "pending"
    assert original == {"keep": 1}
    client.lpush.assert_awaited_once()
    first = ticket.metadata_info["resolution_request_id"]
    lease = {"resolution_claimed": True, "resolution_claim_token": "old", "resolution_claim_until": "old"}
    ticket.metadata_info.update(lease)
    ticket.metadata_info["resolution_requested_at"] = "2000-01-01 00:00:00"
    assert call() == "failed"
    assert call(True) == "pending"
    assert ticket.metadata_info["resolution_request_id"] != first
    assert not (lease.keys() & ticket.metadata_info.keys())
    ticket.metadata_info.update(lease)
    assert client.lpush.await_count == 2
    assert call(clear=True) == "cleared"
    assert ticket.metadata_info == {"keep": 1}
    client.lpush.side_effect = redis.ResponseError("MISCONF")
    assert call(True) == call() == "pending"
    assert ticket.metadata_info["resolution_request_id"]
    assert client.lpush.await_count == 3
    assert call(clear=True) == "cleared"
    db.commit.side_effect = RuntimeError("database unavailable")
    assert call(True) == "failed"
    db.rollback.assert_awaited_once()
    assert client.lpush.await_count == 3
    ticket.metadata_info = {"resolution_summary": "确认值", "resolution_gen_state": "confirmed"}
    assert call(clear=True) == "done"
    assert ticket.metadata_info["resolution_summary"] == "确认值"
