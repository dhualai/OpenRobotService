"""业务摘要 markdown 的解析测试（供 Actions 运行摘要使用）。"""

from __future__ import annotations

import json
import re

import pytest

from automation.src.reporting.business_report import (
    business_summary_markdown,
    business_summary_page,
    load_current_learner_course,
    load_learner_course,
    load_s13_bug_result,
    main,
    render_business_scenarios,
)
from automation.src.reporting.business_scenarios import SOURCE_LABELS

CARD = (
    '<details class="business-scenario" id="scenario-service-ticket-lifecycle">'
    '<summary><span class="module-name">我要摇人</span>'
    "<strong>提单 → 派单 → 处理 → 关闭</strong>"
    '<span class="business-status neutral">部分验证</span>'
    '<span class="coverage">P1 断言</span>'
    '<span class="business-snapshot">场景入口：提单<br>本次验证 · 有接口结果<br>卡点 · 页面闭环待验证</span>'
    "</summary><div class=\"business-body\"></div></details>"
)


def test_summary_lists_each_business_card():
    markdown = business_summary_markdown(CARD)
    assert "| 业务模块 | 主流程 | 结论 | 本次验证 | 卡点 |" in markdown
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
        assert "离线规则 · 19/19 通过" in summary
        assert "真实微信送达待验证" in summary
        assert "排程失败时，调度可能误记为成功" in summary
        assert "PRIVATE_PAYLOAD" not in summary
    assert '<span class="badge neutral">部分验证</span></td><td>离线规则' in page
    assert "超时工单每日通知 | 部分验证 |" in markdown
    assert page.count("<tr><td>") == 3
    assert "<td>我要摇人</td><td>工单退回闭环</td>" in page
    assert "| 我要摇人 | 工单退回闭环 | 未验证 |" in markdown
    assert "| 系统业务 | 超时工单每日通知 |" in markdown

    for summary in (page, markdown):
        assert "超时工单每日通知测试流程" in summary
        assert summary.index("1. 准备工单") < summary.index("2. 核对首次提醒")
        assert summary.index("2. 核对首次提醒") < summary.index("3. 核对后续每日提醒")
        assert summary.index("3. 核对后续每日提醒") < summary.index("4. 核对工作时间投递")
        assert summary.index("4. 核对工作时间投递") < summary.index("5. 核对周末顺延")
        assert summary.index("5. 核对周末顺延") < summary.index("6. 核对完结后停止提醒")
        assert 'class="step-role"' in summary and "预期结果" in summary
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
    unknown = (
        CARD.replace("scenario-service-ticket-lifecycle", "scenario-legacy")
        .replace("我要摇人", "后台管理")
        .replace("提单 → 派单 → 处理 → 关闭", "后台管理历史流程")
    )
    html_text = "\n".join([*reversed(cards), unknown])
    results = [overdue_result("test_ticket_deadline_notification", "passed")]

    for page in (
        business_summary_page(html_text, results=results),
        business_summary_markdown(html_text, results=results),
    ):
        flows = dict(re.findall(r'<details id="flow-([^"]+)">(.*?)</details>', page, re.S))
        expected_flows = (
            inputs[0], ("p0-ticket-return", "工单退回闭环", 6, "刷新并回查工单"),
            inputs[-1], *inputs[1:-1],
        )
        assert list(flows) == [scenario_id for scenario_id, *_ in expected_flows]
        summary = page.split('<details id="flow-', 1)[0]
        titles = (
            "工单退回闭环", "超时工单每日通知", "后台管理历史流程",
        )
        positions = [summary.index(title) for title in (*titles, "知识库")]
        assert positions == sorted(positions)
        for scenario_id, module, count, expected_step in expected_flows:
            flow = flows[scenario_id]
            assert f"{module}测试流程（{count} 步）" in flow
            assert flow.count('<th scope="row">') == count
            assert "<th>步骤</th><th>预期结果</th><th>本次结果</th>" in flow
            assert expected_step in flow
        assert "页面闭环待验证" in page
        assert "PRIVATE_PAYLOAD" not in page
        assert "https://example.test/private" not in page
        assert "flow-legacy" not in page


def rule_case(tmp_path, scenario, outcomes, *, source, status="passed"):
    attachments = []
    for step, outcome in outcomes.items():
        path = tmp_path / f"{scenario}-{source}-{status}-{step}-attachment.json"
        path.write_text(json.dumps({
            "scenario": scenario,
            "step": step,
            "outcome": outcome,
            "value": "PRIVATE_PAYLOAD",
        }), encoding="utf-8")
        attachments.append({"name": "业务验收证据", "source": path.name})
    return {
        "source": SOURCE_LABELS[source], "status": status,
        "directory": tmp_path,
        "labels": [{"name": "businessScenario", "value": scenario}],
        "attachments": attachments,
    }


def public_flow_steps(page, scenario_id):
    flow = re.search(rf'<details id="flow-{scenario_id}">(.*?)</details>', page, re.S).group(1)
    return re.findall(r'<tr><th scope="row">.*?</th><td>.*?</td><td>(.*?)</td></tr>', flow)


def test_step_actuals_require_same_run_attachment_and_right_source(tmp_path):
    scenario = "service-knowledge-finance"
    card = CARD.replace("scenario-service-ticket-lifecycle", f"scenario-{scenario}")
    card = card.replace(
        '<div class="business-body"></div>',
        '<div class="business-body">历史页面实跑通过 PRIVATE_HISTORY</div>',
    )
    results = [
        rule_case(tmp_path, scenario, {"content": "passed", "reject": "failed"},
                  source="service-account-rules", status="failed"),
        rule_case(tmp_path, scenario, {"approve": "passed"}, source="quality-api"),
        rule_case(tmp_path, scenario, {"approve": "passed"}, source="service-account-rules", status="skipped"),
        rule_case(tmp_path, "service-ticket-lifecycle", {"S01": "passed"}, source="service-account-ui"),
    ]
    for report in (business_summary_page, business_summary_markdown):
        public = report(card + CARD, results=results)
        steps = public_flow_steps(public, scenario)
        assert steps == [
            "后台规则通过 · 知识未发布，三类奖励均已进入待审核",
            "本次未验证",
            "后台规则未通过 · 断言未通过",
        ]
        assert public_flow_steps(public, "service-ticket-lifecycle") == ["本次未验证"] * 17
        assert '<p class="flow-source">来源 · 服务号测试站页面</p>' in public
        assert '<p class="flow-source">来源 · 服务号后台规则检查（观察项）</p>' in public
        assert "后台规则验证" in public
        assert "测试站页面实跑" not in public
        assert "PRIVATE_PAYLOAD" not in public and "PRIVATE_HISTORY" not in public


def overdue_case(module, name, status="passed", **parameters):
    result = overdue_result(module, status)
    result.update(
        fullName=f"automation.tests.infrastructure.{module}#{name}",
        parameters=[{"name": key, "value": value} for key, value in parameters.items()],
    )
    return result


def test_overdue_actuals_require_step_evidence_and_split_real_delivery():
    dag = "test_ticket_deadline_notification"
    outbox = "test_ticket_overdue_outbox"
    results = [
        overdue_case(dag, "test_does_not_schedule_outside_daily_window", seconds="-1"),
        overdue_case(dag, "test_overdue_window_sends_occurrence_to_each_recipient", day="0", seconds="0"),
        overdue_case(dag, "test_overdue_window_sends_occurrence_to_each_recipient", day="1", seconds="3599"),
        overdue_case(outbox, "test_each_workday_delivers_one_reminder_per_recipient"),
        overdue_case(outbox, "test_weekend_reminders_merge_and_wait_until_working_time"),
        overdue_case(outbox, "test_weekend_reminders_merge_and_wait_until_working_time", status="failed"),
        overdue_case(outbox, "test_cancelled_reminders_are_not_delivered", status="skipped"),
    ]
    steps = public_flow_steps(business_summary_page("", results=results), "overdue-notifications")
    assert steps[0].startswith("模拟排程通过")
    assert steps[1:3] == ["本次未验证"] * 2
    assert steps[3].startswith("模拟投递通过")
    assert "<br>真实微信送达本次未验证。" in steps[3]
    assert steps[4:] == ["离线断言未通过", "本次未验证"]

def test_summary_page_omits_mock_only_flows():
    """只有 Mock 证据的流程不进摘要页，但要说明它们在哪。"""
    card = CARD.replace("scenario-service-ticket-lifecycle", "scenario-incident-create")
    page = business_summary_page(card)
    assert "flow-incident-create" not in page
    assert "Mock 车道验证：" in page
    assert "提单 → 接单" in page

    markdown = business_summary_markdown(card)
    assert "incident-create" not in markdown
    assert "我要摇人 | 提单 → 派单" not in markdown

def test_summary_page_omits_contract_only_flows():
    """页面不可达的流程（暂停）同样不进摘要页，并说明原因。"""
    card = CARD.replace("scenario-service-ticket-lifecycle", "scenario-work-order-pause")
    page = business_summary_page(card)
    assert "flow-work-order-pause" not in page
    assert "页面暂无入口（接口契约验证）" in page
    assert "接单 → 申请暂停 → 确认暂停" in page

    markdown = business_summary_markdown(card)
    assert "work-order-pause" not in markdown


@pytest.mark.parametrize(("course_changes", "expected"), [
    ({}, ["测试站页面通过"] * 3),
    ({"submitted": 1, "scored": 1, "persisted": 0, "submit_http_status": 403,
      "list_progress": "unknown", "detail_progress": "unknown"},
     ["测试站页面未通过", "本次未验证", "本次未验证"]),
    ({"scored": 1, "persisted": 0, "list_progress": "unknown", "detail_progress": "unknown"},
     ["测试站页面通过", "测试站页面未通过", "本次未验证"]),
    ({"persisted": 0, "list_progress": "failed", "detail_progress": "unknown"},
     ["测试站页面通过", "测试站页面通过", "测试站页面未通过"]),
])
def test_current_learner_evidence_renders_submission_score_and_progress(tmp_path, course_changes, expected):
    commit = "a" * 40
    saved = {
        "run": {
            "commit": commit, "deployment_commit": commit, "run_id": "123",
            "environment": "service-account-test", "application_trees_match": True,
            "deployment_drift": False, "run_url": "https://github.com/dhualai/OpenRobotService/actions/runs/123",
        },
        "course": {
            "course_title": "教材 PRIVATE_TEST_RECORD", "course_version": 1, "total": 2, "submitted": 2,
            "scored": 2, "correct": 1, "persisted": 2, "detail_answered": 2,
            "list_progress": "passed", "detail_progress": "passed", "submit_http_status": 200,
            **course_changes,
        },
    }
    (tmp_path / "learner-course-run.json").write_text(json.dumps(saved), encoding="utf-8")
    evidence = load_current_learner_course(tmp_path, commit=commit)
    assert evidence is not None
    assert load_current_learner_course(tmp_path, commit="b" * 40) is None
    card = CARD.replace("scenario-service-ticket-lifecycle", "scenario-service-learning")
    for render in (business_summary_page, business_summary_markdown):
        report = render(card, learner_course=evidence)
        assert [cell.split(" · ")[0] for cell in public_flow_steps(report, "service-learning")[-3:]] == expected
        assert "PRIVATE_TEST_RECORD" not in report
    page = business_summary_page(card, commit=commit, deployment_run_id="456", deployment_run_attempt="2")
    assert '<h1>自动化验收报告</h1>' in page
    assert '<meta name="report-deployment-run-id" content="456">' in page
    assert '<meta name="report-deployment-run-attempt" content="2">' in page


def test_historical_learner_does_not_set_current_report_verdict_or_steps(tmp_path):
    saved = {
        "run": {
            "commit": "a" * 40, "deployment_commit": "a" * 40, "run_id": "123",
            "environment": "service-account-test", "application_trees_match": True,
            "deployment_drift": False, "run_url": "https://github.com/dhualai/OpenRobotService/actions/runs/123",
        },
        "course": {
            "course_title": "隔离课程", "course_version": 1, "total": 2, "submitted": 0,
            "scored": 0, "correct": 0, "persisted": 0, "list_progress": "unknown",
            "detail_progress": "unknown", "submit_http_status": 403,
        },
    }
    (tmp_path / "learner-course-run.json").write_text(json.dumps(saved), encoding="utf-8")
    old = load_learner_course(tmp_path, environment="service-account-test", commit="b" * 40)
    html = render_business_scenarios([], learner_course=old)
    assert "独立实跑参考" in html
    for render in (business_summary_page, business_summary_markdown):
        report = render(html, learner_course=old)
        assert "提交答案受阻" not in report
        assert public_flow_steps(report, "service-learning")[-1] == "本次未验证"


_S13_IDENTITY = {
    "deployment_commit": "a" * 40,
    "deployment_id": "31",
    "deployment_run_id": "32",
    "deployment_run_attempt": "1",
    "gate_run_id": "33",
    "gate_run_attempt": "2",
}
_S13_EXPECTED = {
    "commit": _S13_IDENTITY["deployment_commit"],
    "deployment_id": _S13_IDENTITY["deployment_id"],
    "deployment_run_id": _S13_IDENTITY["deployment_run_id"],
    "deployment_run_attempt": _S13_IDENTITY["deployment_run_attempt"],
    "run_id": _S13_IDENTITY["gate_run_id"],
    "run_attempt": _S13_IDENTITY["gate_run_attempt"],
}
_S13_TICKET_LINK = "https://usp.ep-zl.com/t/app/call/ticket/db_871"


def test_current_s13_bug_is_in_full_report_and_summaries(tmp_path, monkeypatch):
    for name, value in {
        "GITHUB_SHA": _S13_EXPECTED["commit"],
        "DEPLOYMENT_ID": _S13_EXPECTED["deployment_id"],
        "DEPLOYMENT_RUN_ID": _S13_EXPECTED["deployment_run_id"],
        "DEPLOYMENT_RUN_ATTEMPT": _S13_EXPECTED["deployment_run_attempt"],
        "GITHUB_RUN_ID": _S13_EXPECTED["run_id"],
        "GITHUB_RUN_ATTEMPT": _S13_EXPECTED["run_attempt"],
    }.items():
        monkeypatch.setenv(name, value)
    evidence = tmp_path / "s13-bug-result.json"
    evidence.write_text(json.dumps({
        **_S13_IDENTITY, "status": "created", "ticket_id": 871,
        "ticket_url": "https://untrusted.invalid/bug", "affected": ["lifecycle", "rework", "transfer"],
    }), encoding="utf-8")
    results = tmp_path / "allure"
    results.mkdir()
    report = tmp_path / "report.html"
    markdown = tmp_path / "summary.md"
    summary = tmp_path / "summary.html"
    main([
        "--results", str(results), "--out", str(report),
        "--summary-out", str(markdown), "--summary-html-out", str(summary),
        "--s13-bug-result", str(evidence), "--deployment-commit", _S13_EXPECTED["commit"],
    ])
    for output in (report, markdown, summary):
        content = output.read_text(encoding="utf-8")
        assert "已新建测试 Bug" in content
        assert _S13_TICKET_LINK in content
        assert "我要摇人、打回重验、转派" in content
        assert "untrusted.invalid" not in content


@pytest.mark.parametrize("wrong_field", list(_S13_IDENTITY) + ["ticket_id"])
def test_s13_report_omits_previous_runs_and_invalid_ticket_links(tmp_path, wrong_field):
    evidence = tmp_path / "s13-bug-result.json"
    evidence.write_text(json.dumps({
        **_S13_IDENTITY, "status": "linked", "ticket_id": 871, wrong_field: "99",
    }), encoding="utf-8")
    result = load_s13_bug_result(evidence, **_S13_EXPECTED)
    report = business_summary_page(CARD, s13_bug_result=result)
    assert "自动提单" not in report
    assert _S13_TICKET_LINK not in report


def test_report_without_s13_candidate_omits_filing_section(tmp_path):
    result = load_s13_bug_result(tmp_path / "s13-bug-result.json", **_S13_EXPECTED)
    report = business_summary_page(CARD, s13_bug_result=result)
    assert "自动提单" not in report


@pytest.mark.parametrize(
    ("status", "reason", "text"),
    [
        ("linked", "existing", "已关联已有测试 Bug"),
        ("not_confirmed", "no_matching_recheck", "未确认同一缺陷"),
        ("failed", "lookup_failed", "提单失败"),
        ("unconfirmed", "create_uncertain", "提单结果未确认"),
    ],
)
def test_s13_report_distinguishes_publication_results(tmp_path, status, reason, text):
    evidence = tmp_path / "s13-bug-result.json"
    evidence.write_text(json.dumps({
        **_S13_IDENTITY, "status": status, "reason": reason, "ticket_id": 871,
    }), encoding="utf-8")
    result = load_s13_bug_result(evidence, **_S13_EXPECTED)
    report = business_summary_page(CARD, s13_bug_result=result)
    assert text in report
    assert (_S13_TICKET_LINK in report) == (status == "linked")
