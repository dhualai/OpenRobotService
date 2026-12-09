"""主机排队闸门：同主机串行且 FIFO，不同主机并行，排队状态挂到当前运行。"""
from __future__ import annotations

import asyncio

import pytest

from ai.agents.AiTaskPlatform.runtime import run_registry
from ai.agents.AiTaskPlatform.server_pull import host_lock, host_queue


@pytest.fixture(autouse=True)
def _clean():
    host_queue.reset_all()
    run_registry.reset_for_tests()
    yield
    host_queue.reset_all()
    run_registry.reset_for_tests()


def test_same_host_fifo_single_holder():
    order: list[tuple[str, str]] = []

    async def worker(name: str, gate):
        async with gate:
            order.append(("in", name))
            await asyncio.sleep(0.01)
            order.append(("out", name))

    async def go():
        gate = host_queue.gate_for("10.0.0.1", 22)
        tasks = []
        for name in ("a", "b", "c"):
            tasks.append(asyncio.create_task(worker(name, gate)))
            await asyncio.sleep(0)  # 让当前任务先拿到名额 / 入队
        assert gate.snapshot()["waiting"] >= 1
        await asyncio.gather(*tasks)
        return gate

    gate = asyncio.run(go())
    assert order == [
        ("in", "a"), ("out", "a"),
        ("in", "b"), ("out", "b"),
        ("in", "c"), ("out", "c"),
    ]
    assert gate.snapshot()["busy"] is False


def test_different_hosts_run_concurrently():
    state = {"n": 0, "max": 0}

    async def hold(gate):
        async with gate:
            state["n"] += 1
            state["max"] = max(state["max"], state["n"])
            await asyncio.sleep(0.02)
            state["n"] -= 1

    async def go():
        await asyncio.gather(
            hold(host_queue.gate_for("h1")),
            hold(host_queue.gate_for("h2")),
        )

    asyncio.run(go())
    assert state["max"] == 2, "不同主机不应互相阻塞"


def test_cancel_while_waiting_does_not_block_queue():
    async def go():
        gate = host_queue.gate_for("h")
        release_evt = asyncio.Event()

        async def holder():
            async with gate:
                await release_evt.wait()

        async def waiter():
            async with gate:
                pass

        h = asyncio.create_task(holder())
        await asyncio.sleep(0)
        w1 = asyncio.create_task(waiter())
        w2 = asyncio.create_task(waiter())
        await asyncio.sleep(0)
        assert gate.snapshot()["waiting"] == 2

        w1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await w1
        assert gate.snapshot()["waiting"] == 1, "取消的等待者必须从队列里摘掉"

        release_evt.set()
        await asyncio.gather(h, w2)
        return gate

    gate = asyncio.run(go())
    assert gate.snapshot()["busy"] is False
    assert gate.snapshot()["waiting"] == 0


def test_cancel_right_after_promotion_releases_host():
    async def go():
        gate = host_queue.gate_for("h")
        await gate.acquire()  # 本任务持有
        waiting = asyncio.create_task(gate.acquire())
        await asyncio.sleep(0)  # 第二个入队
        gate.release()  # 名额交给 waiting，但它还没恢复执行
        waiting.cancel()  # 拿到名额同时被取消
        with pytest.raises(asyncio.CancelledError):
            await waiting
        return gate

    gate = asyncio.run(go())
    assert gate.snapshot()["busy"] is False, "取消时必须归还名额，否则该主机永远锁死"
    assert gate.snapshot()["waiting"] == 0


def test_wait_timeout_raises_and_leaves_no_waiter():
    async def go():
        gate = host_queue.gate_for("h")
        await gate.acquire()
        try:
            with pytest.raises(host_queue.HostQueueTimeout):
                await gate.acquire(wait_timeout=0.01)
        finally:
            gate.release()
        return gate

    gate = asyncio.run(go())
    assert gate.snapshot()["waiting"] == 0
    assert gate.snapshot()["busy"] is False


def test_wait_and_acquire_events_reach_current_run():
    events: list[dict] = []
    run, _ = run_registry.begin(ticket_id="1", question="q", kind="test")
    run.on_event = events.append
    run_registry.set_current(run)

    async def go():
        gate = host_queue.gate_for("h")
        await gate.acquire()  # 立即拿到 → host_acquired
        task = asyncio.create_task(gate.acquire())
        await asyncio.sleep(0)  # 第二个进入排队 → host_wait
        assert events[-1]["type"] == "host_wait"
        assert events[-1]["position"] == 1
        gate.release()
        await task

    asyncio.run(go())
    assert [e["type"] for e in events] == ["host_acquired", "host_wait", "host_acquired"]


def test_wait_timeout_message_and_event():
    events: list[dict] = []
    run, _ = run_registry.begin(ticket_id="1", question="q", kind="test")
    run.on_event = events.append
    run_registry.set_current(run)

    async def go():
        gate = host_queue.gate_for("h")
        await gate.acquire()  # 本任务持有，第二次进入排队
        try:
            with pytest.raises(host_queue.HostQueueTimeout) as ei:
                await gate.acquire(wait_timeout=0.01)
            return ei.value
        finally:
            gate.release()

    err = asyncio.run(go())
    # 产品口径：说清是排队超时、本次没取证、可以稍后重试
    assert "排队超时" in str(err)
    assert "本次现场取证没有执行" in str(err)
    assert "稍后重试" in str(err)
    assert events[-1]["type"] == "host_wait_timeout"
    assert "ahead" in events[-1] and "timeout" in events[-1]


def test_default_timeout_comes_from_config(monkeypatch):
    from ai import config as ai_config

    monkeypatch.setattr(ai_config, "host_queue_wait_timeout", lambda: 0)
    assert host_queue._resolve_wait_timeout(None) is None  # ≤0 = 不限
    monkeypatch.setattr(ai_config, "host_queue_wait_timeout", lambda: 42)
    assert host_queue._resolve_wait_timeout(None) == 42
    assert host_queue._resolve_wait_timeout(5) == 5


def test_host_lock_shim_returns_same_gate():
    async def go():
        return host_lock.lock_for("h", 22) is host_queue.gate_for("h", 22)

    assert asyncio.run(go()) is True
