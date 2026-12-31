"""DispatchFlow 端到端集成测试：覆盖 Step0 / 双树 / Step7 主流程。

全 mock，不连库/LLM/Qdrant/Redis。
运行（仓库根）：
    pytest ai/agents/AiDiagnosisPlatform/assigner/tests/test_dispatch_flow.py -v
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow
from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    AssignmentResult,
    EngineerProfile,
    TicketContext,
)


def _eng(eid="u1", name="张三", dept="智能规划研究院", job_level=1) -> EngineerProfile:
    return EngineerProfile(
        id=eid,
        name=name,
        department=dept,
        job_level=job_level,
        responsibility_modules={"调度USP": {"监控": ["路径规划"]}},
        duty_text="负责路径规划",
    )


def _ticket(**kw) -> TicketContext:
    base = dict(id="t-e2e", title="车辆故障", problem_description="车停了", status="new")
    base.update(kw)
    return TicketContext(**base)


def _cfg(**kwargs):
    data = dict(
        preferred_assignee_enabled=True,
        preferred_assignee_force_keep=True,
        history_recall={},
        vague_strong_signals={"enabled": True},
    )
    data.update(kwargs)
    return SimpleNamespace(**data)


class TestStep0DirectAssign:
    """路径 A：Step0 强信号指定人 → 直接返回。"""

    def test_strong_signal_skips_pipeline(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u-zhang", "张三")]

        async def _go():
            return await flow.aassign(_ticket(title="指定处理人：张三"), engs)

        result = asyncio.run(_go())
        assert result.engineer_id == "u-zhang"
        assert result.preferred_id == "u-zhang"
        assert result.matched_pref is True


class TestVagueSevereSkipsToStep7:
    """路径 B：dispatch_hint=severe → 跳过双树，直接 Step7。"""

    def test_severe_dispatch_hint_goes_step7(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]
        ticket = _ticket(dispatch_hint="severe")
        dt_mock = AsyncMock(return_value=None)

        async def _go():
            with (
                patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                    dt_mock,
                ),
                patch.object(flow, "_resolve_contact_assignee", return_value="u1"),
                patch.object(flow, "_resolve_creator_id", return_value=None),
                patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
                patch.object(flow, "_load_project_row", return_value=None),
                patch.object(flow, "_config_project_manager", return_value=("u-cfg", "配置经理")),
                patch.object(flow, "_active_users", return_value=dict.fromkeys({"u1", "u-cfg"}, "")),
            ):
                return await flow.aassign(ticket, engs)

        result = asyncio.run(_go())
        assert result.engineer_id == "u1"
        assert result.decision_type == "fallback"
        dt_mock.assert_not_awaited()


class TestDualTreeSuccess:
    """路径 C：双树给出人选 → 保留双树痕迹与候选快照。"""

    def test_dual_tree_result_finalized(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]
        dt_res = AssignmentResult(
            engineer_id="u2",
            engineer_name="乙",
            confidence_score=0.88,
            reasoning="问题现象与负责范围匹配。",
            decision_type="auto",
            profile={"dual_tree": {"source": "resp_trees", "sides": ["技能", "组织"], "domains": "调度系统"}},
            candidates=[{"rank": 1, "engineer_id": "u2", "name": "乙", "tags": ["双路命中"]}],
        )

        async def _go():
            with (
                patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                    AsyncMock(return_value=dt_res),
                ),
                patch.object(flow, "_resolve_contact_assignee", return_value=None),
                patch.object(flow, "_resolve_creator_id", return_value=None),
                patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
            ):
                return await flow.aassign(_ticket(), engs)

        out = asyncio.run(_go())
        assert out.engineer_id == "u2"
        assert out.profile["dept"] == "智能规划研究院"
        assert out.profile["dual_tree"]["source"] == "resp_trees"
        assert out.candidates[0]["tags"] == ["双路命中"]


class TestDualTreeNoneFallsBackToStep7:
    """路径 D：双树未出结果 → Step7 派对接人。"""

    def test_dt_none_falls_back_to_contact(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]

        async def _go():
            with (
                patch(
                    "ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter.run_dual_tree",
                    AsyncMock(return_value=None),
                ),
                patch.object(flow, "_resolve_contact_assignee", return_value="u1"),
                patch.object(flow, "_resolve_creator_id", return_value=None),
                patch.object(flow, "_resolve_prev_assignee_id", return_value=None),
                patch.object(flow, "_load_project_row", return_value=None),
                patch.object(flow, "_config_project_manager", return_value=None),
                patch.object(flow, "_active_users", return_value=dict.fromkeys({"u1"}, "")),
            ):
                return await flow.aassign(_ticket(), engs)

        result = asyncio.run(_go())
        assert result.engineer_id == "u1"
        assert result.decision_type == "fallback"
        assert (result.profile or {}).get("unassignable") is not True


class TestEmptyEngineersRaises:
    """异常流程：工程师列表为空 → ValueError。"""

    def test_empty_engineers_raises_value_error(self):
        flow = DispatchFlow()
        flow._config = _cfg()

        with pytest.raises(ValueError, match="工程师列表为空"):
            asyncio.run(flow.aassign(_ticket(), []))


class TestEmptyTitleAndDescriptionRaises:
    """异常流程：标题和描述都空 → ValueError。"""

    def test_empty_title_desc_raises(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng()]

        with pytest.raises(ValueError, match="问题描述和标题均为空"):
            asyncio.run(
                flow.aassign(
                    TicketContext(id="t", title="", problem_description="", status="new"),
                    engs,
                )
            )


# 这些用例直接传规范用户 ID，避免混跑时后端 db_manager 桩返回 MagicMock。
@patch("ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow._user_id", new=lambda value: value)
class TestFinalizeAssignment:
    """_finalize_assignment：画像/候选快照/preferred 标记组装。"""

    def test_profile_attached_to_winner(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲"), _eng("u2", "乙")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="auto",
        )

        out = flow._finalize_assignment(
            _ticket(),
            result,
            engs,
            "双树派单",
            "[派单:t-e2e]",
            specified_unresolved=None,
        )
        assert out.profile is not None
        assert out.profile["dept"] == "智能规划研究院"
        assert out.candidates is not None
        assert len(out.candidates) >= 2

    def test_preferred_matched_flag(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="auto",
        )

        out = flow._finalize_assignment(
            _ticket(preferred_assignee="u1"),
            result,
            engs,
            "test",
            "[派单:t-e2e]",
            specified_unresolved=None,
        )
        assert out.matched_pref is True

    def test_preferred_not_matched_flag(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="auto",
        )

        out = flow._finalize_assignment(
            _ticket(preferred_assignee="u-other"),
            result,
            engs,
            "test",
            "[派单:t-e2e]",
            specified_unresolved=None,
        )
        assert out.matched_pref is False

    def test_no_preferred_assignee_no_flag(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="auto",
        )

        out = flow._finalize_assignment(
            _ticket(),
            result,
            engs,
            "test",
            "[派单:t-e2e]",
            specified_unresolved=None,
        )
        assert out.matched_pref is None

    def test_specified_unresolved_in_profile(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="fallback",
        )

        out = flow._finalize_assignment(
            _ticket(),
            result,
            engs,
            "Step7兜底",
            "[派单:t-e2e]",
            specified_unresolved="王五",
        )
        assert out.profile.get("specified_name") == "王五"

    def test_pref_incomplete_guard_in_profile(self):
        flow = DispatchFlow()
        flow._config = _cfg()
        engs = [_eng("u1", "甲")]
        result = AssignmentResult(
            engineer_id="u1",
            engineer_name="甲",
            confidence_score=0.9,
            reasoning="ok",
            decision_type="fallback",
        )

        out = flow._finalize_assignment(
            _ticket(),
            result,
            engs,
            "Step7兜底",
            "[派单:t-e2e]",
            specified_unresolved=None,
            pref_incomplete_first_guard=True,
        )
        assert out.profile.get("pref_incomplete_first_guard") is True
