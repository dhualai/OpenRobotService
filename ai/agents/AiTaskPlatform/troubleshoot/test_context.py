"""排查前置块：性质、领域、基线、证据条件与规则。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai.agents.AiTaskPlatform.troubleshoot import context as C


def _ctx(**kw):
    base = dict(
        task_id="1", title="", description="", problem_summary="", task_type="problem",
        project_id="", project_name="", robot_type="", fault_code="",
        occurrence_time="", created_at="", metadata_info=None, collected_info={},
        attachments=[],
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(C, "load_project_baseline", lambda pid, query="": "（未关联项目）")


def test_fault_without_evidence_gets_directions_rule():
    inv = C.build_investigation_context(
        _ctx(title="XQE-1 一直路径规划中", description="现场反馈", robot_type="XQE"),
    )
    text = inv.render()
    assert inv.kind == "fault"
    assert "【工单性质】故障" in text
    assert "调度 · 路径规划" in text
    assert "XQE-1" in text
    assert "没有现场连接，也没有日志附件" in text
    assert "调度领域排查" in text  # 领域流程正文已注入


def test_feature_ticket_has_no_playbook():
    inv = C.build_investigation_context(
        _ctx(task_type="feature", title="希望支持自动排班", description="现场希望增加排班功能"),
    )
    text = inv.render()
    assert inv.is_feature
    assert inv.playbook == ""
    assert "这是需求，不是故障" in text
    assert "调度领域排查" not in text


def test_discuss_and_consult_paths():
    inv = C.build_investigation_context(_ctx(task_type="other", title="你好"))
    assert inv.kind == "unknown"
    assert "先确认这是现场故障还是需求" in inv.render()

    inv = C.build_investigation_context(_ctx(task_type="support", title="USP 怎么配置库位"))
    assert inv.kind == "question"
    assert "先直接回答" in inv.render()


def test_evidence_counts_and_ssh_rule():
    inv = C.build_investigation_context(
        _ctx(title="任务一直调度中", description=""),
        attachment_paths=["robot.log", "shot.png", "other.pdf"],
        ssh_env_id=12,
        has_discussion=True,
    )
    text = inv.render()
    assert "已选择现场环境 #12" in text
    assert "日志附件：1 个" in text
    assert "图片附件：1 个" in text
    assert "其他附件：1 个" in text
    assert "有本期讨论线索" in text
    assert "可用现场 SSH 只读取证" in text


def test_non_dispatch_ticket_has_no_playbook():
    inv = C.build_investigation_context(_ctx(title="服务号登录不上", description="密码正确"))
    text = inv.render()
    assert inv.domain == ""
    assert "不注入调度排查流程" in text
    assert inv.playbook == ""
