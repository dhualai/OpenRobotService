# -*- coding: utf-8 -*-
"""工具过程提示文案：并行知识库检索 + 其他工具时不能只显示工单查询。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import ai.agents.AiDiagnosisPlatform.pipeline as pm


def test_plan_tool_status_combines_kb_and_history_tickets():
    plan = [
        ("search_kb", {"query": "跨楼层移动任务未给电梯下发任务排查"}),
        ("search_history_tickets", {"query": "跨楼层任务未下发电梯任务 电梯不响应"}),
    ]
    assert pm._plan_tool_status(plan) == ("search_history_tickets", "检索知识库并查询历史工单中…")


@pytest.mark.parametrize(
    "plan,expected",
    [
        (
            [("search_kb", {}), ("lookup_ticket", {})],
            ("lookup_ticket", "检索知识库并查询工单信息中…"),
        ),
        (
            [("search_kb", {}), ("list_user_projects", {})],
            ("list_user_projects", "检索知识库并查询项目信息中…"),
        ),
        (
            [("search_kb", {}), ("project_disambiguate", {})],
            ("project_disambiguate", "检索知识库并确认项目中…"),
        ),
    ],
)
def test_plan_tool_status_combines_kb_with_other_labeled_tools(plan, expected):
    assert pm._plan_tool_status(plan) == expected


def test_plan_tool_status_single_tools_unchanged():
    assert pm._plan_tool_status([("search_history_tickets", {"query": "x"})]) == (
        "search_history_tickets",
        "查询历史工单中…",
    )
    assert pm._plan_tool_status([("lookup_ticket", {"ticket_no": 1})]) == ("lookup_ticket", "查询工单信息中…")
    # search_kb 单独不产生 tool_running 文案，继续由 retrieving 统一显示
    assert pm._plan_tool_status([("search_kb", {"query": "x"})]) == ("", "")
    assert pm._plan_tool_status([]) == ("", "")
    assert pm._plan_tool_status(None) == ("", "")


@pytest.mark.asyncio
async def test_pipeline_emits_combined_label_for_parallel_kb_and_history(monkeypatch):
    memory = SimpleNamespace(
        session_id="sess-combined-status",
        turns=[],
        metadata={"agent_state": {"attachments": []}},
    )

    class _MemoryManager:
        max_turns = 20

        async def add_turn(self, sid, role, content):
            memory.turns.append({"role": role, "content": content})
            return memory

        async def get_memory(self, sid):
            return memory

        async def save_memory(self, mem):
            return None

    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()
    pipeline._kb_image_allowlist = {}
    pipeline._vehicle_manuals = {}
    pipeline._retrieval_cache = {}

    async def _fake_plan(request, state, mem):
        return (
            "diagnosis",
            [
                ("search_kb", {"query": "跨楼层移动任务未给电梯下发任务排查"}),
                ("search_history_tickets", {"query": "跨楼层任务未下发电梯任务 电梯不响应"}),
            ],
        )

    pipeline._plan_tools = _fake_plan
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    request = pm.DiagnosisRequest(
        session_id="sess-combined-status",
        query="跨楼层移动任务未给电梯下发任务如何排查",
        created_by="alice",
    )
    state = pm.AgentState(session_id="sess-combined-status")
    agen = pipeline._agent_think_stream(request, state, memory)
    tool_status = None
    try:
        async for event in agen:
            if event["event"] == "status" and event["data"].get("stage") == "tool_running":
                tool_status = event["data"]
                break
    finally:
        await agen.aclose()
    assert tool_status == {
        "stage": "tool_running",
        "tool": "search_history_tickets",
        "label": "检索知识库并查询历史工单中…",
    }
