from automation.src.reporting.api_acceptance_report import api_log_links
from automation.src.reporting.business_report import browser_acceptance_log_links, business_summary_page


SHA = "a" * 40
IDENTITY = {"run_id": "631", "attempt": "2", "commit": SHA}


def test_missing_actions_metadata_keeps_links_to_the_same_attempt():
    jobs = [{"jobs": None}, {"jobs": [
        {"id": 88, "name": "Automation tests (non-blocking)", "run_id": 631, "run_attempt": 2, "steps": None},
    ]}]
    links = api_log_links(IDENTITY, jobs, "example/service")
    assert links["quality-api"] == "https://github.com/example/service/actions/runs/631/job/88"
    assert links["real"] == "https://github.com/example/service/actions/runs/631/attempts/2"


def test_failed_case_links_to_the_source_attempt_step_and_falls_after_workflows():
    jobs = [{"jobs": [
        {
            "id": 88, "name": "Automation tests (non-blocking)", "run_id": 631, "run_attempt": 2,
            "steps": [{"name": "Run main-flow API tests", "number": 8}],
        },
        {
            "id": 99, "name": "Real backend smoke (non-blocking)", "run_id": 631, "run_attempt": 1,
            "steps": [{"name": "Run real backend smoke tests", "number": 12}],
        },
    ]}]
    links = api_log_links(IDENTITY, jobs, "example/service")
    assert links["quality-api"] == "https://github.com/example/service/actions/runs/631/job/88#step:8:1"
    assert links["real"] == "https://github.com/example/service/actions/runs/631/attempts/2"

    evidence = {
        **IDENTITY,
        "log_links": links,
        "suites": [{
            "key": "quality-api", "label": "主流程接口",
            "counts": {"passed": 2, "failed": 1, "skipped": 3, "unverified": 4},
            "incomplete": True,
            "cases": [{"name": "test_failure", "status": "failed", "reason": "断言未通过"}],
        }],
    }
    report = business_summary_page(
        "", deployment_run_id="631", deployment_run_attempt="2", commit=SHA, api_evidence=evidence,
    )
    assert report.index("测试流程</h2>") < report.index('id="api-acceptance"')
    assert "总体结论 <strong>有接口用例失败</strong>" in report
    assert "接口自动化 <strong>2/3 通过</strong>" in report
    assert "接口证据不完整" in report
    assert all(value in report for value in ("通过 2", "失败 1", "跳过 3", "未验证 4"))
    assert f'<a href="{links["quality-api"]}">查看日志</a>' in report
    assert "查看全部接口明细" in report and "test_failure" in report and "证据不完整" in report

    wrong_attempt = business_summary_page(
        "", deployment_run_id="631", deployment_run_attempt="3", commit=SHA, api_evidence=evidence,
    )
    assert 'id="api-acceptance"' not in wrong_attempt
    assert "接口自动化 <strong>未验证</strong>" in wrong_attempt
    assert "2/3 通过" not in wrong_attempt


def test_api_pass_count_keeps_a_blocked_business_flow_visible():
    card = (
        '<details class="business-scenario" id="scenario-service-ticket-lifecycle"><summary>'
        '<span class="module-name">我要摇人</span><strong>提单到关闭</strong>'
        '<span class="business-status failure">受阻</span>'
        '<span>卡点 · S13 日期控件未显示可选日期</span></summary></details>'
    )
    evidence = {
        **IDENTITY,
        "suites": [{
            "key": "quality-api", "label": "主流程接口",
            "counts": {"passed": 155, "failed": 0, "skipped": 0, "unverified": 0},
            "incomplete": False, "cases": [],
        }],
    }
    logs = browser_acceptance_log_links(
        [{"jobs": [{
            "name": "Test-site acceptance / UI chain and real environment smoke",
            "run_id": 42, "run_attempt": 1, "id": 73,
            "steps": [{"name": "Run UI regression", "number": 14},
                      {"name": "Run ticket transfer UI regression", "number": 15}],
        }]}],
        "example/service", "42", "1",
    )
    report = business_summary_page(
        card, deployment_run_id="631", deployment_run_attempt="2", commit=SHA,
        api_evidence=evidence, browser_logs=logs,
    )
    assert "总体结论 <strong>有流程受阻</strong> · 接口自动化 <strong>155/155 通过</strong>" in report
    assert 'href="#flow-service-ticket-lifecycle"' in report
    assert 'https://github.com/example/service/actions/runs/42/job/73#step:14:1">查看日志' in report
    assert logs["p0-ticket-transfer"].endswith("#step:15:1")
