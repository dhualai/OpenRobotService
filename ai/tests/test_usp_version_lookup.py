# -*- coding: utf-8 -*-
"""USP 版本查询 Skill：功能支持版本 / Bug 修复版本 / 版本汇总。"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from ai.agents.AiDiagnosisPlatform.skills import (
    SkillContext,
    SkillRegistry,
    UspVersionLookupSkill,
)
from ai.agents.AiDiagnosisPlatform.skills import usp_version_lookup as version_skill
from ai.agents.AiDiagnosisPlatform.skills.usp_version_lookup import (
    _LAST_MATCH,
    _is_current_version_query,
    build_reference_block,
    load_version_data,
)


def _ctx(
    query: str, *, session_id: str = "", version: str = "", kind: str = "auto", tool_query: str = ""
) -> SkillContext:
    return SkillContext(
        session_id=session_id or uuid.uuid4().hex,
        username="alice",
        query=query,
        tool_args={
            "query": tool_query or query,
            "version": version,
            "kind": kind,
        },
    )


async def _run_pipeline_stream(
    monkeypatch, session_id, query, *, plan_result=("diagnosis", []), skill_id="", token="主回复器回答"
):
    """用最小假 Memory 跑一轮 _agent_think_stream，返回 (captured, events)。

    captured 记录主回复器收到的 reference_docs 以及规划器是否被调用。
    """
    import ai.agents.AiDiagnosisPlatform.pipeline as pm

    memory = SimpleNamespace(
        session_id=session_id,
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

    captured = {"planner_called": False}
    pipeline = object.__new__(pm.AiDiagnosisPlatform)
    pipeline._memory_manager = _MemoryManager()
    pipeline._kb_image_allowlist = {}
    pipeline._vehicle_manuals = {}
    pipeline._retrieval_cache = {}

    async def _fake_plan(request, state, mem):
        captured["planner_called"] = True
        return plan_result

    pipeline._plan_tools = _fake_plan

    async def _fake_oneshot(request, state, mem, reference_docs="", **kwargs):
        captured["docs"] = reference_docs
        yield {"event": "token", "data": token}
        yield {"event": "result", "data": {"message": token}}

    pipeline._diagnosis_oneshot_branch = _fake_oneshot

    async def _fake_finalize(
        session_id, state, thinking, action, message, streaming=False, vehicle_choices=None
    ):
        return {"action": action, "message": message, "title": ""}

    pipeline._finalize_diagnosis = _fake_finalize
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")

    request = pm.DiagnosisRequest(session_id=session_id, query=query, created_by="alice", skill_id=skill_id)
    state = pm.AgentState(session_id=session_id)
    state.original_query = query
    events = [event async for event in pipeline._agent_think_stream(request, state, memory)]
    return captured, events


def test_data_file_loaded():
    data = load_version_data()
    assert data["versions"]
    assert len(data["features"]) >= 500
    assert len(data["bugs"]) >= 1000


def test_skill_available_and_schema():
    skill = UspVersionLookupSkill()
    assert skill.available(_ctx("随便问"))
    assert skill.augment_only is True
    schema = skill.planner_tool_schema()
    assert schema["function"]["name"] == "usp_version_lookup"
    props = schema["function"]["parameters"]["properties"]
    assert "query" in props and "version" in props and "kind" in props
    assert "current" in props["kind"]["enum"]


def test_current_version_query_detection():
    assert _is_current_version_query("当前usp是什么版本")
    assert _is_current_version_query("现在 USP 版本是多少")
    assert _is_current_version_query("USP 最新版本是哪个")
    assert not _is_current_version_query("我这个版本没有前端适配")
    assert not _is_current_version_query("2.10.0 支持跨楼层自动休息吗")
    assert not _is_current_version_query("v2.10.3 新增了哪些功能")
    assert not _is_current_version_query("当前版本更新了哪些功能")


@pytest.mark.asyncio
async def test_current_version_fetches_backend_management(monkeypatch):
    async def _fake_fetch():
        return {
            "current_version_id": "2.11.3",
            "status": "当前",
            "development_start": "2026-12-21T09:00:00+08:00",
            "release": {"version_id": "2.11.3", "date": "2026-12-18", "title": "v2.11.3"},
            "planned_versions": [
                {"version_id": "2.11.4", "development_start": "2026-12-28T09:00:00+08:00"},
            ],
        }

    monkeypatch.setattr(version_skill, "fetch_current_version", _fake_fetch)
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("当前usp是什么版本", kind="current"))
    assert "v2.11.3" in result.message
    assert "2026-12-18" in result.message
    assert "v2.11.4" in result.message
    assert result.data["kind"] == "current"
    assert result.data["current_version_id"] == "2.11.3"
    assert result.data["fallback"] is False


@pytest.mark.asyncio
async def test_explicit_selector_current_version_query_detects_intent(monkeypatch):
    async def _fake_fetch():
        return {"current_version_id": "2.11.3", "status": "当前"}

    monkeypatch.setattr(version_skill, "fetch_current_version", _fake_fetch)
    skill = UspVersionLookupSkill()
    result = await skill.run(
        SkillContext(
            session_id="sel-current",
            username="alice",
            query="当前usp是什么版本",
            skill_id="usp_version_lookup",
            invocation_source="selector",
        )
    )
    assert "v2.11.3" in result.message
    assert result.data["kind"] == "current"


@pytest.mark.asyncio
async def test_current_version_backend_failure_is_honest(monkeypatch):
    async def _fake_fetch():
        return None

    monkeypatch.setattr(version_skill, "fetch_current_version", _fake_fetch)
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("当前usp是什么版本", kind="current"))
    assert "暂时无法从后台管理获取" in result.message
    assert result.data["available"] is False
    assert result.data["fallback"] is False


@pytest.mark.asyncio
async def test_fetch_current_version_calls_internal_endpoint(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        text = "{}"

        def json(self):
            return {"current_version_id": "2.11.3"}

    class FakeAsyncClient:
        def __init__(self, timeout=None):
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            return FakeResponse()

    import httpx

    import ai.config as ai_config

    monkeypatch.setattr(httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(
        ai_config,
        "get_ai_config",
        lambda: SimpleNamespace(backend_base_url="http://backend.test/", internal_api_key="secret-key"),
    )
    data = await version_skill.fetch_current_version()
    assert data == {"current_version_id": "2.11.3"}
    assert captured["url"] == "http://backend.test/api/admin/usp/current-version"
    assert captured["headers"] == {"X-API-Key": "secret-key"}


@pytest.mark.asyncio
async def test_pipeline_current_version_augments_main_responder(monkeypatch):
    async def _fake_fetch():
        return {"current_version_id": "2.11.3", "status": "当前", "release": {"date": "2026-12-18"}}

    monkeypatch.setattr(version_skill, "fetch_current_version", _fake_fetch)
    captured, events = await _run_pipeline_stream(
        monkeypatch,
        "sess-current-version",
        "当前usp是什么版本",
        plan_result=(
            "diagnosis",
            [
                (
                    "usp_version_lookup",
                    {"query": "当前usp是什么版本", "kind": "current"},
                )
            ],
        ),
        token="当前 USP 版本是 v2.11.3。",
    )
    assert "【工具查询结果】" in captured["docs"]
    assert "v2.11.3" in captured["docs"]
    assert any(e["event"] == "token" for e in events)


@pytest.mark.asyncio
async def test_pipeline_explicit_selector_current_version(monkeypatch):
    async def _fake_fetch():
        return {"current_version_id": "2.11.3", "status": "当前"}

    monkeypatch.setattr(version_skill, "fetch_current_version", _fake_fetch)
    captured, events = await _run_pipeline_stream(
        monkeypatch,
        "sess-current-selector",
        "当前usp是什么版本",
        skill_id="usp_version_lookup",
        token="当前 USP 版本是 v2.11.3。",
    )
    assert captured["planner_called"] is False
    assert "【工具查询结果】" in captured["docs"]
    assert "v2.11.3" in captured["docs"]
    assert any(e["event"] == "token" for e in events)


def test_registry_exposes_version_skill_without_attachments():
    registry = SkillRegistry()
    registry.register(UspVersionLookupSkill())
    tools = registry.planner_tools(_ctx("跨楼层自动休息是哪个版本开始支持的"))
    assert [t["function"]["name"] for t in tools] == ["usp_version_lookup"]


@pytest.mark.asyncio
async def test_feature_lookup_without_version_asks_version():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("为什么车在一楼不会自动去二楼休息"))
    assert "跨楼层自动休息" in result.message
    assert "v2.11.0" in result.message
    assert "哪个 USP 版本" in result.message


@pytest.mark.asyncio
async def test_feature_with_older_version_says_unsupported():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("2.10.0 版本支持跨楼层自动休息吗", version="2.10.0"))
    assert "不支持" in result.message
    assert "v2.11.0" in result.message
    assert "升级" in result.message


@pytest.mark.asyncio
async def test_feature_with_newer_version_says_supported():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("2.11.2 支持跨楼层自动休息吗", version="2.11.2"))
    assert "已支持" in result.message
    assert "v2.11.0" in result.message


@pytest.mark.asyncio
async def test_two_part_version_warns_patch_ambiguity():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("跨楼层资源分配的优化在 2.10 支持吗", version="2.10"))
    assert "不支持" in result.message
    assert "具体小版本" in result.message


@pytest.mark.asyncio
async def test_bug_lookup_returns_fix_version():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("充电桩按机器人组搜索不到数据是哪个版本修复的"))
    assert "充电桩" in result.message
    assert "v2.10.0" in result.message
    assert "修复" in result.message


@pytest.mark.asyncio
async def test_version_summary_features_only():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("v2.10.3 新增了哪些功能", version="2.10.3", kind="version"))
    assert "新增 8 项功能" in result.message
    assert "新增功能" in result.message
    assert "修复 15 个问题" not in result.message


@pytest.mark.asyncio
async def test_version_summary_bugs_only():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("2.10.3 修复了哪些问题", version="2.10.3", kind="version"))
    assert "修复 15 个问题" in result.message
    assert "主要修复" in result.message
    assert "新增功能：" not in result.message


@pytest.mark.asyncio
async def test_no_match_falls_back_for_general_query():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("充电桩怎么配置"))
    assert result.data.get("fallback") is True
    assert "暂未" in result.message


@pytest.mark.asyncio
async def test_no_match_with_version_also_falls_back():
    skill = UspVersionLookupSkill()
    result = await skill.run(_ctx("9.9.9 有没有量子纠缠功能", version="9.9.9"))
    assert result.data.get("fallback") is True


@pytest.mark.asyncio
async def test_explicit_selector_no_match_falls_back(monkeypatch):
    """前端选中 Skill 后用户只回「好的」：不能把「暂未找到」模板句当回答。"""
    _, events = await _run_pipeline_stream(
        monkeypatch,
        "sess_selector_fallback",
        "好的",
        skill_id="usp_version_lookup",
        token="好的，升级后有问题随时找我。",
    )
    tokens = [str(e["data"]) for e in events if e["event"] == "token"]
    assert not any("暂未" in t for t in tokens)
    assert any("好的" in t for t in tokens)
    assert events[-1]["event"] == "result"


@pytest.mark.asyncio
async def test_user_replies_version_uses_previous_feature():
    skill = UspVersionLookupSkill()
    session = "test-two-turn-version"
    _LAST_MATCH.pop(session, None)
    first = await skill.run(_ctx("为什么车在一楼不会自动去二楼休息", session_id=session))
    assert "跨楼层自动休息" in first.message
    second = await skill.run(_ctx("2.10.0", session_id=session, version="2.10.0"))
    assert "不支持" in second.message
    assert "跨楼层自动休息" in second.message


def test_reference_block_natural_query():
    block = build_reference_block("为什么车在一楼不会自动去二楼休息")
    assert "【版本参考】" in block
    assert "跨楼层自动休息" in block
    assert "v2.11.0" in block
    assert "先反问" in block


def test_reference_block_empty_for_config_query():
    assert build_reference_block("充电桩怎么配置") == ""
    assert build_reference_block("新手引导怎么关闭") == ""


def test_reference_block_strong_bug_match():
    block = build_reference_block("车不动了")
    assert "【版本参考】" in block
    assert "Bug" in block
    assert "修复" in block


def test_reference_block_with_user_version():
    block = build_reference_block("2.10.0 版本支持跨楼层自动休息吗")
    assert "跨楼层自动休息" in block
    assert "不支持" in block
    assert "v2.11.0" in block


def test_reference_block_version_summary():
    block = build_reference_block("v2.10.3 新增功能")
    assert "v2.10.3" in block
    assert "新增 8 项功能" in block


def test_reference_block_uses_context_turns_for_version_reply():
    """用户只回版本号、且进程内没有会话缓存时，用最近对话补功能上下文。"""
    context = [
        {"role": "user", "content": "为什么车在一楼不会自动去二楼休息"},
        {"role": "assistant", "content": "跨楼层自动休息是 USP v2.11.0 起支持的功能。"},
    ]
    block = build_reference_block("2.10.0", session_id="no-cache-session", context_turns=context)
    assert "跨楼层自动休息" in block
    assert "不支持" in block
    assert "v2.11.0" in block


@pytest.mark.asyncio
async def test_pipeline_version_reference_block_method():
    import ai.agents.AiDiagnosisPlatform.pipeline as pm

    pipe = object.__new__(pm.AiDiagnosisPlatform)
    block = await pipe._version_reference_block("为什么车在一楼不会自动去二楼休息", "sess_ref", [])
    assert "【版本参考】" in block
    assert "v2.11.0" in block


@pytest.mark.asyncio
async def test_with_version_reference_appends_and_dedupes():
    import ai.agents.AiDiagnosisPlatform.pipeline as pm

    pipe = object.__new__(pm.AiDiagnosisPlatform)
    state = pm.AgentState(session_id="sess_ref2")
    state.original_query = "为什么车在一楼不会自动去二楼休息"
    first = await pipe._with_version_reference("知识库资料", state, "sess_ref2", [])
    assert "知识库资料" in first
    assert "【版本参考】" in first
    second = await pipe._with_version_reference(first, state, "sess_ref2", [])
    assert second.count("【版本参考】") == 1


@pytest.mark.asyncio
async def test_pipeline_injects_version_block_into_oneshot_docs(monkeypatch):
    """无 search_kb 的单轮分支也要拿到版本参考块。"""
    captured, _ = await _run_pipeline_stream(monkeypatch, "sess_ref3", "为什么车在一楼不会自动去二楼休息")
    assert "【版本参考】" in captured["docs"]
    assert "v2.11.0" in captured["docs"]


@pytest.mark.asyncio
async def test_pipeline_does_not_inject_for_config_query(monkeypatch):
    captured, _ = await _run_pipeline_stream(monkeypatch, "sess_ref4", "充电桩怎么配置")
    assert "【版本参考】" not in captured["docs"]


@pytest.mark.asyncio
async def test_plan_tools_exposes_version_skill_and_accepts_call(monkeypatch):
    """规划器工具目录包含版本 Skill，且能接受它返回的 tool_call。"""
    import ai.agents.AiDiagnosisPlatform.pipeline as pm
    import ai.core as ai_core

    captured: dict = {}

    class _FakeLLM:
        async def complete_with_tools(self, tools=None, prompt=None, system_prompt=None, **kwargs):
            captured["tools"] = tools or []
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "diagnosis"}},
                    {
                        "name": "usp_version_lookup",
                        "arguments": {"query": "跨楼层自动休息", "version": "2.10.0", "kind": "feature"},
                    },
                ]
            }

    async def _fake_get_intent_client():
        return _FakeLLM()

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_get_intent_client)
    pipe = object.__new__(pm.AiDiagnosisPlatform)
    req = pm.DiagnosisRequest(session_id="s", query="2.10.0 支持跨楼层自动休息吗", created_by="alice")
    state = pm.AgentState(session_id="s")
    mem = SimpleNamespace(turns=[], metadata={"agent_state": {"attachments": []}})
    intent, plan = await pipe._plan_tools(req, state, mem)
    names = [t["function"]["name"] for t in captured["tools"]]
    assert "usp_version_lookup" in names
    assert intent == "diagnosis"
    assert ("usp_version_lookup", {"query": "跨楼层自动休息", "version": "2.10.0", "kind": "feature"}) in plan


@pytest.mark.asyncio
async def test_explicit_selector_augment_goes_to_main_responder(monkeypatch):
    """显式选工具且命中：执行工具后直接交主回复器，不走规划器、不返回模板。"""
    captured, events = await _run_pipeline_stream(
        monkeypatch,
        "sess_selector_augment",
        "2.10.0 支持跨楼层自动休息吗",
        skill_id="usp_version_lookup",
        token="主回复器回答：2.10.0 不支持，需升级到 v2.11.0。",
    )
    tokens = [str(e["data"]) for e in events if e["event"] == "token"]
    assert tokens and "主回复器回答" in tokens[0]
    assert captured["planner_called"] is False
    assert "【工具查询结果】" in captured["docs"]
    assert "不支持" in captured["docs"]
    assert "v2.11.0" in captured["docs"]
    assert events[-1]["event"] == "result"


@pytest.mark.asyncio
async def test_pipeline_passes_tool_args_and_augments_main_responder(monkeypatch):
    """规划器选版本 Skill 时，args 必须进 SkillContext；结果交主回复器而非模板短路。"""
    captured, events = await _run_pipeline_stream(
        monkeypatch,
        "sess_version",
        "2.10.0 版本支持跨楼层自动休息吗",
        plan_result=(
            "diagnosis",
            [
                (
                    "usp_version_lookup",
                    {"query": "跨楼层自动休息", "version": "2.10.0", "kind": "feature"},
                )
            ],
        ),
        token="主回复器回答：2.10.0 不支持，需升级到 v2.11.0。",
    )
    tokens = [str(e["data"]) for e in events if e["event"] == "token"]
    assert tokens and "主回复器回答" in tokens[0]
    assert "【工具查询结果】" in captured["docs"]
    assert "不支持" in captured["docs"]
    assert "v2.11.0" in captured["docs"]
    statuses = [e for e in events if e["event"] == "status"]
    skill_status = [e for e in statuses if e["data"].get("stage") == "tool_running"]
    assert skill_status and skill_status[0]["data"]["label"] == "查询版本历史中…"
    assert events[-1]["event"] == "result"
