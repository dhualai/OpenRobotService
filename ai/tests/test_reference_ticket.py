"""工具面板「引用历史工单」：显式引用注入、清除语义、来源工单字段落库。

覆盖：
  - _apply_reference_ticket：引用成功/权限不足/0 清除/None 保持/同号复用
  - 快速提单草稿与常规提单草稿携带 source_ticket_id/title
  - 规划器上下文注入引用工单内容
  - API 表单参数解析
"""
import json
from unittest.mock import AsyncMock

import pytest

from ai.agents.AiDiagnosisPlatform import pipeline as pipeline_mod
from ai.agents.AiDiagnosisPlatform.pipeline import (
    AgentState,
    DiagnosisRequest,
    _build_quick_ticket_draft,
)


# ================================================================
# 显式引用注入
# ================================================================

@pytest.mark.asyncio
async def test_apply_reference_ticket_found(platform, make_state, make_request, monkeypatch):
    sid = "ref-found-1"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_id=42)
    lookup = AsyncMock(return_value=(
        "#42 二楼车不动\n状态：进行中\n提单人：张三\n车在二楼不动，重启无效"))
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)

    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    lookup.assert_awaited_once_with("42", "tester")
    assert state.ticket_ref_context.startswith("#42 二楼车不动")
    assert state.reference_ticket_id == 42
    assert state.reference_ticket_title == "二楼车不动"
    saved = (await platform._memory_manager.get_memory(sid)).metadata["agent_state"]
    assert saved["reference_ticket_id"] == 42
    assert saved["reference_ticket_title"] == "二楼车不动"
    assert saved["ticket_ref_context"].startswith("#42 ")


@pytest.mark.asyncio
async def test_apply_reference_ticket_reuses_same_context(platform, make_state, make_request, monkeypatch):
    sid = "ref-reuse-1"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_id=42)
    lookup = AsyncMock(return_value="#42 二楼车不动\n状态：进行中")
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)

    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)
    await platform._apply_reference_ticket(request, state, memory)
    assert lookup.await_count == 1


@pytest.mark.asyncio
async def test_apply_reference_ticket_permission_denied(platform, make_state, make_request, monkeypatch):
    sid = "ref-denied-1"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_id=99)
    lookup = AsyncMock(return_value="#99（权限不足：这张工单与当前用户无关，不能查看。)")
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)

    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    assert "权限不足" in state.ticket_ref_context
    assert state.reference_ticket_id is None
    assert state.reference_ticket_title == ""
    saved = (await platform._memory_manager.get_memory(sid)).metadata["agent_state"]
    assert saved["reference_ticket_id"] is None


@pytest.mark.asyncio
async def test_apply_reference_ticket_clear_zero(platform, make_state, make_request, monkeypatch):
    sid = "ref-clear-1"
    state = make_state(
        session_id=sid,
        ticket_ref_context="#42 二楼车不动\n状态：进行中",
        reference_ticket_id=42,
        reference_ticket_title="二楼车不动",
    )
    request = make_request(session_id=sid, reference_ticket_id=0)
    lookup = AsyncMock()
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)

    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    assert state.ticket_ref_context == ""
    assert state.reference_ticket_id is None
    assert state.reference_ticket_title == ""
    lookup.assert_not_called()
    saved = (await platform._memory_manager.get_memory(sid)).metadata["agent_state"]
    assert saved["ticket_ref_context"] == ""
    assert saved["reference_ticket_id"] is None


@pytest.mark.asyncio
async def test_apply_reference_ticket_none_keeps_state(platform, make_state, make_request, monkeypatch):
    sid = "ref-none-1"
    state = make_state(
        session_id=sid,
        ticket_ref_context="#42 二楼车不动",
        reference_ticket_id=42,
        reference_ticket_title="二楼车不动",
    )
    request = make_request(session_id=sid)  # reference_ticket_id 默认 None
    lookup = AsyncMock()
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)

    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    assert state.ticket_ref_context == "#42 二楼车不动"
    assert state.reference_ticket_id == 42
    lookup.assert_not_called()


@pytest.mark.asyncio
async def test_stream_entry_applies_reference_ticket(platform, make_state, make_request, monkeypatch):
    """真实流式入口：_agent_think_stream 开头即注入显式引用（先于任何分支）。"""
    lookup = AsyncMock(return_value="#42 二楼车不动\n状态：进行中")
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    sid = "ref-stream-entry"
    state = make_state(session_id=sid, phase="diagnosing", problem_summary="x")
    memory = await platform._memory_manager.get_memory(sid)
    request = make_request(session_id=sid, query="谢谢", reference_ticket_id=42)

    events = [e async for e in platform._agent_think_stream(request, state, memory)]
    assert lookup.await_count == 1
    assert state.ticket_ref_context.startswith("#42 二楼车不动")
    assert state.reference_ticket_id == 42
    assert state.reference_ticket_title == "二楼车不动"
    assert any(e.get("event") == "result" for e in events)


@pytest.mark.asyncio
async def test_diagnosis_oneshot_prompt_injects_reference_ticket(platform, make_state, make_request):
    """单轮诊断分支（无检索资料块）也必须看到引用工单上下文。"""
    captured = {}

    async def _stream(prompt="", system_prompt="", **kwargs):
        captured["prompt"] = prompt
        captured["system"] = system_prompt
        yield "回答"

    platform._llm_client.stream = _stream
    sid = "ref-oneshot-1"
    state = make_state(phase="diagnosing", problem_summary="x",
                       ticket_ref_context="#42 二楼车不动\n状态：进行中")
    memory = await platform._memory_manager.get_memory(sid)
    request = make_request(session_id=sid, query="这个单现在怎么样")

    events = [e async for e in platform._diagnosis_oneshot_branch(
        request, state, memory, "知识库资料")]
    assert "#42 二楼车不动" in captured["system"]
    assert any(e.get("event") == "result" for e in events)


# ================================================================
# 草稿/提单携带来源工单
# ================================================================

def test_quick_draft_carries_source_ticket():
    state = AgentState(session_id="s1", problem_summary="希望支持导出")
    state.quick_ticket = {"ticket_type": "feature", "summary": "希望支持导出"}
    state.reference_ticket_id = 42
    state.reference_ticket_title = "二楼车不动"
    draft = _build_quick_ticket_draft("s1", state, {"name": "客户A", "code": "1"})
    assert draft["source_ticket_id"] == 42
    assert draft["source_ticket_title"] == "二楼车不动"

    plain = AgentState(session_id="s2", problem_summary="x")
    plain.quick_ticket = {"ticket_type": "feature", "summary": "x"}
    plain_draft = _build_quick_ticket_draft("s2", plain, {"name": "客户A", "code": "1"})
    assert "source_ticket_id" not in plain_draft
    assert "source_ticket_title" not in plain_draft


@pytest.mark.asyncio
async def test_build_ticket_carries_source_ticket(platform, mock_llm, make_state):
    mock_llm.complete = AsyncMock(return_value=json.dumps({
        "type": "feature", "title": "支持导出", "description": "基于历史问题扩展",
    }, ensure_ascii=False))
    sid = "ref-build-1"
    memory = await platform._memory_manager.get_memory(sid)
    state = make_state(session_id=sid, problem_summary="支持导出")
    state.reference_ticket_id = 42
    state.reference_ticket_title = "二楼车不动"
    result = await platform._build_ticket(sid, state, memory)
    assert result["source_ticket_id"] == 42
    assert result["source_ticket_title"] == "二楼车不动"

    state2 = make_state(session_id="ref-build-2", problem_summary="支持导出")
    result2 = await platform._build_ticket("ref-build-2", state2, memory)
    assert "source_ticket_id" not in result2


@pytest.mark.asyncio
async def test_quick_branch_reference_preserves_context_and_writes_source(
        platform, make_state, make_request):
    """基于引用工单快速提扩展单：上下文不被新触发清空，草稿携带来源工单。"""
    sid = "ref-quick-1"
    state = make_state(session_id=sid)
    state.reference_ticket_id = 42
    state.reference_ticket_title = "二楼车不动"
    state.ticket_ref_context = "#42 二楼车不动\n状态：进行中"
    request = make_request(session_id=sid, query="基于这张单提个扩展需求",
                           reference_ticket_id=42)
    memory = await platform._memory_manager.get_memory(sid)

    events = [e async for e in platform._quick_ticket_branch(
        request, state, memory,
        quick_call={"ticket_type": "feature", "summary": "基于车不动问题增加导出"},
        project_hint={"name": "客户A", "code": "1"},
    )]
    review = next(e["data"] for e in events
                  if e["event"] == "status" and e["data"].get("stage") == "review")
    assert review["draft"]["source_ticket_id"] == 42
    assert review["draft"]["source_ticket_title"] == "二楼车不动"
    assert state.ticket_ref_context == "#42 二楼车不动\n状态：进行中"
    assert memory.metadata["ticket_draft"]["source_ticket_id"] == 42


# ================================================================
# 规划器上下文
# ================================================================

@pytest.mark.asyncio
async def test_planner_prompt_includes_reference_ticket(monkeypatch, make_state, make_request):
    seen = {}

    class _FakeLLM:
        async def complete_with_tools(self, **kwargs):
            seen["prompt"] = kwargs.get("prompt", "")
            return {"tool_calls": [
                {"name": "route", "arguments": {"intent": "ticket"}},
                {"name": "quick_ticket",
                 "arguments": {"ticket_type": "feature", "summary": "基于车不动问题增加导出"}},
            ]}

    async def _fake_get_intent_client():
        return _FakeLLM()

    import ai.core as ai_core
    monkeypatch.setattr(ai_core, "get_intent_client", _fake_get_intent_client)
    platform = pipeline_mod.AiDiagnosisPlatform.__new__(pipeline_mod.AiDiagnosisPlatform)
    state = make_state(ticket_ref_context="#42 二楼车不动\n状态：进行中")
    from ai.core.memory import SessionMemory
    memory = SessionMemory(session_id=state.session_id, turns=[], metadata={})
    request = make_request(query="基于这个工单提一个扩展需求", session_id=state.session_id)

    intent, plan = await platform._plan_tools(request, state, memory)
    assert intent == "ticket"
    assert "#42 二楼车不动" in seen["prompt"]
    assert "用户已引用这张历史工单" in seen["prompt"]
    assert "quick_ticket" in [n for n, _ in plan]


# ================================================================
# API 请求参数解析
# ================================================================

def test_parse_reference_ticket_id():
    from ai.api.router import _parse_reference_ticket_id
    assert _parse_reference_ticket_id("") is None
    assert _parse_reference_ticket_id("abc") is None
    assert _parse_reference_ticket_id("-1") is None
    assert _parse_reference_ticket_id("0") == 0
    assert _parse_reference_ticket_id(" 42 ") == 42


def test_diagnosis_request_reference_default():
    req = DiagnosisRequest(session_id="s", query="q")
    assert req.reference_ticket_id is None
