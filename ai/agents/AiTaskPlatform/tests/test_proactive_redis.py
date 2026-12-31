"""显式启用的本地 Redis 并发回归，只清理本测试生成的键。"""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from ai.agents.AiTaskPlatform.services import proactive_worker as worker

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not os.getenv("PROACTIVE_TEST_REDIS_PORT"), reason="需要本机专用 Redis"),
]


@pytest_asyncio.fixture
async def queue():
    from redis.asyncio import Redis
    key = "test:proactive:" + uuid4().hex
    async with Redis(host="127.0.0.1", port=int(os.environ["PROACTIVE_TEST_REDIS_PORT"]),
                     max_connections=140) as redis:
        try:
            yield redis, key
        finally:
            keys = [k async for k in redis.scan_iter(match=key + "*")]
            if keys:
                await redis.delete(*keys)


async def test_recovery_is_unique_until_pop_and_recoverable_after_crash(queue, monkeypatch):
    redis, key = queue

    async def page(after):
        return list(range(after + 1, min(121, after + 101)))

    monkeypatch.setattr(worker, "_due_tasks", page)
    await asyncio.gather(*(worker._recover_pending(redis, key) for _ in range(3)))
    await redis.zadd(key + ":scheduled", {"121": 9999999999})
    assert await redis.zcard(key + ":scheduled") == 121
    assert await redis.llen(key) == 0
    items = await asyncio.gather(*(worker._pop_due(redis, key) for _ in range(125)))
    assert {item[0] for item in items if item} == {f"{i}:0".encode() for i in range(1, 121)}
    assert sum(bool(item) for item in items) == 120
    # 弹出后崩溃，数据库里仍然未被认领的一个工单必须能重新调度。
    monkeypatch.setattr(worker, "_due_tasks", AsyncMock(return_value=[6]))
    await worker._recover_pending(redis, key)
    assert (await worker._pop_due(redis, key))[0] == b"6:0"
    assert not await worker._pop_due(redis, key)


async def test_disable_wins_across_instances_and_resume_changes_version_once(queue):
    redis, key = queue
    await worker._sync_activation(redis, key, "one", True)
    await redis.zadd(key + ":scheduled", {"7": 0})
    _, initial, _ = await worker._pop_due(redis, key)
    assert await worker._same_activation(redis, key, initial)
    await worker._sync_activation(redis, key, "one", False)
    await redis.zadd(key + ":scheduled", {"8": 0})
    for _ in range(3):
        assert not await worker._sync_activation(redis, key, "two", True)
        assert not await worker._pop_due(redis, key)
    assert not await worker._same_activation(redis, key, initial)
    assert await worker._sync_activation(redis, key, "one", True)
    _, version, cutoff = await worker._pop_due(redis, key)
    assert cutoff > 0 and version != initial
    assert not await worker._same_activation(redis, key, initial)
    await worker._sync_activation(redis, key, "two", True)
    assert await worker._same_activation(redis, key, version)
    assert float(await redis.get(key + ":disabled-through")) == cutoff


async def test_expired_disable_vote_and_legacy_delivery(queue):
    redis, key = queue
    assert not await worker._sync_activation(redis, key, "dead", False)
    await redis.lpush(key, "8:13", "7")
    assert not await worker._pop_due(redis, key)
    await redis.zadd(key + ":disabled-workers", {"dead": 0})
    assert await worker._sync_activation(redis, key, "alive", True)
    first, version, cutoff = await worker._pop_due(redis, key)
    assert first == b"8:13" and cutoff > 0
    assert await worker._pop_due(redis, key) == (b"7", version, cutoff)
    assert not await worker._pop_due(redis, key)


async def test_disabled_worker_cannot_race_enabled_heartbeats_or_publish_old_reply(queue):
    redis, key = queue
    await redis.zadd(key + ":scheduled", {"9": 0})
    _, running, _ = await worker._pop_due(redis, key)
    await asyncio.gather(*(worker._sync_activation(redis, key, str(i), i > 1) for i in range(12)))
    assert not await worker._same_activation(redis, key, running)
    assert not await worker._sync_activation(redis, key, "0", True)
    assert await redis.get(key + ":disabled-through") == b"off"
    await asyncio.gather(*(worker._sync_activation(redis, key, str(i), True) for i in range(12)))
    assert not await worker._same_activation(redis, key, running)
    assert await redis.get(key + ":activation-version") == b"2"
    assert float(await redis.get(key + ":disabled-through")) > 0


async def test_pop_respects_worker_deadline_when_redis_clock_is_ahead(queue, monkeypatch):
    redis, key = queue
    now, _ = await redis.time()
    await redis.zadd(key + ":scheduled", {"8": now})
    # 与闸门使用同一时间源，否则毫秒级时差也能让同一工单连续弹出又放回。
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now - 0.1))
    assert not await worker._pop_due(redis, key)
    assert await redis.zcard(key + ":scheduled") == 1
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: now))
    assert (await worker._pop_due(redis, key))[0] == b"8:0"
