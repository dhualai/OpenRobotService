"""运行注册表：同工单同问题只跑一个；超期自动释放，不把入口锁死。"""
from __future__ import annotations

import asyncio
import time

import pytest

from ai.agents.AiTaskPlatform.runtime import run_registry


@pytest.fixture(autouse=True)
def _clean():
    run_registry.reset_for_tests()
    yield
    run_registry.reset_for_tests()


def test_same_ticket_same_question_deduped():
    r1, dup = run_registry.begin(ticket_id="1", question="车一直不动", kind="discuss")
    assert r1 is not None and dup is None

    # 空白与句末标点不影响判定
    r2, dup2 = run_registry.begin(ticket_id="1", question="  车一直不动。 ", kind="discuss")
    assert r2 is None
    assert dup2 is r1


def test_different_ticket_or_question_not_deduped():
    a, _ = run_registry.begin(ticket_id="1", question="同一句话")
    b, _ = run_registry.begin(ticket_id="2", question="同一句话")
    c, _ = run_registry.begin(ticket_id="1", question="另一个问题")
    assert {a.run_id, b.run_id, c.run_id}.__len__() == 3


def test_empty_question_or_ticket_not_deduped():
    a, _ = run_registry.begin(ticket_id="1", question="")
    b, dup_b = run_registry.begin(ticket_id="1", question="")
    c, _ = run_registry.begin(ticket_id="", question="问题")
    d, dup_d = run_registry.begin(ticket_id="", question="问题")
    assert dup_b is None and a.run_id != b.run_id
    assert dup_d is None and c.run_id != d.run_id


def test_finish_releases_dedupe_slot():
    r, _ = run_registry.begin(ticket_id="1", question="q")
    run_registry.finish(r.run_id, run_registry.STATUS_DONE)
    again, dup = run_registry.begin(ticket_id="1", question="q")
    assert dup is None
    assert again.run_id != r.run_id


def test_failed_run_also_releases_slot():
    r, _ = run_registry.begin(ticket_id="1", question="q")
    run_registry.finish(r.run_id, run_registry.STATUS_FAILED)
    _, dup = run_registry.begin(ticket_id="1", question="q")
    assert dup is None


def test_stale_run_auto_releases_slot():
    r, _ = run_registry.begin(ticket_id="1", question="q", ttl_s=0)
    assert r.status == run_registry.STATUS_RUNNING
    time.sleep(0.01)
    again, dup = run_registry.begin(ticket_id="1", question="q")
    assert dup is None
    assert again is not None
    assert r.status == run_registry.STATUS_STALE


def test_snapshot_only_lists_running_by_default():
    r, _ = run_registry.begin(ticket_id="1", question="q")
    assert [s["run_id"] for s in run_registry.snapshot()] == [r.run_id]
    run_registry.finish(r.run_id, run_registry.STATUS_DONE)
    assert run_registry.snapshot() == []
    assert [s["run_id"] for s in run_registry.snapshot(include_finished=True)] == [r.run_id]


def test_set_current_visible_to_lower_layers():
    r, _ = run_registry.begin(ticket_id="1", question="q")
    run_registry.set_current(r)
    assert run_registry.current_run() is r


def test_run_ids_unique_even_in_same_millisecond():
    a, _ = run_registry.begin(ticket_id="1", question="q1")
    b, _ = run_registry.begin(ticket_id="1", question="q2")
    assert a.run_id != b.run_id


def test_cancel_by_ticket_marks_cancelled_and_releases_slot():
    r, _ = run_registry.begin(ticket_id="1", question="q")
    cancelled = run_registry.cancel(ticket_id="1")
    assert [x.run_id for x in cancelled] == [r.run_id]
    assert r.status == run_registry.STATUS_CANCELLED
    # 取消后同问题可以立刻重新发起
    again, dup = run_registry.begin(ticket_id="1", question="q")
    assert dup is None and again is not None


def test_cancel_by_run_id_only_touches_that_run():
    a, _ = run_registry.begin(ticket_id="1", question="qa")
    b, _ = run_registry.begin(ticket_id="1", question="qb")
    got = run_registry.cancel(run_id=a.run_id)
    assert [x.run_id for x in got] == [a.run_id]
    assert b.status == run_registry.STATUS_RUNNING


def test_cancel_unknown_ticket_or_finished_run_is_noop():
    assert run_registry.cancel(ticket_id="nope") == []
    r, _ = run_registry.begin(ticket_id="1", question="q")
    run_registry.finish(r.run_id, run_registry.STATUS_DONE)
    assert run_registry.cancel(run_id=r.run_id) == []
    assert run_registry.cancel(ticket_id="1") == []


def test_cancel_actually_cancels_the_executing_task():
    async def go():
        started = asyncio.Event()

        async def work():
            run_registry.begin(ticket_id="1", question="q")
            started.set()
            await asyncio.sleep(10)

        task = asyncio.create_task(work())
        await started.wait()
        runs = run_registry.cancel(ticket_id="1")
        assert len(runs) == 1
        with pytest.raises(asyncio.CancelledError):
            await task
        return runs[0]

    run = asyncio.run(go())
    assert run.status == run_registry.STATUS_CANCELLED


def test_event_callback_failure_does_not_escape():
    r, _ = run_registry.begin(ticket_id="1", question="q")

    def boom(_ev):
        raise RuntimeError("boom")

    r.on_event = boom
    r.emit({"type": "host_wait"})  # 展示失败不能影响排查主流程
