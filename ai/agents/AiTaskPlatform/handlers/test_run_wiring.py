"""运行登记接线：discuss / diagnose 入口先登记运行，重复提交直接返回。

discuss / diagnose 是超大方法，沿用仓库已有做法（test_discuss_usp_wiring.py）：
用源码结构断言钉住「入口登记 → 主体执行 → 收尾释放」这条接线。
"""
from __future__ import annotations

import inspect

from ai.agents.AiTaskPlatform.handlers.diagnose_flow import DiagnoseFlow
from ai.agents.AiTaskPlatform.handlers.discuss_flow import DiscussFlow


def test_discuss_entry_registers_run_and_short_circuits_duplicates():
    src = inspect.getsource(DiscussFlow.discuss)
    assert "run_registry.begin(" in src
    assert "run_registry.set_current(run)" in src
    assert "run_registry.finish(run.run_id, run_registry.STATUS_DONE)" in src
    assert "run_registry.finish(run.run_id, run_registry.STATUS_FAILED)" in src
    # 去重判断必须在进入排查主体之前
    assert src.index("if dup is not None") < src.index("_discuss_impl(")


def test_diagnose_entry_registers_run_with_sentinel_question():
    src = inspect.getsource(DiagnoseFlow.diagnose)
    assert 'question="__diagnose__"' in src
    assert "run_registry.begin(" in src
    assert "run_registry.finish(run.run_id, run_registry.STATUS_FAILED)" in src
    assert "_diagnose_impl(" in src


def test_cancel_endpoint_is_registered_and_cancels_by_ticket():
    import asyncio

    from ai.agents.AiTaskPlatform.runtime import run_registry
    from ai.api.router import TaskCancelRequest, task_agent_router, task_cancel

    paths = {getattr(r, "path", "") for r in task_agent_router.routes}
    assert "/api/ai/task/cancel" in paths

    class _Req:
        headers = {"Authorization": ""}

    async def go():
        run_registry.reset_for_tests()
        run, _ = run_registry.begin(ticket_id="1", question="q")
        hit = await task_cancel(TaskCancelRequest(task_id="1"), _Req())
        miss = await task_cancel(TaskCancelRequest(task_id="404"), _Req())
        return run, hit, miss

    try:
        run, hit, miss = asyncio.run(go())
    finally:
        run_registry.reset_for_tests()
    assert hit["code"] == 0
    assert hit["data"] == {"cancelled": True, "run_ids": [run.run_id]}
    assert miss["data"] == {"cancelled": False, "run_ids": []}


def test_host_queue_events_are_wired_into_progress():
    for body in (
        inspect.getsource(DiscussFlow._discuss_impl),
        inspect.getsource(DiagnoseFlow._diagnose_impl),
    ):
        assert 'ev.get("type") == "host_wait"' in body
        assert 'ev.get("type") == "host_acquired"' in body
        assert "run.on_event = " in body
