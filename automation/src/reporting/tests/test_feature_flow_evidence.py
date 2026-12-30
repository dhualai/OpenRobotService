"""Regression checks for business-step evidence and redacted screenshots."""

import json
from pathlib import Path

import pytest

from automation.src.reporting.feature_flow_evidence import FeatureFlowEvidence, write_summary


class ScreenshotPage:
    def locator(self, selector):
        return selector

    def screenshot(self, *, path, full_page, mask, timeout):
        assert not full_page
        assert mask == ['input[type="password"]']
        assert timeout > 0
        Path(path).write_bytes(b"\x89PNG\r\n\x1a\n")


def test_failed_step_has_screenshot_and_downstream_is_unverified(tmp_path, monkeypatch):
    monkeypatch.setenv("UI_REGRESSION_U1_PASSWORD", "fixture-password")
    evidence = FeatureFlowEvidence("CASE-001", "功能工单", (
        ("F04A", "处理人", "推进排期", "进入排期"),
        ("F04B", "提单人", "确认排期", "已达成一致"),
    ), output_dir=tmp_path)
    evidence.data["ticket_id"] = 1248

    with pytest.raises(AssertionError):
        with evidence.step("F04A", ScreenshotPage()) as step:
            step["actual"] = "仍为评审"
            step["http_status"] = 400
            step["defect"] = "https://usp.ep-zl.com/p/app/tasks/1621"
            raise AssertionError("所选下一阶段处理人不存在 fixture-password")

    saved = json.loads(evidence.write().read_text(encoding="utf-8"))
    assert saved["steps"]["F04A"]["outcome"] == "failed"
    assert saved["steps"]["F04B"]["outcome"] == "unverified"
    shot = saved["steps"]["F04A"]["screenshots"][0]
    assert (tmp_path / shot["path"]).is_file()

    report = write_summary(tmp_path).read_text(encoding="utf-8")
    assert all(text in report for text in ("处理人", "进入排期", "仍为评审", "本次未验证", "HTTP 400", "/p/app/tasks/1621"))
    assert "fixture-password" not in report
    assert "失败现场" in report
