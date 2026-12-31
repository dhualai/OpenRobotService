"""快速提单（ORS-1332）：一句话提 bug/需求 → 选项目 → USP产品选版本 → 弹窗。

覆盖：
  - 规划器 quick_ticket 工具解析
  - 项目题（USP产品 固定进候选）
  - USP产品 版本题 / 非 USP 直接出草稿
  - 版本面板回调 prepare_quick_ticket（项目/版本复核、草稿落盘）
  - metadata_info.usp_version 落库映射
"""

from unittest.mock import AsyncMock

import pytest

from ai.agents.AiDiagnosisPlatform import pipeline as pipeline_mod
from ai.agents.AiDiagnosisPlatform.pipeline import (
    AgentState,
    _build_quick_ticket_draft,
    _normalize_quick_type,
    _normalize_usp_version,
    _parse_usp_version_text,
)


def _events(events):
    return list(events)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("profile_department", "ticket_access"),
    [
        ("其他部门", True),
        ("智能规划研究院", False),
    ],
)
async def test_quick_ticket_submit_access_ignores_profile_department(
    monkeypatch, profile_department, ticket_access
):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    get_user = Mock(return_value={"can_submit_usp_ticket": ticket_access})
    monkeypatch.setitem(
        sys.modules,
        "app.services.identity_service",
        SimpleNamespace(IdentityService=SimpleNamespace(get_user=get_user)),
    )
    monkeypatch.setattr(
        pipeline_mod, "_resolve_user_profile", AsyncMock(return_value={"department": profile_department})
    )

    assert await pipeline_mod._has_usp_ticket_access("viewer") is ticket_access
    get_user.assert_called_once_with("viewer")


# ================================================================
# 纯函数
# ================================================================


def test_last_ticket_reference_repeat_guard():
    """1224：引用上一单且主题未变 → 拦截重复提单；新话题/无引用放行。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import (
        _is_last_ticket_reference_submission,
    )

    state = AgentState(session_id="s1")
    state.last_submitted_ticket = {
        "ticket_id": "1223",
        "topic": "打开地图编辑时预处理接口报错",
    }
    state.problem_summary = "打开地图编辑时预处理接口报错"
    assert _is_last_ticket_reference_submission(state, "工单1223自动派单给姜钦阳，提单") is True
    assert _is_last_ticket_reference_submission(state, "#1223 这个单给姜钦阳", reset_ticket=False) is True
    # 明确是新话题 → 放行
    assert (
        _is_last_ticket_reference_submission(
            state, "工单1223那个问题；另外新问题：重复提单草稿不刷新", reset_ticket=True
        )
        is False
    )
    # 主题变了 → 放行
    state.problem_summary = "重复提单时草稿不刷新"
    assert _is_last_ticket_reference_submission(state, "工单1223那个问题，新问题重复提单草稿不刷新") is False
    # 没引用单号 → 放行
    state.problem_summary = "打开地图编辑时预处理接口报错"
    assert _is_last_ticket_reference_submission(state, "再提一单") is False


def test_none_project_text():
    from ai.agents.AiDiagnosisPlatform.pipeline import _is_none_project_text

    assert _is_none_project_text("没有我的项目") is True
    assert _is_none_project_text("列表里没有我的项目") is True
    assert _is_none_project_text("客户A") is False
    assert _is_none_project_text("") is False


def test_quick_type_whitelist():
    assert _normalize_quick_type("bug") == "bug"
    assert _normalize_quick_type("FEATURE") == "feature"
    assert _normalize_quick_type("problem") == ""
    assert _normalize_quick_type("") == ""


def test_quick_project_usp_alias():
    pool = [
        {"name": "USP产品", "code": "000"},
        {"name": "客户A", "code": "1"},
        {"name": "河北沧州恩硕USP多品牌混行展厅项目", "code": "2"},
    ]
    # 「usp的bug」→ USP产品（项目名精确匹配不到）
    assert pipeline_mod.AiDiagnosisPlatform._match_quick_project(
        "提个bug，编辑外设事件前端会卡住，usp的bug", pool
    ) == {"name": "USP产品", "code": "000"}
    # 词边界：USPEX 不命中
    assert pipeline_mod.AiDiagnosisPlatform._match_quick_project("USPEX 的 bug", pool) is None
    # 连字符/下划线边界：AGV-USP 等项目编号不能被当成 USP产品
    assert pipeline_mod.AiDiagnosisPlatform._match_quick_project("AGV-USP 的 bug", pool) is None
    assert pipeline_mod.AiDiagnosisPlatform._match_quick_project("AGV_USP 的 bug", pool) is None
    # 同时说了具体 USP 项目 → 歧义，不臆断
    assert (
        pipeline_mod.AiDiagnosisPlatform._match_quick_project(
            "河北沧州恩硕USP多品牌混行展厅项目里 usp 的bug", pool
        )
        is None
    )


def test_quick_project_usp_incidental_mention_not_treated_as_project():
    """摇人吧/服务号内容里顺带提到 usp，不能被误判成 USP产品 单。"""
    pool = [
        {"name": "USP产品", "code": "000"},
        {"name": "客户A", "code": "1"},
        {"name": "摇人吧服务号", "code": "Leo_test"},
        {"name": "河北沧州恩硕USP多品牌混行展厅项目", "code": "2"},
    ]
    m = pipeline_mod.AiDiagnosisPlatform._match_quick_project
    # 内容提到 USP 但实际是摇人吧内容 → 不落 USP产品（交给项目题让用户选）
    assert m("给张文星提单：摇人吧页面里的 USP 版本查询结果不对", pool) is None
    assert m("给张文星提单：描述里提到了 usp，但说的是服务号工单列表", pool) is None
    # 项目全名完整出现 → 仍正确命中摇人吧服务号（不被 usp 字样抢成 USP产品）
    assert m("给张文星提单：摇人吧服务号页面里 USP 版本查询不对", pool) == {
        "name": "摇人吧服务号", "code": "Leo_test",
    }
    # 明确归属 USP 的表述仍有效（保持原 ORS-1332 体验）
    assert m("给张文星提单：usp 的 bug，页面报错", pool) == {"name": "USP产品", "code": "000"}
    assert m("提个USP需求，加导出", pool) == {"name": "USP产品", "code": "000"}


def test_usp_version_normalize_and_text_parse():
    assert _normalize_usp_version({"id": "usp_v2103", "semver": "v2.10.3"}) == {
        "id": "usp_v2103",
        "semver": "v2.10.3",
    }
    assert _normalize_usp_version({"id": "", "semver": "2.10.3"}) is None
    assert _normalize_usp_version({"id": "x", "semver": "abc"}) is None
    assert _parse_usp_version_text("2.10.3") == {"id": "2.10.3", "semver": "2.10.3"}
    assert _parse_usp_version_text("就用 2.10.3 吧") == {"id": "2.10.3", "semver": "2.10.3"}
    # 整句才是版本回答：句子里夹版本号不能被当选择（否则关闭版本面板后的
    # 无关提问会被劫持成快速提单）
    assert _parse_usp_version_text("2.10.3 上出现的") is None
    assert _parse_usp_version_text("没有版本号") is None


@pytest.mark.parametrize(
    "case",
    [
        "bug_with_version",
        "feature_without_version",
        "version_pending",
    ],
)
def test_build_quick_draft_variants(case):
    state = AgentState(session_id="s1", problem_summary="车不动" if case == "bug_with_version" else "")
    if case == "bug_with_version":
        state.quick_ticket = {"ticket_type": "bug", "summary": "车在二楼不动"}
        state.user_profile = {"name": "张三"}
        draft = _build_quick_ticket_draft(
            "s1", state, {"name": "USP产品", "code": "000"}, version={"id": "usp_v2103", "semver": "2.10.3"}
        )
        assert draft["type"] == "bug"
        assert draft["title"] == "车在二楼不动"
        assert draft["description"] == "车在二楼不动"
        assert draft["project"] == "USP产品" and draft["project_id"] == "000"
        assert draft["contact"] == "张三"
        assert draft["usp_version"] == {"id": "usp_v2103", "semver": "2.10.3"}
        assert draft["metadata_info"]["usp_version"]["semver"] == "2.10.3"
        assert draft["version"] == "2.10.3"
        assert draft["quick_intake"] is True
    elif case == "feature_without_version":
        state.quick_ticket = {"ticket_type": "feature", "summary": "希望支持夜间模式"}
        draft = _build_quick_ticket_draft("s1", state, {"name": "客户A", "code": "1"})
        assert draft["type"] == "feature"
        assert "usp_version" not in draft
        assert "metadata_info" not in draft
    else:
        state.quick_ticket = {"ticket_type": "bug", "summary": "充电桩搜不到"}
        draft = _build_quick_ticket_draft(
            "s1", state, {"name": "USP产品", "code": "000"}, version_pending=True
        )
        assert draft["usp_version_pending"] is True
        assert "usp_version" not in draft
        assert draft["metadata_info"] == {"usp_version_pending": True}
        assert draft["version"] == "待定"


# ================================================================
# 规划器解析
# ================================================================


@pytest.mark.asyncio
async def test_planner_emits_quick_ticket(monkeypatch, make_state):
    class _FakeLLM:
        async def complete_with_tools(self, **kwargs):
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "ticket"}},
                    {
                        "name": "quick_ticket",
                        "arguments": {"ticket_type": "feature", "summary": "支持跨楼层自动充电"},
                    },
                ]
            }

    async def _fake_get_intent_client():
        return _FakeLLM()

    import ai.core as ai_core

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_get_intent_client)
    platform = pipeline_mod.AiDiagnosisPlatform.__new__(pipeline_mod.AiDiagnosisPlatform)
    state = make_state()
    from ai.core.memory import SessionMemory

    memory = SessionMemory(session_id=state.session_id, turns=[], metadata={})
    request = pipeline_mod.DiagnosisRequest(session_id=state.session_id, query="提需求：支持跨楼层自动充电")

    intent, plan = await platform._plan_tools(request, state, memory)
    assert intent == "ticket"
    names = [n for n, _ in plan]
    assert "quick_ticket" in names
    args = dict(plan)["quick_ticket"]
    assert args["ticket_type"] == "feature"
    assert args["summary"] == "支持跨楼层自动充电"


@pytest.mark.asyncio
async def test_planner_quick_project_hint(monkeypatch, make_state):
    """规划器同轮捕捉到项目简称 → plan 带 quick_project_hint，快速分支可跳过项目题。"""

    class _FakeLLM:
        async def complete_with_tools(self, **kwargs):
            return {
                "tool_calls": [
                    {"name": "route", "arguments": {"intent": "ticket"}},
                    {"name": "quick_ticket", "arguments": {"ticket_type": "bug", "summary": "现场车不动"}},
                    {"name": "mention_project", "arguments": {"project_name": "东昇"}},
                ]
            }

    async def _fake_get_intent_client():
        return _FakeLLM()

    import ai.core as ai_core

    monkeypatch.setattr(ai_core, "get_intent_client", _fake_get_intent_client)
    platform = pipeline_mod.AiDiagnosisPlatform.__new__(pipeline_mod.AiDiagnosisPlatform)
    monkeypatch.setattr(
        platform,
        "_get_user_projects",
        AsyncMock(return_value=[{"name": "河南郑州东昇汽配厂潜伏车项目", "code": "7"}]),
    )
    monkeypatch.setattr(
        platform, "_get_all_project_names", AsyncMock(return_value=["河南郑州东昇汽配厂潜伏车项目"])
    )
    state = make_state()
    from ai.core.memory import SessionMemory

    memory = SessionMemory(session_id=state.session_id, turns=[], metadata={})
    request = pipeline_mod.DiagnosisRequest(session_id=state.session_id, query="提个bug，东昇现场车不动")

    intent, plan = await platform._plan_tools(request, state, memory)
    assert intent == "ticket"
    assert "quick_project_hint" in [n for n, _ in plan]
    hint = dict(plan)["quick_project_hint"]
    assert hint["name"] == "河南郑州东昇汽配厂潜伏车项目"


# ================================================================
# 快速分支
# ================================================================


@pytest.mark.asyncio
async def test_quick_branch_asks_project_with_usp_first(platform, make_state, make_request, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    request = make_request(query="提bug：车不动", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)

    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(
        platform, "_get_project_candidates", AsyncMock(return_value=[{"name": "客户A", "code": "1"}])
    )

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["project_ask"] is True
    assert [c["name"] for c in result["project_choices"]] == ["USP产品", "客户A"]
    assert result["quick_ticket"]["stage"] == "project"
    assert state.project_candidates[0]["name"] == "USP产品"
    assert "ticket_draft" not in memory.metadata


@pytest.mark.asyncio
async def test_quick_branch_rejects_spurious_usp_hint_for_yaoren_content(
        platform, make_state, make_request, monkeypatch):
    """规划器把正文里的 usp 误当项目提示（USP产品）时拒收，走项目题而非 USP 版本题。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "摇人吧页面 USP 版本查询不对"}
    request = make_request(
        query="给张文星提单：摇人吧页面里的 USP 版本查询结果不对",
        session_id=state.session_id,
    )
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project",
        AsyncMock(return_value={"name": "USP产品", "code": "000"}),
    )
    monkeypatch.setattr(
        platform, "_get_project_candidates",
        AsyncMock(return_value=[{"name": "摇人吧服务号", "code": "Leo_test"}]),
    )

    events = _events([
        e async for e in platform._quick_ticket_branch(
            request, state, memory, None, {"name": "USP产品", "code": "000"})
    ])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result.get("version_ask") is not True
    assert result["project_ask"] is True
    assert state.quick_project is None
    assert [c["name"] for c in result["project_choices"]] == ["USP产品", "摇人吧服务号"]


@pytest.mark.asyncio
async def test_quick_branch_seq_answer_resolves_project(platform, make_state, make_request):
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.project_candidates = [
        {"name": "USP产品", "code": "000"},
        {"name": "客户A", "code": "1"},
    ]
    request = make_request(query="2", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)

    # 序号 2 = 客户A（非 USP）→ 直接出草稿弹窗
    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    review = next(e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "review")
    assert review["draft"]["project"] == "客户A"
    assert review["draft"]["type"] == "bug"
    assert "usp_version" not in review["draft"]
    assert memory.metadata["ticket_draft"]["project"] == "客户A"
    assert state.quick_ticket is None and state.quick_project is None


@pytest.mark.asyncio
async def test_quick_branch_usp_asks_version(platform, make_state, make_request, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "feature", "summary": "夜间模式"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    request = make_request(query="1", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["version_ask"] is True
    assert result["quick_ticket"]["stage"] == "version"
    assert result["quick_ticket"]["project"] == "USP产品"
    assert "ticket_draft" not in memory.metadata


@pytest.mark.asyncio
async def test_quick_branch_version_in_text_builds_draft(platform, make_state, make_request, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    request = make_request(query="2.10.3", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    review = next(e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "review")
    assert review["draft"]["usp_version"] == {"id": "2.10.3", "semver": "2.10.3"}
    assert review["draft"]["metadata_info"]["usp_version"]["semver"] == "2.10.3"


@pytest.mark.asyncio
async def test_stream_quick_trigger_enters_branch(platform, make_state, make_request, monkeypatch):
    """规划器 quick_ticket → 流式入口直接进快速分支出项目题（不落主 LLM）。"""
    state = make_state()
    request = make_request(query="提bug：车在二楼不动", session_id=state.session_id, skip_retrieval=False)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setattr(
        platform,
        "_plan_tools",
        AsyncMock(
            return_value=("ticket", [("quick_ticket", {"ticket_type": "bug", "summary": "车在二楼不动"})])
        ),
    )
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(platform, "_get_project_candidates", AsyncMock(return_value=[]))

    events = _events([e async for e in platform._agent_think_stream(request, state, memory)])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result.get("project_ask") is True
    assert [c["name"] for c in result["project_choices"]] == ["USP产品"]
    assert "ticket_draft" not in memory.metadata
    # 快速提单不检索知识库：前端应显示「正在准备工单」，不能先报「检索资料中」
    assert any(e["event"] == "status" and e["data"].get("stage") == "quick_ticket" for e in events)
    assert not any(e["event"] == "status" and e["data"].get("stage") == "retrieving" for e in events)


@pytest.mark.asyncio
async def test_quick_branch_intent_only_asks_description(platform, make_state, make_request):
    """只说「我要提bug」：先追问具体描述，不直接出项目题。"""
    state = make_state()
    request = make_request(query="我要提bug", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)

    events = _events(
        [e async for e in platform._quick_ticket_branch(request, state, memory, {"ticket_type": "bug"})]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["quick_ticket"] == {"ticket_type": "bug", "stage": "summary"}
    assert "project_ask" not in result
    assert "具体现象" in result["message"]
    assert state.quick_ticket == {"ticket_type": "bug", "summary": ""}


@pytest.mark.asyncio
async def test_quick_branch_description_turn_then_asks_project(
    platform, make_state, make_request, monkeypatch
):
    """补描述轮：用户回答自动成为概述，然后继续项目题。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": ""}
    request = make_request(query="车在二楼不动，按了任务也不走", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(platform, "_get_project_candidates", AsyncMock(return_value=[]))

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["project_ask"] is True
    assert state.quick_ticket["summary"] == "车在二楼不动，按了任务也不走"
    assert [c["name"] for c in result["project_choices"]] == ["USP产品"]


def test_clear_quick_flow_state():
    state = AgentState(session_id="s1")
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    state.quick_version = {"id": "2.11.1", "semver": "2.11.1"}
    state.project_asked = True
    state.project_candidates = [{"name": "USP产品", "code": "000"}]
    state.project_ask_user_replied = True
    assert pipeline_mod.AiDiagnosisPlatform._clear_quick_flow_state(state) is True
    assert state.quick_ticket is None
    assert state.quick_project is None
    assert state.quick_version is None
    assert state.project_asked is False
    assert state.project_candidates == []
    assert state.project_ask_user_replied is False
    assert pipeline_mod.AiDiagnosisPlatform._clear_quick_flow_state(state) is False


@pytest.mark.asyncio
async def test_prepare_ticket_clears_residual_quick_state(platform, make_state, monkeypatch):
    """常规「转工单」按钮不能继承快速提单残留状态/项目候选。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import _load_agent_state, _save_agent_state

    state = make_state(phase="diagnosing", problem_summary="车不动", required_fields={})
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    state.project_asked = True
    state.project_candidates = [{"name": "USP产品", "code": "000"}]
    state.project_ask_user_replied = True
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    await platform._memory_manager.save_memory(memory)
    monkeypatch.setattr(platform, "_get_project_candidates", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        platform,
        "_build_ticket",
        AsyncMock(
            return_value={
                "ticket_id": "AI-1",
                "type": "problem",
                "title": "t",
                "description": "d",
                "project": "",
                "project_id": "",
            }
        ),
    )

    await platform.prepare_ticket(state.session_id, created_by="tester")

    reloaded = _load_agent_state(memory.metadata)
    assert reloaded.quick_ticket is None
    assert reloaded.quick_project is None
    assert reloaded.quick_version is None
    assert reloaded.project_asked is False
    assert reloaded.project_candidates == []


@pytest.mark.asyncio
async def test_stream_normal_ticket_clears_quick_state(platform, make_state, make_request, monkeypatch):
    """快速提单中途用户改说「转工单」走常规 ticket 分支 → 先清快速状态。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import _save_agent_state

    state = make_state(phase="diagnosing", problem_summary="车不动")
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    state.project_asked = True
    state.project_candidates = [{"name": "USP产品", "code": "000"}]
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    await platform._memory_manager.save_memory(memory)

    async def _fake_plan(req, st, mem):
        return "ticket", []

    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
    request = make_request(query="帮我转工单", session_id=state.session_id, skip_retrieval=False)

    agen = platform._agent_think_stream(request, state, memory)
    try:
        ev = await agen.__anext__()
    finally:
        await agen.aclose()
    assert ev["event"] == "status" and ev["data"]["stage"] == "generating_ticket"
    assert state.quick_ticket is None
    assert state.quick_project is None
    assert state.project_candidates == []


@pytest.mark.asyncio
async def test_stream_quick_awaiting_summary_cancel_is_not_captured_as_summary(
    platform, make_state, make_request, monkeypatch
):
    """快速提单追问描述后用户说「算了 不提了」（规划器判 ticket 无 quick_ticket）：
    不能被当成问题描述存进 quick_ticket，应清掉快速状态走常规取消链路。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import _save_agent_state

    state = make_state(phase="diagnosing")
    state.quick_ticket = {"ticket_type": "bug", "summary": ""}
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    await platform._memory_manager.save_memory(memory)

    async def _fake_plan(req, st, mem):
        return "ticket", []

    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
    request = make_request(query="算了 不提了", session_id=state.session_id, skip_retrieval=False)

    agen = platform._agent_think_stream(request, state, memory)
    try:
        ev = await agen.__anext__()
    finally:
        await agen.aclose()
    assert ev["event"] == "status" and ev["data"]["stage"] == "generating_ticket"
    assert state.quick_ticket is None
    assert state.quick_project is None


@pytest.mark.asyncio
async def test_stream_quick_cancelled_by_courtesy_clears_state_even_with_quick_args(
    platform, make_state, make_request, monkeypatch
):
    """快速流程等待描述时用户说「算了」：即使规划器误带 quick_ticket 也不进快速分支。"""
    from ai.agents.AiDiagnosisPlatform.pipeline import _save_agent_state

    state = make_state(phase="diagnosing")
    state.quick_ticket = {"ticket_type": "bug", "summary": ""}
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    await platform._memory_manager.save_memory(memory)

    async def _fake_plan(req, st, mem):
        return "courtesy", [("quick_ticket", {"ticket_type": "bug", "summary": ""})]

    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
    request = make_request(query="算了", session_id=state.session_id, skip_retrieval=False)

    events = _events([e async for e in platform._agent_think_stream(request, state, memory)])
    assert state.quick_ticket is None
    assert state.quick_project is None
    result = next(e["data"] for e in events if e["event"] == "result")
    assert "quick_ticket" not in result
    assert result.get("project_ask") is not True


@pytest.mark.asyncio
async def test_quick_branch_usp_mention_kept_across_summary_ask(
    platform, make_state, make_request, monkeypatch
):
    """「我要提一个USP的bug单」→ 先追问描述但记住 USP产品；
    补完描述后直接出 USP 版本题，不再让用户选项目。"""
    state = make_state()
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    first = make_request(query="我要提一个USP的bug单", session_id=state.session_id)
    events = _events(
        [
            e
            async for e in platform._quick_ticket_branch(
                first, state, memory, {"ticket_type": "bug", "summary": ""}
            )
        ]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["quick_ticket"] == {"ticket_type": "bug", "stage": "summary"}
    assert state.quick_project == {"name": "USP产品", "code": "000"}

    second = make_request(query="车不动了 有问题", session_id=state.session_id)
    events2 = _events([e async for e in platform._quick_ticket_branch(second, state, memory)])
    result2 = next(e["data"] for e in events2 if e["event"] == "result")
    assert result2.get("version_ask") is True
    assert "project_ask" not in result2
    assert "未来计划版本" in result2["message"]


@pytest.mark.asyncio
async def test_quick_branch_no_info_reply_does_not_loop(platform, make_state, make_request, monkeypatch):
    """补描述追问后用户回答「暂无上述信息」（规划器 summary 仍空）：
    不再重复同一追问，用占位概述继续项目题。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": ""}
    request = make_request(query="暂无上述信息", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(platform, "_get_project_candidates", AsyncMock(return_value=[]))

    events = _events(
        [
            e
            async for e in platform._quick_ticket_branch(
                request, state, memory, {"ticket_type": "bug", "summary": ""}
            )
        ]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert result["project_ask"] is True
    assert state.quick_ticket["summary"] == pipeline_mod._QUICK_SUMMARY_FALLBACK
    assert result["quick_ticket"]["stage"] == "project"


def test_quick_version_ask_mentions_future_versions():
    from ai.agents.AiDiagnosisPlatform.pipeline import _build_quick_version_ask

    text = _build_quick_version_ask("bug", "USP产品")
    assert "未来计划版本" in text
    assert "全部版本…" in text
    assert "以往版本" not in text


@pytest.mark.asyncio
async def test_quick_branch_usp_alias_skips_project_ask(platform, make_state, make_request, monkeypatch):
    """用户说「usp的bug」→ 直接落 USP产品，不再弹项目题，直接出选版本。"""
    state = make_state()
    request = make_request(query="提个bug，编辑外设事件前端会卡住，usp的bug", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(
        platform, "_get_project_candidates", AsyncMock(return_value=[{"name": "客户A", "code": "1"}])
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    events = _events(
        [
            e
            async for e in platform._quick_ticket_branch(
                request, state, memory, {"ticket_type": "bug", "summary": "编辑外设事件前端会卡住"}
            )
        ]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert "project_ask" not in result
    assert result["version_ask"] is True
    assert state.quick_project == {"name": "USP产品", "code": "000"}
    assert result["quick_ticket"]["project"] == "USP产品"


@pytest.mark.asyncio
async def test_quick_branch_usp_denies_non_developer(platform, make_state, make_request, monkeypatch):
    """不在 USP 版本参与人员名单的用户选 USP产品：直接拒绝，不进版本面板、不生成草稿。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    request = make_request(query="1", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=False))

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    result = next(e["data"] for e in events if e["event"] == "result")
    assert not result.get("version_ask")
    assert "版本参与人员" in result["message"]
    assert state.quick_ticket is None
    assert state.quick_project is None
    assert "ticket_draft" not in memory.metadata


@pytest.mark.asyncio
async def test_quick_branch_usp_mention_denies_non_developer_before_summary_ask(
    platform, make_state, make_request, monkeypatch
):
    """「我要提USP的bug单」且无研发资格：立即拒绝，不再追问描述。"""
    state = make_state()
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=False))
    request = make_request(query="我要提一个USP的bug单", session_id=state.session_id)

    events = _events(
        [
            e
            async for e in platform._quick_ticket_branch(
                request, state, memory, {"ticket_type": "bug", "summary": ""}
            )
        ]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert "版本参与人员" in result["message"]
    assert result.get("quick_ticket", {}).get("stage") == "denied"
    assert state.quick_ticket is None
    assert state.quick_project is None


def test_is_usp_requirement_or_bug_ticket_helper():
    for t in ("bug", "fix", "feature", "requirement"):
        assert pipeline_mod._is_usp_requirement_or_bug_ticket(
            {"project": "USP产品", "project_id": "000", "type": t}
        )
        assert pipeline_mod._is_usp_requirement_or_bug_ticket({"project_id": "000", "type": t})
        assert not pipeline_mod._is_usp_requirement_or_bug_ticket(
            {"project": "客户A", "project_id": "1", "type": t}
        )
    for t in ("problem", "support", "other"):
        assert not pipeline_mod._is_usp_requirement_or_bug_ticket(
            {"project": "USP产品", "project_id": "000", "type": t}
        )


@pytest.mark.asyncio
async def test_quick_branch_planner_hint_skips_project_ask(platform, make_state, make_request):
    """规划器已捕捉到项目（简称唯一命中）→ 快速分支直接用，不再弹项目题。"""
    state = make_state()
    request = make_request(query="提个bug，东昇现场车不动", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)

    events = _events(
        [
            e
            async for e in platform._quick_ticket_branch(
                request,
                state,
                memory,
                {"ticket_type": "bug", "summary": "现场车不动"},
                {"name": "河南郑州东昇汽配厂潜伏车项目", "code": "7"},
            )
        ]
    )
    result = next(e["data"] for e in events if e["event"] == "result")
    assert "project_ask" not in result
    assert not result.get("version_ask")  # 非 USP → 直接普通草稿
    review = next(e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "review")
    assert review["draft"]["project"] == "河南郑州东昇汽配厂潜伏车项目"
    assert review["draft"]["project_id"] == "7"


@pytest.mark.asyncio
async def test_confirm_submit_type_switch_prunes_fields_and_applies_version(
    platform, make_state, monkeypatch
):
    """弹窗改类型/改版本：confirm 按最终类型清字段，版本待定/具体版本互斥。"""
    import sys
    import types

    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AiDiagnosisPlatform,
        _save_agent_state,
    )

    state = make_state()
    state.required_fields = None
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    memory.metadata["ticket_draft"] = {
        "type": "bug",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "usp_version": {"id": "usp_v2111", "semver": "v2.11.1"},
        "steps_to_reproduce": "s",
        "expected_result": "e",
        "actual_result": "a",
        "severity": "严重",
        "frequency": "必现",
    }
    await platform._memory_manager.save_memory(memory)

    captured = {}

    class _FakeRec:
        id = 999

    fake_ta = types.ModuleType("ai.core.task_adapter")

    def _upsert(ticket, created_by=""):
        captured.update(ticket)
        return _FakeRec()

    fake_ta.upsert_task = _upsert
    fake_ta.bind_proxy_relation = lambda *a, **k: {}
    fake_ta.rename_chat_record_attachments = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", fake_ta)
    monkeypatch.setattr(platform._memory_manager, "publish_new_ticket", AsyncMock())

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(platform, "_attach_chat_snapshot", _noop)
    monkeypatch.setattr(platform, "_resolve_project", _noop)
    monkeypatch.setattr(
        pipeline_mod,
        "_has_usp_ticket_access",
        AsyncMock(return_value=True),
    )
    real_confirm = AiDiagnosisPlatform.confirm_submit.__get__(platform)

    res = await real_confirm(
        state.session_id,
        overrides={
            "type": "feature",
            "description": "希望支持夜间模式",
            "priority": "高",
            "assigned_to": "user_1",
            "participants": ["tester"],
            "usp_version": {"id": "usp_v2103", "semver": "v2.10.3"},
            "usp_version_pending": False,
        },
        created_by="tester",
    )

    assert res["code"] == 0
    assert captured["type"] == "feature"
    assert captured["description"] == "希望支持夜间模式"
    assert "steps_to_reproduce" not in captured
    assert "severity" not in captured
    assert captured["assigned_to"] == "user_1"
    assert captured["participants"] == ["tester"]
    assert captured["usp_version"] == {"id": "usp_v2103", "semver": "v2.10.3"}
    assert captured["usp_version_pending"] is False

    # 改回待定：清具体版本，Bug 的 version 写「待定」
    memory.metadata["ticket_draft"] = {
        "type": "bug",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "usp_version": {"id": "usp_v2111", "semver": "v2.11.1"},
    }
    await platform._memory_manager.save_memory(memory)
    captured.clear()
    res2 = await real_confirm(
        state.session_id,
        overrides={
            "usp_version": None,
            "usp_version_pending": True,
        },
        created_by="tester",
    )
    assert res2["code"] == 0
    assert captured["usp_version"] is None
    assert captured["usp_version_pending"] is True
    assert captured["version"] == "待定"


@pytest.mark.asyncio
async def test_confirm_submit_save_draft_skips_validation_and_publishes_nothing(
    platform, make_state, monkeypatch
):
    """保存草稿：跳过必填/readiness，落 DRAFT，且不派单、不 pop 后残留会话草稿。"""
    import sys
    import types

    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AiDiagnosisPlatform,
        _save_agent_state,
    )

    state = make_state()
    state.required_fields = ["reproduce_steps"]  # 正式提交会因 readiness 被拦
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    memory.metadata["ticket_draft"] = {
        "type": "feature",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "assigned_to": "u9",
        "usp_version": {"id": "usp_v2111", "semver": "v2.11.1"},
    }
    await platform._memory_manager.save_memory(memory)

    captured = {}

    class _FakeRec:
        id = 1001

    fake_ta = types.ModuleType("ai.core.task_adapter")

    def _upsert(ticket, created_by="", status=None, draft=False):
        captured.update(ticket)
        captured["_draft"] = draft
        return _FakeRec()

    fake_ta.upsert_task = _upsert
    fake_ta.bind_proxy_relation = lambda *a, **k: {}
    fake_ta.rename_chat_record_attachments = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", fake_ta)
    published = AsyncMock()
    monkeypatch.setattr(platform._memory_manager, "publish_new_ticket", published)

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(platform, "_attach_chat_snapshot", _noop)
    monkeypatch.setattr(platform, "_resolve_project", _noop)
    monkeypatch.setattr(
        pipeline_mod,
        "_has_usp_ticket_access",
        AsyncMock(return_value=True),
    )
    real_confirm = AiDiagnosisPlatform.confirm_submit.__get__(platform)

    res = await real_confirm(
        state.session_id, overrides={"priority": "高"}, created_by="tester", save_draft=True
    )

    assert res["code"] == 0
    assert res["data"]["saved_as_draft"] is True
    assert captured["_draft"] is True
    assert captured["assigned_to"] == "u9"  # 目标处理人仍随草稿保存，正式提交时写回
    published.assert_not_awaited()
    assert "ticket_draft" not in memory.metadata


@pytest.mark.asyncio
async def test_quick_branch_none_project_text_builds_no_project_draft(platform, make_state, make_request):
    """聊天题发「没有我的项目」→ 无项目草稿，转普通弹窗全量搜索（不预勾兜底）。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "车不动"}
    state.project_candidates = [{"name": "客户A", "code": "1"}]
    request = make_request(query="没有我的项目", session_id=state.session_id)
    memory = await platform._memory_manager.get_memory(state.session_id)

    events = _events([e async for e in platform._quick_ticket_branch(request, state, memory)])
    review = next(e["data"] for e in events if e["event"] == "status" and e["data"].get("stage") == "review")
    draft = review["draft"]
    assert draft["project"] == ""
    assert draft["quick_intake"] is True
    assert "usp_version" not in draft
    assert state.quick_ticket is None
    assert state.project_via_dialog is True


# ================================================================
# 版本面板回调
# ================================================================


async def _seed_quick_state(platform, state):
    from ai.agents.AiDiagnosisPlatform.pipeline import _save_agent_state

    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    await platform._memory_manager.save_memory(memory)
    return memory


@pytest.mark.asyncio
async def test_prepare_quick_ticket_usp_builds_versioned_draft(platform, make_state, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "充电桩搜不到"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    memory = await _seed_quick_state(platform, state)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    result = await platform.prepare_quick_ticket(
        state.session_id, "USP产品", "000", {"id": "usp_v2103", "semver": "2.10.3"}, created_by="tester"
    )

    assert result["code"] == 0
    assert result["stage"] == "draft_ready"
    draft = result["draft"]
    assert draft["project"] == "USP产品" and draft["project_id"] == "000"
    assert draft["usp_version"] == {"id": "usp_v2103", "semver": "2.10.3"}
    assert memory.metadata["ticket_draft"]["usp_version"]["semver"] == "2.10.3"
    from ai.agents.AiDiagnosisPlatform.pipeline import _load_agent_state

    assert _load_agent_state(memory.metadata).quick_ticket is None


@pytest.mark.asyncio
async def test_prepare_quick_ticket_usp_requires_version(platform, make_state, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "充电桩搜不到"}
    await _seed_quick_state(platform, state)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    result = await platform.prepare_quick_ticket(
        state.session_id, "USP产品", "000", None, created_by="tester"
    )
    assert result["code"] == 1
    assert "版本" in result["message"]


@pytest.mark.asyncio
async def test_prepare_quick_ticket_usp_pending(platform, make_state, monkeypatch):
    """版本待定：不带 usp_version，草稿落 usp_version_pending。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "bug", "summary": "充电桩搜不到"}
    await _seed_quick_state(platform, state)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=True))

    result = await platform.prepare_quick_ticket(
        state.session_id, "USP产品", "000", usp_version=None, usp_version_pending=True, created_by="tester"
    )
    assert result["code"] == 0
    draft = result["draft"]
    assert draft["usp_version_pending"] is True
    assert "usp_version" not in draft
    assert draft["version"] == "待定"
    assert draft["metadata_info"] == {"usp_version_pending": True}


@pytest.mark.asyncio
async def test_prepare_quick_ticket_rejects_unowned_project(platform, make_state, monkeypatch):
    state = make_state()
    state.quick_ticket = {"ticket_type": "feature", "summary": "夜间模式"}
    await _seed_quick_state(platform, state)
    monkeypatch.setattr(platform, "_get_project_candidates", AsyncMock(return_value=[]))

    result = await platform.prepare_quick_ticket(
        state.session_id, "不属于我的项目", "", None, created_by="tester"
    )
    assert result["code"] == 1
    assert "项目" in result["message"]


# ================================================================
# 入库映射
# ================================================================


@pytest.fixture
def task_adapter(monkeypatch):
    """隔离 backend DB 的 task_adapter 桩模块。

    task_adapter 模块级 import app.core.db 会执行 create_all 连库；
    单测用桩模块替换后重新导入。
    """
    import sys
    import types

    class _TaskType:
        PROBLEM, BUG, FIX, FEATURE, REQUIREMENT, RELEASE, SUPPORT, OTHER = (
            "problem",
            "bug",
            "fix",
            "feature",
            "requirement",
            "release",
            "support",
            "other",
        )

    class _TaskPriority:
        URGENT, HIGH, MEDIUM, LOW = ("urgent", "high", "medium", "low")

    class _TaskStatus:
        NEW = "new"
        DRAFT = "draft"

    db_mod = types.ModuleType("app.core.db")
    db_mod.SessionLocal = lambda: None
    monkeypatch.setitem(sys.modules, "app.core.db", db_mod)

    task_mod = types.ModuleType("app.models.task")
    task_mod.Task = object
    task_mod.TaskStatus = _TaskStatus
    task_mod.TaskPriority = _TaskPriority
    task_mod.TaskType = _TaskType
    task_mod.TaskOperationLog = object
    task_mod.OperationType = object
    task_mod.TaskStep = object
    task_mod.TaskParticipant = object
    monkeypatch.setitem(sys.modules, "app.models.task", task_mod)

    metadata_mod = types.ModuleType("app.models.task_metadata")
    metadata_mod.final_resolution = lambda meta: None
    metadata_mod.invalidate_resolution = lambda meta: None
    monkeypatch.setitem(sys.modules, "app.models.task_metadata", metadata_mod)

    database_mod = types.ModuleType("app.core.database")
    database_mod.db_manager = types.SimpleNamespace(get_user=lambda u: None)
    monkeypatch.setitem(sys.modules, "app.core.database", database_mod)

    identity_mod = types.ModuleType("app.core.user_identity")
    identity_mod.to_user_id = lambda raw: (raw or "").strip() or None
    monkeypatch.setitem(sys.modules, "app.core.user_identity", identity_mod)

    participants_mod = types.ModuleType("app.modules.tasks.participant_defaults")
    participants_mod.project_default_participants = lambda *a, **k: []
    monkeypatch.setitem(sys.modules, "app.modules.tasks.participant_defaults", participants_mod)

    sys.modules.pop("ai.core.task_adapter", None)
    try:
        yield _TaskStatus
    finally:
        sys.modules.pop("ai.core.task_adapter", None)


def test_task_fields_store_usp_version(task_adapter):
    """metadata_info.usp_version 映射。"""
    from ai.core.task_adapter import ticket_dict_to_task_fields

    ticket = {
        "session_id": "s1",
        "type": "bug",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "usp_version": {"id": "usp_v2103", "semver": "2.10.3"},
        "version": "2.10.3",
    }
    fields = ticket_dict_to_task_fields(ticket, created_by="tester")
    assert fields["metadata_info"]["usp_version"] == {"id": "usp_v2103", "semver": "2.10.3"}
    assert fields["metadata_info"]["version"] == "2.10.3"
    # 需求单指派：assigned_to 透传到 tasks.assigned_to
    assigned = dict(ticket, assigned_to="user_123")
    afields = ticket_dict_to_task_fields(assigned, created_by="tester")
    assert afields["assigned_to"] == "user_123"
    # 版本待定：只落 pending 标记，不写 usp_version
    pending = dict(ticket, usp_version=None, usp_version_pending=True, version="待定")
    pfields = ticket_dict_to_task_fields(pending, created_by="tester")
    assert pfields["metadata_info"]["usp_version_pending"] is True
    assert "usp_version" not in pfields["metadata_info"]


def test_task_fields_store_source_ticket(task_adapter):
    """引用历史工单：source_ticket_id/title 落 metadata_info，未引用不写。"""
    from ai.core.task_adapter import ticket_dict_to_task_fields

    ticket = {
        "session_id": "s1",
        "type": "feature",
        "title": "支持导出",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "source_ticket_id": 42,
        "source_ticket_title": "二楼车不动",
    }
    fields = ticket_dict_to_task_fields(ticket, created_by="tester")
    assert fields["metadata_info"]["source_ticket_id"] == 42
    assert fields["metadata_info"]["source_ticket_title"] == "二楼车不动"
    plain = ticket_dict_to_task_fields(
        {
            "session_id": "s2",
            "type": "feature",
            "title": "t",
            "description": "d",
        },
        created_by="tester",
    )
    assert "source_ticket_id" not in plain["metadata_info"]
    assert "source_ticket_title" not in plain["metadata_info"]


def test_task_fields_store_multi_source_tickets(task_adapter):
    """多引用：source_ticket_ids/titles 落 metadata_info；旧单值字段保留首张。"""
    from ai.core.task_adapter import ticket_dict_to_task_fields

    ticket = {
        "session_id": "s1",
        "type": "feature",
        "title": "支持导出",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "source_ticket_id": 42,
        "source_ticket_title": "二楼车不动",
        "source_ticket_ids": [42, 43],
        "source_ticket_titles": ["二楼车不动", "希望支持导出"],
    }
    fields = ticket_dict_to_task_fields(ticket, created_by="tester")
    meta = fields["metadata_info"]
    assert meta["source_ticket_id"] == 42
    assert meta["source_ticket_title"] == "二楼车不动"
    assert meta["source_ticket_ids"] == [42, 43]
    assert meta["source_ticket_titles"] == ["二楼车不动", "希望支持导出"]


def test_task_fields_draft_moves_assignee_and_clears_steps(monkeypatch, task_adapter):
    """保存草稿：assigned_to 移到 metadata.draft_assigned_to，清协商节点/截止时间。"""
    import ai.core.task_adapter as ta

    monkeypatch.setattr(ta, "_resolve_step_name", lambda sid: "步骤")
    fields = ta.ticket_dict_to_task_fields(
        {
            "session_id": "s1",
            "type": "feature",
            "title": "t",
            "description": "d",
            "project": "USP产品",
            "project_id": "000",
            "quick_intake": True,
            "assigned_to": "u9",
            "curr_step_id": 3,
            "curr_step_endtime": "2026-12-10T10:00:00",
        },
        created_by="tester",
        status=task_adapter.DRAFT,
    )
    assert fields["status"] == "draft"
    assert fields["assigned_to"] is None
    assert fields["metadata_info"]["draft_assigned_to"] == "u9"
    assert fields["curr_step_id"] is None
    assert fields["curr_step_name"] is None
    assert fields["curr_step_endtime"] is None
    assert fields["deadline_at"] is None


@pytest.mark.asyncio
async def test_confirm_submit_blocks_usp_baseline_for_non_dept(platform, make_state, monkeypatch):
    """不在 USP 版本参与人员名单的用户不能提交 USP 需求单或保存请求草稿。"""
    import sys
    import types

    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AiDiagnosisPlatform,
        _save_agent_state,
    )

    state = make_state()
    state.required_fields = None
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    memory.metadata["ticket_draft"] = {
        "type": "requirement",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "quick_intake": True,
        "usp_version_pending": True,
        "assigned_to": "u1",
    }
    await platform._memory_manager.save_memory(memory)

    called = {"upsert": 0}

    class _FakeRec:
        id = 999

    fake_ta = types.ModuleType("ai.core.task_adapter")

    def _upsert(ticket, created_by="", status=None, draft=False):
        called["upsert"] += 1
        return _FakeRec()

    fake_ta.upsert_task = _upsert
    fake_ta.bind_proxy_relation = lambda *a, **k: {}
    fake_ta.rename_chat_record_attachments = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", fake_ta)

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(platform, "_attach_chat_snapshot", _noop)
    monkeypatch.setattr(platform, "_resolve_project", AsyncMock(return_value=None))
    monkeypatch.setattr(
        pipeline_mod,
        "_has_usp_ticket_access",
        AsyncMock(return_value=False),
    )
    real_confirm = AiDiagnosisPlatform.confirm_submit.__get__(platform)

    res = await real_confirm(state.session_id, overrides={}, created_by="outsider")
    assert res["code"] == 1
    assert "版本参与人员" in res["message"]
    assert called["upsert"] == 0

    # 保存草稿同样拦截
    res2 = await real_confirm(state.session_id, overrides={}, created_by="outsider", save_draft=True)
    assert res2["code"] == 1
    assert called["upsert"] == 0


@pytest.mark.asyncio
async def test_confirm_submit_allows_usp_baseline_for_dept(platform, make_state, monkeypatch):
    """USP 版本参与人员名单成员可提交 USP 入基线需求。"""
    import sys
    import types

    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AiDiagnosisPlatform,
        _save_agent_state,
    )

    state = make_state()
    state.required_fields = None
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    memory.metadata["ticket_draft"] = {
        "type": "requirement",
        "title": "t",
        "description": "d",
        "project": "USP产品",
        "project_id": "000",
        "quick_intake": True,
        "usp_version_pending": True,
        "assigned_to": "u1",
    }
    await platform._memory_manager.save_memory(memory)

    captured = {}

    class _FakeRec:
        id = 1002

    fake_ta = types.ModuleType("ai.core.task_adapter")

    def _upsert(ticket, created_by="", status=None, draft=False):
        captured.update(ticket)
        return _FakeRec()

    fake_ta.upsert_task = _upsert
    fake_ta.bind_proxy_relation = lambda *a, **k: {}
    fake_ta.rename_chat_record_attachments = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", fake_ta)
    monkeypatch.setattr(platform, "_memory_manager", platform._memory_manager)
    monkeypatch.setattr(platform._memory_manager, "publish_new_ticket", AsyncMock())

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(platform, "_attach_chat_snapshot", _noop)
    monkeypatch.setattr(platform, "_resolve_project", AsyncMock(return_value=None))
    monkeypatch.setattr(
        pipeline_mod,
        "_has_usp_ticket_access",
        AsyncMock(return_value=True),
    )
    real_confirm = AiDiagnosisPlatform.confirm_submit.__get__(platform)

    res = await real_confirm(state.session_id, overrides={}, created_by="insider")
    assert res["code"] == 0, res
    assert captured["type"] == "requirement"


@pytest.mark.asyncio
@pytest.mark.parametrize(("authenticated", "ticket_access"), [(True, False), (False, True)])
async def test_prepare_quick_ticket_blocks_non_developer_for_usp(
    platform, make_state, monkeypatch, authenticated, ticket_access
):
    """USP 需求/Bug 仅 USP 版本参与人员可提：具体版本与版本待定都拦截，伪造用户名无效。"""
    state = make_state()
    state.quick_ticket = {"ticket_type": "feature", "summary": "夜间模式"}
    state.quick_project = {"name": "USP产品", "code": "000"}
    memory = await _seed_quick_state(platform, state)
    monkeypatch.setattr(
        platform, "_get_usp_product_project", AsyncMock(return_value={"name": "USP产品", "code": "000"})
    )
    monkeypatch.setattr(pipeline_mod, "_has_usp_ticket_access", AsyncMock(return_value=ticket_access))

    res = await platform.prepare_quick_ticket(
        state.session_id,
        "USP产品",
        "000",
        {"id": "usp_v2103", "semver": "2.10.3"},
        created_by="outsider",
        authenticated=authenticated,
    )
    assert res["code"] == 1
    assert "版本参与人员" in res["message"]
    assert "ticket_draft" not in memory.metadata

    # 版本待定同样是 USP 需求单，不能绕过
    res2 = await platform.prepare_quick_ticket(
        state.session_id, "USP产品", "000", usp_version=None, usp_version_pending=True,
        created_by="outsider", authenticated=authenticated,
    )
    assert res2["code"] == 1
    assert "版本参与人员" in res2["message"]
    assert "ticket_draft" not in memory.metadata


@pytest.mark.asyncio
async def test_confirm_submit_blocks_concrete_usp_version_for_non_dept(platform, make_state, monkeypatch):
    """非 USP 版本参与人员的 USP 需求/Bug 草稿（含版本待定）不能提交。"""
    import sys
    import types

    from ai.agents.AiDiagnosisPlatform.pipeline import (
        AiDiagnosisPlatform,
        _save_agent_state,
    )

    state = make_state()
    state.required_fields = None
    memory = await platform._memory_manager.get_memory(state.session_id)
    _save_agent_state(memory, state)
    memory.metadata["ticket_draft"] = {
        "type": "feature",
        "title": "t",
        "description": "夜间模式",
        "project": "USP产品",
        "project_id": "000",
        "quick_intake": True,
        "usp_version_pending": True,
        "assigned_to": "u1",
    }
    await platform._memory_manager.save_memory(memory)

    called = {"upsert": 0}

    class _FakeRec:
        id = 999

    fake_ta = types.ModuleType("ai.core.task_adapter")

    def _upsert(ticket, created_by="", status=None, draft=False):
        called["upsert"] += 1
        return _FakeRec()

    fake_ta.upsert_task = _upsert
    fake_ta.bind_proxy_relation = lambda *a, **k: {}
    fake_ta.rename_chat_record_attachments = lambda *a, **k: None
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", fake_ta)

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(platform, "_attach_chat_snapshot", _noop)
    monkeypatch.setattr(platform, "_resolve_project", AsyncMock(return_value=None))
    monkeypatch.setattr(
        pipeline_mod,
        "_has_usp_ticket_access",
        AsyncMock(return_value=False),
    )
    real_confirm = AiDiagnosisPlatform.confirm_submit.__get__(platform)

    res = await real_confirm(
        state.session_id,
        overrides={
            "type": "feature",
            "usp_version": {"id": "usp_v2111", "semver": "v2.11.1"},
            "usp_version_pending": False,
        },
        created_by="outsider",
    )
    assert res["code"] == 1
    assert "版本参与人员" in res["message"]
    assert called["upsert"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("candidate", "expected"), [("甲工", "[指定处理人：甲工] "), ("乙工", ""), ("工程师", ""), (None, "")])
@pytest.mark.parametrize("save_draft", [True, False])
async def test_named_quick_ticket_description_survives_project_and_confirm(
    platform, make_state, make_request, monkeypatch, candidate, expected, save_draft
):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    state = make_state()
    memory = await platform._memory_manager.get_memory(state.session_id)
    monkeypatch.setattr(platform, "_quick_project_pool", AsyncMock(return_value=[{"name": "客户项目", "code": "7"}]))
    monkeypatch.setattr(pipeline_mod, "_assignee_is_real", lambda name: name in {"甲工", "乙工"})
    req = make_request(query="给甲工提单，工程师需要支持导出", session_id=state.session_id)
    call = {"ticket_type": "feature", "summary": "支持导出"}
    if candidate:
        call["requested_assignee"] = candidate
    async for _ in platform._quick_ticket_branch(req, state, memory, call):
        pass
    state = pipeline_mod._load_agent_state(memory.metadata)
    reply = make_request(query="1", session_id=state.session_id)
    events = [ev async for ev in platform._quick_ticket_branch(reply, state, memory)]
    draft = next(ev["data"]["draft"] for ev in events if ev["event"] == "status" and "draft" in ev["data"])
    assert draft["description"] == expected + "支持导出"
    assert draft["title"] == "支持导出"
    save = Mock(return_value=SimpleNamespace(id=99))
    monkeypatch.setitem(sys.modules, "ai.core.task_adapter", SimpleNamespace(upsert_task=save))
    monkeypatch.setattr(platform, "_attach_chat_snapshot", AsyncMock())
    monkeypatch.setattr(platform, "_resolve_project", AsyncMock(return_value=None))
    result = await pipeline_mod.AiDiagnosisPlatform.confirm_submit(platform, state.session_id,
        overrides={"description": "支持批量导出"}, created_by="tester", save_draft=save_draft)
    assert result["code"] == 0
    assert save.call_args.args[0]["description"] == expected + "支持批量导出"


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate,expected", [("甲工", "[指定处理人：甲工] "), ("乙工", ""), ("丙工", ""), ("", "")])
async def test_normal_ticket_assignee_scoped_to_current_user_turns(
    platform, make_state, monkeypatch, candidate, expected
):
    import json

    state = make_state()
    memory = await platform._memory_manager.get_memory(state.session_id)
    memory.turns = [{"role": "user", "content": "上一单给乙工"},
                    {"role": "user", "content": "导出失败，这一单给甲工"},
                    {"role": "assistant", "content": "丙工曾处理类似问题"}]
    state.context_start = 1
    monkeypatch.setattr(pipeline_mod, "_assignee_is_real", lambda name: True)
    platform._llm_client.complete = AsyncMock(return_value=json.dumps({
        "description": "导出失败", "requested_assignee": candidate}))
    draft = await platform._build_ticket(state.session_id, state, memory)
    assert draft["description"] == expected + "导出失败"
    assert bool(draft.get("requested_assignee")) == bool(expected)
