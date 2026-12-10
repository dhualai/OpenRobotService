"""排查前置接线：discuss / diagnose 都把程序生成的排查块注入上下文。"""
from __future__ import annotations

import asyncio
import inspect

from ai.agents.AiTaskPlatform.handlers.diagnose_flow import DiagnoseFlow, _merge_log_results
from ai.agents.AiTaskPlatform.handlers.discuss_flow import DiscussFlow
from ai.agents.AiTaskPlatform.prompts import DIAGNOSE_USER_TEMPLATE


def test_discuss_injects_investigation_block_and_filters_feature_caps():
    src = inspect.getsource(DiscussFlow._discuss_impl)
    assert "build_investigation_context(" in src
    assert "_investigation.render()" in src
    # 需求工单剔除日志与现场取证能力
    assert "_ticket_kind == \"feature\"" in src
    assert "_forensic_like" in src


def test_diagnose_template_has_investigation_placeholder():
    assert "{investigation_context}" in DIAGNOSE_USER_TEMPLATE


def test_diagnose_injects_investigation_block():
    src = inspect.getsource(DiagnoseFlow._diagnose_impl)
    assert "build_investigation_context(" in src
    assert "investigation_context=_investigation.render()" in src


def test_diagnose_keeps_successful_evidence_and_names_uncovered_logs():
    source = object()
    has_evidence, summary, primary = _merge_log_results(
        ["base.log", "robot.log", "map.log", "device.log"],
        [(True, "订单生成失败", source), OSError("read failed"), (False, "", None)],
    )
    assert has_evidence and primary is source
    assert "【日志文件: base.log】\n订单生成失败" in summary
    assert "【查询失败】robot.log" in summary
    assert "【证据不足】map.log" in summary
    assert "【未覆盖】受本轮文件数上限限制，未分析 1 份日志（device.log）" in summary


def test_diagnose_preserves_filename_for_single_log_evidence():
    found, summary, _ = _merge_log_results(
        ["attachments/robot.log"], [(True, "L27: 订单生成失败", None)]
    )
    assert found
    assert summary == "【日志文件: robot.log】\nL27: 订单生成失败"


def test_concurrent_diagnoses_keep_history_in_each_run():
    class Flow(DiagnoseFlow):
        def _build_query(self, context):
            return context

        async def _retrieve_task_resolutions(self, query):
            return f"history from {query}"

    async def run():
        flow = Flow()
        a_finished = asyncio.Event()
        b_finished = asyncio.Event()

        async def load_a():
            history = await flow._diag_load_history("A")
            a_finished.set()
            await b_finished.wait()
            return history

        async def load_b():
            await a_finished.wait()
            history = await flow._diag_load_history("B")
            b_finished.set()
            return history

        return await asyncio.gather(load_a(), load_b())

    assert asyncio.run(run()) == [(True, "history from A"), (True, "history from B")]
