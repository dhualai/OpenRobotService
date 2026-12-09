"""排查前置接线：discuss / diagnose 都把程序生成的排查块注入上下文。"""
from __future__ import annotations

import inspect

from ai.agents.AiTaskPlatform.handlers.diagnose_flow import DiagnoseFlow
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
