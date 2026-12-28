"""提单门禁单元测试：_can_submit / _assess_ticket_readiness / _check_required_fields。

完整对话/按钮/混合提单链路走真实 pipeline，覆盖在 test_ticket_submit.py 与
test_conversation_logic.py；本文件只直接测这三个生产判定函数。
"""

import pytest

from ai.agents.AiDiagnosisPlatform.pipeline import (
    AgentState,
    _assess_ticket_readiness,
    _can_submit,
    _check_required_fields,
)


def make_state(phase="idle", problem_summary="", **kwargs):
    defaults = dict(session_id="test-session", phase=phase, problem_summary=problem_summary)
    defaults.update(kwargs)
    return AgentState(**defaults)


class TestCanSubmit:
    """_can_submit：刚提完单（last_submitted_ticket）+ 无新问题 → 拦截"""

    def test_submit_gate_matrix(self):
        # 从没提过单 → 一律允许（不管 phase/problem）
        assert _can_submit(make_state("idle", ""))[0] is True
        assert _can_submit(make_state("resolved", ""))[0] is True
        assert _can_submit(make_state("diagnosing", "故障"))[0] is True
        assert _can_submit(AgentState(session_id="new"))[0] is True

        # 刚提完单 + 无新 problem → 拦截
        blocked = make_state("resolved", "", last_submitted_ticket={"ticket_id": "T-1"})
        ok, reason = _can_submit(blocked)
        assert ok is False
        assert "新问题" in reason or "新现象" in reason

        # 刚提完单 + 用户又发了新消息 → 放行
        assert (
            _can_submit(
                make_state(
                    "resolved",
                    "另一台车报错",
                    last_submitted_ticket={"ticket_id": "T-1"},
                    user_spoke_after_submit=True,
                )
            )[0]
            is True
        )


class TestAssessTicketReadiness:
    """required_fields 全非空才就绪；project 字段不参与判定。"""

    def test_empty_required_fields_is_ready(self):
        assert _assess_ticket_readiness(make_state("diagnosing", "故障")) == (True, [])

    def test_missing_required_field_reports_label(self):
        state = make_state("diagnosing", "故障", required_fields={"robot_type": "车型"})
        ready, missing = _assess_ticket_readiness(state)
        assert ready is False and missing == ["车型"]

        state.collected_info["robot_type"] = "XQE"
        assert _assess_ticket_readiness(state) == (True, [])

    def test_project_field_is_ignored(self):
        state = make_state("diagnosing", "故障", required_fields={"project": "所属项目"})
        assert _assess_ticket_readiness(state) == (True, [])


class TestCheckRequiredFields:
    """弹窗确认的 project 铁律校验（project 或 project_id 至少一个非空）。"""

    @pytest.mark.parametrize(
        "ticket,ok",
        [
            ({"project": "华大基地"}, True),
            ({"project_id": "P-123"}, True),
            ({"project": "", "project_id": ""}, False),
            ({}, False),
        ],
    )
    def test_check_required_fields(self, ticket, ok):
        result = _check_required_fields(ticket)
        assert result["ok"] is ok
        if not ok:
            assert "project" in result["missing"]
            assert "项目" in result["prompt"]
