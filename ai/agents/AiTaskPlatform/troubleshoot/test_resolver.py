"""工单性质判定与调度领域定位。"""
from __future__ import annotations

from ai.agents.AiTaskPlatform.troubleshoot import resolver as R


def test_kind_follows_ticket_type():
    assert R.classify_kind("problem", "车辆离线")[0] == R.KIND_FAULT
    assert R.classify_kind("bug", "规划失败")[0] == R.KIND_FAULT
    assert R.classify_kind("feature", "希望支持多车编队")[0] == R.KIND_FEATURE
    assert R.classify_kind("support", "怎么配置库位")[0] == R.KIND_QUESTION


def test_problem_typed_but_requirement_worded_is_feature():
    kind, reason = R.classify_kind("problem", "希望支持自动排班", "现场希望增加排班功能")
    assert kind == R.KIND_FEATURE
    assert "需求" in reason


def test_problem_typed_with_any_fault_word_stays_fault():
    # 有明确故障词时不纠正提单类型，避免把故障当成需求放过
    assert R.classify_kind("problem", "希望支持自动排班", "但今天任务下发失败")[0] == R.KIND_FAULT


def test_negated_fault_phrase_does_not_flip_feature():
    # 「没有故障现象 / 无异常」是否定，不能当故障信号
    assert R.classify_kind(
        "problem", "希望支持多车编队功能", "客户希望增加多车编队能力，没有故障现象"
    )[0] == R.KIND_FEATURE


def test_unknown_when_no_signal():
    assert R.classify_kind("other", "你好", "")[0] == R.KIND_UNKNOWN
    assert R.classify_kind("", "", "")[0] == R.KIND_UNKNOWN


def test_resolve_planning_domain():
    domain, why = R.resolve_domain("华川项目 XP1151 一直路径规划中")
    assert domain == "路径规划"
    assert "规划" in why


def test_resolve_comms_domain():
    assert R.resolve_domain("车端离线，心跳丢失")[0] == "通信和车端适配"


def test_non_dispatch_ticket_has_no_domain():
    assert R.resolve_domain("服务号登录不上")[0] == ""


def test_dispatch_without_specifics_is_unclassified():
    assert R.resolve_domain("USP 现场有个问题")[0] == "未细分"


def test_platform_issue_is_not_dispatch_domain():
    assert R.resolve_domain("工单讨论区带图评论附件上传报401")[0] == ""
    assert R.resolve_domain("智能派单提醒重复发送两份")[0] == ""


def test_platform_title_wins_over_usp_words_in_body():
    # 标题是平台派单问题，正文提到地图/车辆，也不能判成调度领域
    assert R.resolve_domain(
        "工单处理人派单错误需重新派单",
        "该工单涉及的地图是华川项目地图，车辆编号 XQE-1",
    )[0] == ""


def test_platform_issue_with_usp_words_still_excluded():
    # 正文顺带提到车辆，但问题本身是平台评论/附件上传
    assert R.resolve_domain(
        "摇人吧提工单后，工单讨论区带图评论附件上传报401，车辆数据看不到"
    )[0] == ""


def test_real_phenomena_route_to_domain():
    assert R.resolve_domain("车辆不动，无法移动")[0] == "通信和车端适配"
    assert R.resolve_domain("任务执行中交管触发导致车辆不避让险相撞")[0] == "路径规划"
    assert R.resolve_domain("部署调度系统磁盘空间不足")[0] == "运维"


def test_vehicle_execution_and_license_domains():
    assert R.resolve_domain("XQC任务后货叉不复位")[0] == "车端执行"
    assert R.resolve_domain("切回自动模式后车辆后退至上一站点")[0] == "车端执行"
    assert R.resolve_domain("使用usp的系统ID申请license报错")[0] == "运维"


def test_evidence_hints_follow_domain():
    assert "usp_ray_status" in R.evidence_hints("路径规划")
    assert R.evidence_hints("不存在") == []
