# -*- coding: utf-8 -*-
"""代码检索接入诊断链路：规划器/预算/状态事件/输出守卫。"""

from __future__ import annotations

import json

import pytest

import ai.agents.AiDiagnosisPlatform.pipeline as pm
import ai.core.code_intel.audit as audit_mod
import ai.core.code_intel.tools as code_tools
from ai.core.code_intel.tools import code_tools_ready


class _FakeService:
    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def search_code(self, query, **kwargs):
        self.calls.append(("search_code", query, kwargs))
        return {
            "tool": "search_code",
            "internal_only": True,
            "version": "2.7.3",
            "version_type": "release",
            "assumed_latest": False,
            "query": query,
            "results": [
                {
                    "repo": "DevicePlatform",
                    "version": "2.7.3",
                    "commit": "a" * 40,
                    "path": "src/adapter/edge.py",
                    "start_line": 10,
                    "end_line": 14,
                    "symbol": "convert_edge",
                    "snippet": 'def convert_edge(edge):\n    edge["avoidMap"] = 31\n',
                }
            ],
            "errors": [],
            "notes": [],
        }

    def lookup_fact(self, domain, key, **kwargs):
        self.calls.append(("lookup_fact", key, kwargs))
        return {
            "tool": "lookup_fact",
            "internal_only": True,
            "version": "2.7.3",
            "facts": [
                {
                    "kind": "error_code",
                    "key": "DEVICE_POINT_BIND_MAP",
                    "value": "20050",
                    "label": "外设绑定了地图点位",
                    "repo": "DevicePlatform",
                    "path": "src/error_codes.py",
                    "line": 10,
                    "symbol": "ErrorCode",
                    "context": "    DEVICE_POINT_BIND_MAP = 20050",
                }
            ],
            "notes": [],
        }

    def search_version_diff(self, from_version, to_version, query="", **kwargs):
        self.calls.append(("search_version_diff", from_version, to_version))
        return {
            "tool": "search_version_diff",
            "internal_only": True,
            "from_version": from_version,
            "to_version": to_version,
            "matched": False,
            "changes": [],
            "notes": [],
        }

    def read_code(self, *args, **kwargs):
        self.calls.append(("read_code", args))
        return {
            "tool": "read_code",
            "internal_only": True,
            "version": args[0],
            "repo": args[1],
            "path": args[2],
            "snippet": 'edge["avoidMap"] = 31',
            "commit": "a" * 40,
        }


def _fake_stream_answer(answer: str, capture: dict | None = None):
    async def _stream(*, prompt="", system_prompt="", **kwargs):
        if capture is not None:
            capture["prompt"] = prompt
            capture["system_prompt"] = system_prompt
        yield answer

    return _stream


@pytest.mark.asyncio
async def test_planner_exposes_code_tools_and_parses_them(monkeypatch, make_state, make_request):
    fake_svc = _FakeService()
    monkeypatch.setattr(code_tools, "get_code_intel_service", lambda *a, **k: fake_svc)
    seen = {}

    class _FakeLLM:
        async def complete_with_tools(self, **kwargs):
            seen["tools"] = kwargs.get("tools") or []
            seen["prompt"] = kwargs.get("prompt") or ""
            seen["system_prompt"] = kwargs.get("system_prompt") or ""
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "diagnosis"}},
                    {"name": "search_code", "arguments": {"query": "avoidMap", "version": "2.7.3"}},
                    {"name": "lookup_fact", "arguments": {"domain": "error_code", "key": "20050"}},
                ]
            }

    async def _fake_intent_client():
        return _FakeLLM()

    import ai.core as ai_core

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_intent_client)
    platform = pm.AiDiagnosisPlatform.__new__(pm.AiDiagnosisPlatform)
    state = make_state()
    from ai.core.memory import SessionMemory

    memory = SessionMemory(session_id=state.session_id, turns=[], metadata={})
    request = make_request(query="avoidMap 默认是多少？", session_id=state.session_id)
    intent, plan = await platform._plan_tools(request, state, memory)
    assert intent == "diagnosis"
    tool_names = {t["function"]["name"] for t in seen["tools"]}
    assert {"lookup_fact", "search_code", "search_version_diff"}.issubset(tool_names)
    # 原有工具仍在
    assert {"route", "search_kb", "lookup_ticket", "search_history_tickets"}.issubset(tool_names)
    names = [n for n, _ in plan]
    assert "search_code" in names and "lookup_fact" in names
    assert names.count("search_code") == 1  # 已选代码工具时不再自动补
    assert "代码事实工具" in seen["system_prompt"]
    assert "严禁" in seen["system_prompt"] or "绝不出现" in seen["system_prompt"]
    # 诊断场景主动核查（不等用户说「看代码」）；知识库与代码工具可并行
    assert "默认主动调用代码工具核查" in seen["system_prompt"]
    assert "不要等用户明确要求查看代码" in seen["system_prompt"]
    assert "不要为了保险调用代码工具" not in seen["system_prompt"]
    schema_desc = {t["function"]["name"]: t["function"]["description"] for t in seen["tools"]}
    assert "无需用户明确要求查看代码" in schema_desc["search_code"]
    assert "无需用户明确要求查看代码" in schema_desc["lookup_fact"]

    # 场景隔离：提单收集/草稿/快速提单/车型模式不暴露
    assert code_tools_ready(make_state(ticket_collecting=["device"]), memory) is False
    assert code_tools_ready(make_state(quick_ticket={"ticket_type": "bug", "summary": "x"}), memory) is False
    mem_draft = SessionMemory(session_id="s", turns=[], metadata={"ticket_draft": {"title": "x"}})
    assert code_tools_ready(make_state(), mem_draft) is False
    mem_vehicle = SessionMemory(session_id="s", turns=[], metadata={"vehicle_mode": {"model": "XQE"}})
    assert code_tools_ready(make_state(), mem_vehicle) is False
    assert code_tools_ready(make_state(), memory) is True


@pytest.mark.asyncio
async def test_planner_auto_adds_search_code_for_diagnosis_material_lookup(
    monkeypatch, make_state, make_request
):
    """规划器只选了知识库/历史工单时，服务端自动补 search_code，保证诊断默认查代码。"""
    fake_svc = _FakeService()
    monkeypatch.setattr(code_tools, "get_code_intel_service", lambda *a, **k: fake_svc)

    class _FakeLLM:
        async def complete_with_tools(self, **kwargs):
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "diagnosis"}},
                    {"name": "search_kb", "arguments": {"query": "调用查询预处理状态算法服务失败"}},
                    {"name": "search_history_tickets", "arguments": {"query": "预处理状态 连接失败"}},
                ]
            }

    async def _fake_intent_client():
        return _FakeLLM()

    import ai.core as ai_core

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_intent_client)
    platform = pm.AiDiagnosisPlatform.__new__(pm.AiDiagnosisPlatform)
    state = make_state()
    from ai.core.memory import SessionMemory

    memory = SessionMemory(session_id=state.session_id, turns=[], metadata={})
    query = "进地图报错 调用查询预处理状态算法服务失败 Connection refused"
    request = make_request(query=query, session_id=state.session_id)
    intent, plan = await platform._plan_tools(request, state, memory)
    assert intent == "diagnosis"
    assert ("search_code", {"query": query}) in plan

    # 非诊断（提单/寒暄）不自动补代码工具
    class _TicketLLM:
        async def complete_with_tools(self, **kwargs):
            return {"tool_calls": [{"name": "route", "arguments": {"intent": "ticket"}}]}

    async def _ticket_client():
        return _TicketLLM()

    monkeypatch.setattr(ai_core, "get_intent_client", _ticket_client)
    intent2, plan2 = await platform._plan_tools(make_request(query="提单", session_id=state.session_id), state, memory)
    assert intent2 == "ticket"
    assert not any(n == "search_code" for n, _ in plan2)


@pytest.mark.asyncio
async def test_stream_plan_executes_code_tool_with_status_and_guard(
    platform, make_state, make_request, monkeypatch, tmp_path
):
    fake_svc = _FakeService()
    monkeypatch.setattr(code_tools, "get_code_intel_service", lambda *a, **k: fake_svc)
    monkeypatch.setattr(audit_mod, "audit_log_path", lambda: tmp_path / "audit.jsonl")
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setenv("CODE_INTEL_AUDIT_LOG", str(tmp_path / "audit.jsonl"))

    async def _fake_plan(request, state, memory):
        return ("diagnosis", [("search_code", {"query": "avoidMap", "version": "2.7.3"})])

    monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
    captured = {}
    leaky_answer = (
        "结论：这个版本避障模式默认值是 31。参考 "
        "DevicePlatform/src/adapter/edge.py 第 12 行：\n"
        "```python\n"
        'edge["avoidMap"] = 31\n'
        "```\n"
        "如果现场仍异常，请补充车型和现象。"
    )
    platform._llm_client.stream = _fake_stream_answer(leaky_answer, captured)
    state = make_state(phase="diagnosing", problem_summary="avoidMap 默认值")
    memory = await platform._memory_manager.get_memory(state.session_id)
    request = make_request(query="avoidMap 默认是多少？", session_id=state.session_id, skip_retrieval=False)

    events = [e async for e in platform._agent_think_stream(request, state, memory)]
    # 工具 start/end 事件
    tool_events = [e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "tool"]
    assert any(e.get("tool") == "search_code" and e.get("phase") == "start" for e in tool_events)
    ends = [e for e in tool_events if e.get("tool") == "search_code" and e.get("phase") == "end"]
    assert ends and ends[0].get("elapsed_ms") is not None
    assert ends[0].get("status") == "ok"
    # 代码工具被真实执行一次
    assert any(c[0] == "search_code" for c in fake_svc.calls)
    # 模型 prompt 收到 internal_only 证据 + 禁止输出原文约束
    assert "internal_only" in captured.get("prompt", "")
    assert "avoidMap" in captured.get("prompt", "")
    # 正文经过守卫：无代码块/路径/源码行/commit
    tokens = "".join(e["data"] for e in events if e["event"] == "token")
    assert "避障模式" in tokens
    assert "```" not in tokens
    assert "edge.py" not in tokens
    assert 'edge["avoidMap"] = 31' not in tokens
    # 「正在整理结论…」状态 + 审计日志
    assert any(e["event"] == "status" and e["data"].get("stage") == "organizing" for e in events)
    audit_lines = (tmp_path / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
    recs = [json.loads(x) for x in audit_lines]
    assert any(r.get("kind") == "output_guard" and r.get("action") == "redacted" for r in recs)
    assert any(r.get("kind") == "code_tool" and r.get("tool") == "search_code" for r in recs)
    assert any(e["event"] == "result" for e in events)


@pytest.mark.asyncio
async def test_diagnosis_tool_loop_code_tools_budget_guard_and_status(
    platform, make_state, make_request, monkeypatch, tmp_path
):
    fake_svc = _FakeService()
    monkeypatch.setattr(code_tools, "get_code_intel_service", lambda *a, **k: fake_svc)
    monkeypatch.setattr(audit_mod, "audit_log_path", lambda: tmp_path / "audit.jsonl")
    monkeypatch.setattr(code_tools, "code_tools_ready", lambda state=None, memory=None: True)

    class _LoopLLM:
        def __init__(self):
            self.rounds = 0
            self.messages_seen = []

        async def stream_with_tools(self, messages=None, tools=None, **kwargs):
            self.rounds += 1
            self.messages_seen.append(
                (
                    json.loads(json.dumps(messages or [], ensure_ascii=False)),
                    [t["function"]["name"] for t in (tools or [])],
                )
            )
            if self.rounds == 1:
                # 同一轮调用两次代码工具（预算 2 次）；实现在首轮复用
                yield {"type": "token", "content": "我先核对一下。"}
                yield {
                    "type": "final",
                    "content": "我先核对一下。",
                    "tool_calls": [
                        {"id": "c1", "name": "search_code", "arguments": {"query": "avoidMap"}},
                        {
                            "id": "c2",
                            "name": "lookup_fact",
                            "arguments": {"domain": "error_code", "key": "20050"},
                        },
                    ],
                }
            else:
                yield {
                    "type": "token",
                    "content": "结论：避障模式默认 31，错误码 20050。路径 src/adapter/edge.py",
                }
                yield {
                    "type": "final",
                    "content": "结论：避障模式默认 31，错误码 20050。路径 src/adapter/edge.py",
                    "tool_calls": [],
                }

    platform._llm_client = _LoopLLM()
    state = make_state(phase="diagnosing", problem_summary="avoidMap")
    memory = await platform._memory_manager.get_memory(state.session_id)
    request = make_request(query="avoidMap 默认值和删除错误码是什么", session_id=state.session_id)

    from ai.agents.AiDiagnosisPlatform.tool_loop_branches import diagnosis_tool_loop_branch

    events = [e async for e in diagnosis_tool_loop_branch(platform, request, state, memory, expose_code=True)]
    statuses = [e["data"] for e in events if e["event"] == "status"]
    starts = [s for s in statuses if s.get("stage") == "tool" and s.get("phase") == "start"]
    ends = [s for s in statuses if s.get("stage") == "tool" and s.get("phase") == "end"]
    assert {s.get("tool") for s in starts} >= {"search_code", "lookup_fact"}
    assert len(ends) >= 2 and all(e.get("elapsed_ms") is not None for e in ends)
    assert any(s.get("stage") == "organizing" for s in statuses)
    # 工具 schema 暴露代码工具；system 提示 internal_only 约束
    first_messages, first_tools = platform._llm_client.messages_seen[0]
    assert {"search_code", "lookup_fact", "search_version_diff", "read_code"}.issubset(set(first_tools))
    assert "内部证据" in first_messages[0]["content"] or "内部推理" in first_messages[0]["content"]
    assert "默认主动调用代码工具核查" in first_messages[0]["content"]
    # 答案解析经过输出守卫：路径已被清掉
    tokens = "".join(e["data"] for e in events if e["event"] == "token")
    assert "避障模式默认 31" in tokens
    assert "edge.py" not in tokens
    assert "src/adapter/edge.py" not in tokens
    # 两个工具均真实执行（search_code + lookup_fact）
    assert any(c[0] == "search_code" for c in fake_svc.calls)
    assert any(c[0] == "lookup_fact" for c in fake_svc.calls)


@pytest.mark.asyncio
async def test_execute_plan_tools_direct_code_tool(platform, make_state):
    fake_svc = _FakeService()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(code_tools, "get_code_intel_service", lambda *a, **k: fake_svc)
    try:
        state = make_state()
        docs = await platform._execute_plan_tools(
            state.session_id,
            state,
            [("search_code", {"query": "avoidMap"})],
            "alice",
            query="avoidMap 默认值",
        )
        assert "internal_only=true" in docs
        assert "avoidMap" in docs
        assert any(c[0] == "search_code" for c in fake_svc.calls)
    finally:
        monkeypatch.undo()


@pytest.mark.asyncio
async def test_tool_loop_removes_code_tools_when_budget_exhausted():
    from ai.agents.AiDiagnosisPlatform.tool_loop import run_tool_loop_stream

    seen_tools = []

    class _LLM:
        def __init__(self):
            self.n = 0

        async def complete_with_tools(self, messages=None, tools=None, **kwargs):
            seen_tools.append([t["function"]["name"] for t in (tools or [])])
            self.n += 1
            if self.n == 1:
                return {
                    "content": "",
                    "tool_calls": [{"id": "t1", "name": "search_code", "arguments": {"query": "x"}}],
                }
            return {"content": "基于已有证据回答。", "tool_calls": []}

    async def _exec(params):
        return {
            "content": "【内部证据】",
            "details": {"status": "ok", "remaining_code_calls": 0, "remaining_seconds": 0.0},
            "terminate": False,
        }

    tools = [code_tools.SEARCH_CODE_SCHEMA, code_tools.LOOKUP_FACT_SCHEMA]
    events = []
    async for ev in run_tool_loop_stream(
        _LLM(), [{"role": "user", "content": "x"}], tools, {"search_code": _exec}, emit_tool_status=True
    ):
        events.append(ev)
    assert seen_tools[0] == ["search_code", "lookup_fact"]
    # 预算耗尽后下一轮代码工具被自动移除
    assert seen_tools[1] == []
    statuses = [e["data"] for e in events if e["event"] == "status"]
    assert any(s.get("stage") == "tool" and s.get("phase") == "start" for s in statuses)
    assert any(s.get("stage") == "tool" and s.get("phase") == "end" for s in statuses)
