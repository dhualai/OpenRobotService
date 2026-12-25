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


def test_transfer_summary_highlights_the_interrupted_step_and_preserves_screenshot(tmp_path):
    evidence = FeatureFlowEvidence("UI-TICKET-TRANSFER-001", "改派", (
        ("permissions_after", "原处理人与新处理人", "回查处理入口", "新处理人可以操作"),
        ("resolve", "新处理人", "解决工单", "工单已解决"),
        ("close", "提单人", "关闭工单", "工单已关闭"),
    ), output_dir=tmp_path)
    evidence.data["ticket_id"] = 1317
    with pytest.raises(AssertionError):
        with evidence.step("permissions_after", ScreenshotPage()):
            raise AssertionError("新处理人没有处理入口")
    evidence.write()

    report = write_summary(tmp_path, title="摇人吧工单改派回归").read_text(encoding="utf-8")
    assert "已通过 0 / 3 步" in report
    assert "尚未验证 2 步" in report
    assert '<a href="#permissions_after">回查处理入口</a>' in report
    assert '<img src="screenshots/' in report
    assert "新处理人没有处理入口" in report
    assert "新处理人提交解决说明" not in report
