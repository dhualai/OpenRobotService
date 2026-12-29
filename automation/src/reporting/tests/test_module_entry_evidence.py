import json

from automation.src.reporting.business_report import business_summary_page
from automation.src.reporting.module_entry_evidence import load_module_entry_evidence


def test_failed_entry_appears_in_original_report_with_screenshot(tmp_path):
    commit = "a" * 40
    artifact = "https://github.com/org/repo/actions/runs/44/artifacts/77"
    payload = {
        "run": {
            "deployment_commit": commit,
            "run_id": "44",
            "attempt": "1",
            "environment": "service-account-test",
            "application_trees_match": True,
            "deployment_drift": False,
        },
        "roles": {"reporter": {"steps": {"call": {
            "outcome": "failed", "action": "我要摇人", "expected": "显示对话输入框",
            "actual": "菜单入口「我要摇人」不可见", "screenshots": [{"path": "screenshots/call.png"}],
        }}}},
        "screenshot_artifact_url": artifact,
    }
    path = tmp_path / "module-entry-evidence.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    evidence = load_module_entry_evidence(path, commit=commit, run_id="44", attempt="1")
    assert load_module_entry_evidence(path, commit=commit, run_id="44", attempt="2") is None
    report = business_summary_page(
        "", deployment_run_id="42", deployment_run_attempt="1", module_entry_evidence=evidence,
    )
    assert "<h1>自动化验收报告</h1>" in report
    assert "核心模块入口检查" in report and "提单人 · 我要摇人" in report
    assert "菜单入口「我要摇人」不可见" in report
    assert "有流程受阻" in report and "本次无结果角色 · 处理人、测试管理员" in report
    assert f'href="{artifact}">下载失败截图</a>' in report and "call.png" in report
