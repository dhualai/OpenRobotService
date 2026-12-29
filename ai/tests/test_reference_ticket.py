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
    lookup = AsyncMock(return_value=("#42 二楼车不动\n状态：进行中\n提单人：张三\n车在二楼不动，重启无效"))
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
    state = make_state(
        phase="diagnosing", problem_summary="x", ticket_ref_context="#42 二楼车不动\n状态：进行中"
    )
    memory = await platform._memory_manager.get_memory(sid)
    request = make_request(session_id=sid, query="这个单现在怎么样")

    events = [e async for e in platform._diagnosis_oneshot_branch(request, state, memory, "知识库资料")]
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
    mock_llm.complete = AsyncMock(
        return_value=json.dumps(
            {
                "type": "feature",
                "title": "支持导出",
                "description": "基于历史问题扩展",
            },
            ensure_ascii=False,
        )
    )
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
async def test_quick_branch_reference_preserves_context_and_writes_source(platform, make_state, make_request):
    """基于引用工单快速提扩展单：上下文不被新触发清空，草稿携带来源工单。"""
    sid = "ref-quick-1"
    state = make_state(session_id=sid)
    state.reference_ticket_id = 42
    state.reference_ticket_title = "二楼车不动"
    state.ticket_ref_context = "#42 二楼车不动\n状态：进行中"
    request = make_request(session_id=sid, query="基于这张单提个扩展需求", reference_ticket_id=42)
    memory = await platform._memory_manager.get_memory(sid)

    events = [
        e
        async for e in platform._quick_ticket_branch(
            request,
            state,
            memory,
            quick_call={"ticket_type": "feature", "summary": "基于车不动问题增加导出"},
            project_hint={"name": "客户A", "code": "1"},
        )
    ]
    review = next(e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "review")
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
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "ticket"}},
                    {
                        "name": "quick_ticket",
                        "arguments": {"ticket_type": "feature", "summary": "基于车不动问题增加导出"},
                    },
                ]
            }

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
    assert "用户已引用以下历史工单" in seen["prompt"]
    assert "多张" in seen["prompt"]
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


# ================================================================
# 多工单引用（v1 最多 3 张）
# ================================================================


@pytest.mark.asyncio
async def test_apply_reference_tickets_multi(platform, make_state, make_request, monkeypatch):
    sid = "ref-multi-1"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_ids=[42, 43])

    async def _lookup(ref_text, created_by="", **kwargs):
        rid = int(ref_text)
        return f"#{rid} 工单{rid}\n状态：待处理\n描述{rid}"

    lookup = AsyncMock(side_effect=_lookup)
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    assert lookup.await_count == 2
    for call in lookup.await_args_list:
        assert call.kwargs.get("max_chars") == pipeline_mod._MULTI_REF_SUMMARY_CHARS
        assert call.kwargs.get("include_flow_guide") is False
    assert "#42 工单42" in state.ticket_ref_context
    assert "#43 工单43" in state.ticket_ref_context
    assert state.ticket_ref_context.index("#42 ") < state.ticket_ref_context.index("#43 ")
    assert pipeline_mod._TICKET_FLOW_GUIDE in state.ticket_ref_context
    assert len(state.ticket_ref_context) <= pipeline_mod._MULTI_REF_TOTAL_CHARS
    assert [e["id"] for e in state.reference_tickets] == [42, 43]
    assert [e["title"] for e in state.reference_tickets] == ["工单42", "工单43"]
    assert state.reference_ticket_id == 42
    assert state.reference_ticket_title == "工单42"
    saved = (await platform._memory_manager.get_memory(sid)).metadata["agent_state"]
    assert [e["id"] for e in saved["reference_tickets"]] == [42, 43]
    assert saved["reference_ticket_id"] == 42

    # 同一组引用再次发送：复用已缓存上下文，不重复查库
    await platform._apply_reference_ticket(request, state, memory)
    assert lookup.await_count == 2


@pytest.mark.asyncio
async def test_apply_reference_tickets_partial_permission_denied(
    platform, make_state, make_request, monkeypatch
):
    sid = "ref-multi-2"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_ids=[42, 99])

    async def _lookup(ref_text, created_by="", **kwargs):
        rid = int(ref_text)
        if rid == 99:
            return "#99（权限不足：这张工单与当前用户无关，不能查看。请直接告知用户...）"
        return "#42 二楼车不动\n状态：进行中"

    lookup = AsyncMock(side_effect=_lookup)
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)

    assert "#42 二楼车不动" in state.ticket_ref_context
    assert "权限不足" in state.ticket_ref_context
    assert [e["id"] for e in state.reference_tickets] == [42]
    assert state.reference_ticket_id == 42
    assert state.reference_ticket_title == "二楼车不动"


@pytest.mark.asyncio
async def test_apply_reference_tickets_all_denied(platform, make_state, make_request, monkeypatch):
    sid = "ref-multi-3"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_ids=[99])
    lookup = AsyncMock(return_value="#99（权限不足：这张工单与当前用户无关，不能查看。）")
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)
    assert "权限不足" in state.ticket_ref_context
    assert state.reference_tickets == []
    assert state.reference_ticket_id is None
    assert state.reference_ticket_title == ""


@pytest.mark.asyncio
async def test_apply_reference_tickets_limit_3(platform, make_state, make_request, monkeypatch):
    sid = "ref-multi-4"
    state = make_state(session_id=sid)
    request = make_request(session_id=sid, reference_ticket_ids=[1, 2, 3, 4])

    async def _lookup(ref_text, created_by="", **kwargs):
        rid = int(ref_text)
        return f"#{rid} 工单{rid}\n状态：待处理"

    lookup = AsyncMock(side_effect=_lookup)
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)
    assert lookup.await_count == 3
    assert [e["id"] for e in state.reference_tickets] == [1, 2, 3]
    assert "#4 工单4" not in state.ticket_ref_context


@pytest.mark.asyncio
async def test_clear_reference_tickets_empty_list(platform, make_state, make_request, monkeypatch):
    sid = "ref-multi-clear"
    state = make_state(
        session_id=sid,
        ticket_ref_context="#42 甲\n\n#43 乙",
        reference_tickets=[
            {"id": 42, "title": "甲", "context": "#42 甲"},
            {"id": 43, "title": "乙", "context": "#43 乙"},
        ],
        reference_ticket_id=42,
        reference_ticket_title="甲",
    )
    request = make_request(session_id=sid, reference_ticket_ids=[])
    lookup = AsyncMock()
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)
    assert state.ticket_ref_context == ""
    assert state.reference_tickets == []
    assert state.reference_ticket_id is None
    assert state.reference_ticket_title == ""
    lookup.assert_not_called()
    saved = (await platform._memory_manager.get_memory(sid)).metadata["agent_state"]
    assert saved["reference_tickets"] == []


def test_reference_source_fields_multi_and_legacy():
    state = AgentState(session_id="s-multi")
    state.reference_tickets = [
        {"id": 42, "title": "二楼车不动", "context": "#42 二楼车不动"},
        {"id": 43, "title": "希望支持导出", "context": "#43 希望支持导出"},
    ]
    fields = pipeline_mod._reference_source_fields(state)
    assert fields["source_ticket_id"] == 42
    assert fields["source_ticket_title"] == "二楼车不动"
    assert fields["source_ticket_ids"] == [42, 43]
    assert fields["source_ticket_titles"] == ["二楼车不动", "希望支持导出"]

    legacy = AgentState(session_id="s-legacy", reference_ticket_id=7, reference_ticket_title="旧单")
    lf = pipeline_mod._reference_source_fields(legacy)
    assert lf["source_ticket_id"] == 7
    assert lf["source_ticket_ids"] == [7]
    assert lf["source_ticket_title"] == "旧单"


def test_render_ticket_ref_summary_keeps_newest_comments():
    class _Status:
        value = "in_progress"

    class _C:
        def __init__(self, who, content):
            self.created_by = who
            self.content = content

    class _T:
        id = 42
        title = "二楼车不动"
        status = _Status()
        created_by = "u1"
        assigned_to = "u2"
        description = "描述" * 80
        # ORM 顺序：新 → 旧
        comments = [
            _C("u1", "最新评论" + "甲" * 80),
            _C("u2", "中间评论" + "乙" * 80),
            _C("u1", "很旧评论" + "丙" * 80),
        ]

    out = pipeline_mod._render_ticket_ref_summary(
        _T(),
        {"u1": "张三", "u2": "李工"},
        max_chars=350,
        desc_chars=120,
        comment_chars=80,
        include_flow_guide=False,
    )
    assert len(out) <= 350
    assert "最新评论" in out
    assert "中间评论" in out
    assert "很旧评论" not in out
    assert out.index("中间评论") < out.index("最新评论")


def test_parse_reference_ticket_ids():
    from ai.api.router import _parse_reference_ticket_ids

    assert _parse_reference_ticket_ids("") is None
    assert _parse_reference_ticket_ids("abc") is None
    assert _parse_reference_ticket_ids("0") == []
    assert _parse_reference_ticket_ids("[]") == []
    assert _parse_reference_ticket_ids(" 42 ") == [42]
    assert _parse_reference_ticket_ids("#123, 124,123") == [123, 124]
    assert _parse_reference_ticket_ids("1,2,3,4") == [1, 2, 3]


def test_diagnosis_request_reference_ids_default():
    req = DiagnosisRequest(session_id="s", query="q", reference_ticket_ids=[1, 2])
    assert req.reference_ticket_ids == [1, 2]
    assert DiagnosisRequest(session_id="s", query="q").reference_ticket_ids is None


def test_qa_ask_request_accepts_reference_ticket_ids():
    from ai.api.router import QAAskRequest

    req = QAAskRequest(session_id="s", query="q", reference_ticket_ids=[10, 20])
    assert req.reference_ticket_ids == [10, 20]
    assert QAAskRequest(session_id="s", query="q").reference_ticket_ids is None


def test_agent_state_reference_tickets_roundtrip_and_legacy():
    class _Mem:
        metadata = {}

    state = AgentState(
        session_id="s-rt",
        ticket_ref_context="#42 甲\n\n#43 乙",
        reference_tickets=[
            {"id": 42, "title": "甲", "context": "#42 甲"},
            {"id": 43, "title": "乙", "context": "#43 乙"},
        ],
        reference_ticket_id=42,
        reference_ticket_title="甲",
    )
    pipeline_mod._save_agent_state(_Mem(), state)
    loaded = pipeline_mod._load_agent_state(_Mem.metadata)
    assert [e["id"] for e in loaded.reference_tickets] == [42, 43]
    assert loaded.reference_ticket_id == 42
    assert loaded.reference_ticket_title == "甲"

    legacy_meta = {
        "session_id": "s-legacy",
        "phase": "idle",
        "ticket_ref_context": "#7 旧单\n状态：待处理",
        "reference_ticket_id": 7,
        "reference_ticket_title": "旧单",
    }
    legacy = pipeline_mod._load_agent_state({"agent_state": legacy_meta})
    assert legacy.reference_ticket_id == 7
    assert legacy.reference_ticket_title == "旧单"
    assert legacy.reference_tickets[0]["id"] == 7
    assert legacy.reference_tickets[0]["context"].startswith("#7 旧单")


@pytest.mark.asyncio
async def test_diagnosis_oneshot_prompt_injects_multi_reference_tickets(platform, make_state, make_request):
    captured = {}

    async def _stream(prompt="", system_prompt="", **kwargs):
        captured["system"] = system_prompt
        yield "回答"

    platform._llm_client.stream = _stream
    sid = "ref-oneshot-multi"
    state = make_state(
        phase="diagnosing",
        problem_summary="x",
        ticket_ref_context="#42 甲\n状态：进行中\n\n#43 乙\n状态：待处理",
        reference_tickets=[
            {"id": 42, "title": "甲", "context": "#42 甲"},
            {"id": 43, "title": "乙", "context": "#43 乙"},
        ],
        reference_ticket_id=42,
        reference_ticket_title="甲",
    )
    memory = await platform._memory_manager.get_memory(sid)
    request = make_request(session_id=sid, query="对比这两张单")
    events = [e async for e in platform._diagnosis_oneshot_branch(request, state, memory, "知识库资料")]
    system = captured["system"]
    assert "#42 甲" in system and "#43 乙" in system
    assert "可能有多张" in system
    assert any(e.get("event") == "result" for e in events)


@pytest.mark.asyncio
async def test_stream_entry_applies_multi_reference_tickets(platform, make_state, make_request, monkeypatch):
    """真实流式入口：多引用列表在分支路由前注入 state 并持久化。"""

    async def _lookup(ref_text, created_by="", **kwargs):
        rid = int(ref_text)
        return f"#{rid} 工单{rid}\n状态：待处理"

    lookup = AsyncMock(side_effect=_lookup)
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    sid = "ref-stream-multi"
    state = make_state(session_id=sid, phase="diagnosing", problem_summary="x")
    memory = await platform._memory_manager.get_memory(sid)
    request = make_request(session_id=sid, query="谢谢", reference_ticket_ids=[42, 43])

    events = [e async for e in platform._agent_think_stream(request, state, memory)]
    assert lookup.await_count == 2
    assert [e["id"] for e in state.reference_tickets] == [42, 43]
    assert "#42 工单42" in state.ticket_ref_context
    assert "#43 工单43" in state.ticket_ref_context
    assert state.reference_ticket_id == 42
    assert any(e.get("event") == "result" for e in events)


@pytest.mark.asyncio
async def test_multi_reference_requeries_oversized_cached_single_summary(
    platform, make_state, make_request, monkeypatch
):
    """先单选长摘要、再扩成多选：超 900 字的旧单块重查，避免挤掉后续工单。"""
    sid = "ref-multi-resize"
    long_ctx = "#42 长摘要\n" + "内容" * 700
    state = make_state(
        session_id=sid,
        ticket_ref_context=long_ctx,
        reference_tickets=[{"id": 42, "title": "长摘要", "context": long_ctx}],
        reference_ticket_id=42,
        reference_ticket_title="长摘要",
    )
    request = make_request(session_id=sid, reference_ticket_ids=[42, 43])

    async def _lookup(ref_text, created_by="", **kwargs):
        rid = int(ref_text)
        return f"#{rid} 短摘要{rid}\n状态：待处理"

    lookup = AsyncMock(side_effect=_lookup)
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    memory = await platform._memory_manager.get_memory(sid)
    await platform._apply_reference_ticket(request, state, memory)
    assert lookup.await_count == 2
    blocks = [c for c in lookup.await_args_list if c.args[0] == "42"]
    assert blocks and blocks[0].kwargs.get("max_chars") == pipeline_mod._MULTI_REF_SUMMARY_CHARS
    assert state.ticket_ref_context.startswith("#42 短摘要42")
    assert "#43 短摘要43" in state.ticket_ref_context
    assert len(state.ticket_ref_context) <= pipeline_mod._MULTI_REF_TOTAL_CHARS
