"""discuss_flow 与现场取证能力的接线测试。

discuss() 是个超大方法，没法整体单测；沿用仓库已有做法（regression/test_replay_cases.py）：
用源码结构断言钉住关键接线，用纯函数测试钉住规则内容。
"""
from __future__ import annotations

import inspect
import re

from ai.agents.AiTaskPlatform.handlers import discuss_flow as D

# discuss() 入口只做运行登记/去重，排查主体现在 _discuss_impl
SRC = inspect.getsource(D.DiscussFlow._discuss_impl)


def test_forensic_caps_constant_matches_registered_capabilities():
    from ai.agents.AiTaskPlatform.capabilities.core.registry import CapabilityRegistry
    import ai.agents.AiTaskPlatform.capabilities  # noqa: F401  触发注册
    for c in D._USP_FORENSIC_CAPS:
        assert CapabilityRegistry.get(c) is not None


def test_resource_guard_gates_forensics_on_selected_env():
    guard = SRC[SRC.index("_RESOURCE_GUARD = {"):]
    guard = guard[:guard.index("}\n")]
    assert "_USP_FORENSIC_CAPS" in guard and "usp_env_id is not None" in guard


def test_env_id_is_injected_under_dedicated_key_not_usp_env_id():
    # 提前注入 usp_env_id 会让 log_analyze 对上传的日志包做 SSH 补拉：必须走专用键
    m = re.search(r'runtime_ctx\["usp_ssh_env_id"\]\s*=\s*usp_env_id', SRC)
    assert m
    first_usp_env_inject = SRC.find('runtime_ctx["usp_env_id"]')
    assert first_usp_env_inject == -1 or first_usp_env_inject > m.start()
    # 专用键在资源守卫之前就位
    assert m.start() < SRC.index("_RESOURCE_GUARD = {")
    assert "pull_recent_usp_logs" not in SRC
    assert "probe_usp_robot_live" not in SRC


def test_forensics_rules_are_injected_before_supervisor_runs():
    rules_pos = SRC.index("_usp_forensics_rules(")
    assert rules_pos < SRC.index("await supervisor.run(")
    assert "task_ctx_for_plan +=" in SRC[rules_pos - 120:rules_pos]


def test_forensic_results_have_labels_and_failures_are_surfaced_to_the_answer():
    for label in ("现场日志取证", "现场车态", "现场Ray服务状态"):
        assert label in SRC
    assert "[现场取证失败说明]" in SRC
    assert "没取到不等于现场没发生" in SRC


def test_rules_text_covers_time_semantics_and_single_dispatch():
    text = D._usp_forensics_rules("2026-12-03 22:20:00")
    assert "必须带日期" in text and "CST" in text
    assert "2026-12-03 22:20:00" in text                      # 已知发生时间要给调度器
    assert "不写 at" in text and "同一能力一轮只派一次" in text
    # 评测发现：模型偶尔写 complexity=simple 却带了 plan，护栏会清空 plan → 取证静默不发生
    assert "complexity 必须与 plan 一致" in text
    assert "必须派 usp_ray_status" in text and "历史日志优先于实时快照" in text
    assert "ask_user=true" in text                            # 没时间不许猜
    # 没有时间点的问法（最后日志 / 有没有心跳）：走最新模式与同义词关键词，不许因为没时间就放弃
    assert "params.mode=latest" in text and "params.keywords 填关键词" in text
    assert "/state]" in text and "ALIVE" in text and "update_robot_states" in text  # 心跳按对象区分，且不把平台内部循环当心跳
    assert "动态地图没有 ALIVE 行" in text
    assert "taskNodeId" in text and "不要因此反问用户" in text
    assert "只问「最新 / 最后一条 / 有没有心跳」" in text
    assert "命中为 0 不等于没发生" in text
    for c in D._USP_FORENSIC_CAPS:
        assert c in text


def test_rules_text_without_known_time_says_so():
    assert "尚未确定故障发生时间" in D._usp_forensics_rules("")


def test_forensics_rules_include_algorithm_skill():
    text = D._usp_forensics_rules("")
    assert "【算法故障排查技能】" in text
    assert "同名 Actor 可以有历史 DEAD 实例" in text
    assert "robotTypes" in text and "有向节点对" in text
    assert "name: usp-algorithm-forensics" not in text


def test_base_forensics_rule_survives_missing_skill(monkeypatch, tmp_path):
    from ai.agents.AiTaskPlatform.troubleshoot import playbook

    monkeypatch.setattr(playbook, "_SKILLS_ROOT", tmp_path)
    monkeypatch.setattr(playbook, "read_skill", playbook.read_skill.__wrapped__)
    text = D._usp_forensics_rules("2026-12-09 21:51:18")
    assert "2026-12-09 21:51:18" in text
    assert all(cap in text for cap in D._USP_FORENSIC_CAPS)
    assert "【算法故障排查技能】" not in text
