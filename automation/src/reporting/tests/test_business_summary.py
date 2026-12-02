"""业务摘要 markdown 的解析测试（供 Actions 运行摘要使用）。"""

from __future__ import annotations

import re

import pytest

from automation.src.reporting.business_report import business_summary_markdown, business_summary_page
from automation.src.reporting.business_scenarios import SOURCE_LABELS

CARD = (
    '<details class="business-scenario" id="scenario-service-ticket-lifecycle">'
    '<summary><span class="module-name">我要摇人</span>'
    "<strong>提单 → 派单 → 处理 → 关闭</strong>"
    '<span class="business-status neutral">部分验证</span>'
    '<span class="coverage">P1 断言</span>'
    '<span class="business-snapshot">触发 · 提单<br>本次验证 · 有接口结果<br>卡点 · 页面闭环待验证</span>'
    "</summary><div class=\"business-body\"></div></details>"
)


def test_summary_lists_each_business_card():
    markdown = business_summary_markdown(CARD)
    assert "| 业务模块 | 主流程 | 结论 | 覆盖级别 | 卡点 |" in markdown
    assert "| 我要摇人 | 提单 → 派单 → 处理 → 关闭 | 部分验证 | P1 断言 | 页面闭环待验证 |" in markdown
    assert "test-report-business" in markdown


def test_summary_unescapes_entities():
    card = CARD.replace("我要摇人", "我要摇人 &lt;测试&gt;")
    markdown = business_summary_markdown(card)
    assert "我要摇人 <测试>" in markdown


def test_summary_without_cards_is_explicit():
    markdown = business_summary_markdown("<html><body>无卡片</body></html>")
    assert "未生成业务场景卡片" in markdown


def test_overdue_summary_uses_only_current_framework_results_and_preserves_other_flows():
    results = [
        overdue_result("test_ticket_deadline_notification", "passed") for _ in range(16)
    ] + [
        overdue_result("test_ticket_overdue_outbox", "passed") for _ in range(3)
    ] + [
        overdue_result("test_ticket_overdue_outbox", "failed", source="quality-api"),
        overdue_result("test_other_infrastructure", "failed"),
    ]

    page = business_summary_page(CARD, results=results)
    markdown = business_summary_markdown(CARD, results=results)
    for summary in (page, markdown):
        assert "超时工单每日通知" in summary
        assert "离线自动化 19/19 通过" in summary
        assert "真实微信送达待验证" in summary
        assert "排程失败时，调度可能误记为成功" in summary
        assert "PRIVATE_PAYLOAD" not in summary
    assert '<span class="badge neutral">部分验证</span></td><td>离线自动化' in page
    assert "超时工单每日通知 | 部分验证 |" in markdown
    assert page.count("<tr><td>") == 2

    for summary in (page, markdown):
        assert "超时工单每日通知测试流程" in summary
        assert summary.index("1. 准备工单") < summary.index("2. 核对首次提醒")
        assert summary.index("2. 核对首次提醒") < summary.index("3. 核对后续每日提醒")
        assert summary.index("3. 核对后续每日提醒") < summary.index("4. 核对工作时间投递")
        assert summary.index("4. 核对工作时间投递") < summary.index("5. 核对周末顺延")
        assert summary.index("5. 核对周末顺延") < summary.index("6. 核对完结后停止提醒")
        assert "操作" in summary and "预期结果" in summary
        assert "已取消的提醒不再投递" in summary


def overdue_result(module, status, source="quality-infra"):
    return {
        "source": SOURCE_LABELS[source],
        "status": status,
        "labels": [{"name": "package", "value": f"tests.infrastructure.{module}"}],
        "name": "PRIVATE_PAYLOAD",
    }


@pytest.mark.parametrize(("statuses", "verdict", "coverage"), [
    ([], "未验证", "本次无专项结果"),
    (["skipped"], "未验证", "0/1 通过"),
    (["passed", "skipped"], "部分验证", "1/2 通过"),
    (["passed", "failed"], "受阻", "1/2 通过"),
    (["broken"], "受阻", "0/1 通过"),
])
def test_overdue_summary_does_not_promote_missing_or_failed_results(statuses, verdict, coverage):
    results = [overdue_result("test_ticket_deadline_notification", status) for status in statuses]

    markdown = business_summary_markdown(CARD, results=results)
    assert f"超时工单每日通知 | {verdict} |" in markdown
    assert coverage in markdown


def test_leadership_steps_expand_for_each_known_flow_without_exposing_evidence():
    inputs = (
        ("service-ticket-lifecycle", "我要摇人", 17, "关闭并重新打开工单"),
        ("service-knowledge-finance", "知识库", 3, "批准归档内容"),
        ("service-learning", "服务号学习", 5, "打开课程、答题并刷新"),
        ("service-challenge", "服务号高价值问题", 2, "作答点赞，截止后评选"),
        ("overdue-notifications", "超时工单每日通知", 6, "核对完结后停止提醒"),
    )
    cards = [
        CARD.replace("scenario-service-ticket-lifecycle", f"scenario-{scenario_id}")
        .replace("我要摇人", module)
        .replace(
            '<div class="business-body"></div>',
            '<div class="business-body"><a href="https://example.test/private">PRIVATE_PAYLOAD</a></div>',
        )
        for scenario_id, module, _, _ in inputs[:-1]
    ]
    unknown = CARD.replace("scenario-service-ticket-lifecycle", "scenario-legacy")
    html_text = "\n".join([*cards, unknown])
    results = [overdue_result("test_ticket_deadline_notification", "passed")]

    for page in (
        business_summary_page(html_text, results=results),
        business_summary_markdown(html_text, results=results),
    ):
        flows = dict(re.findall(r'<details id="flow-([^"]+)">(.*?)</details>', page, re.S))
        assert set(flows) == {scenario_id for scenario_id, *_ in inputs}
        for scenario_id, module, count, expected_step in inputs:
            flow = flows[scenario_id]
            assert f"{module}测试流程（{count} 步）" in flow
            assert flow.count('<th scope="row">') == count
            assert "<th>操作</th><th>预期结果</th>" in flow
            assert expected_step in flow
        assert "页面闭环待验证" in page
        assert "PRIVATE_PAYLOAD" not in page
        assert "https://example.test/private" not in page
        assert "flow-legacy" not in page
