"""离线回归用例：门禁阈值要稳定，用例本身要能跑通。"""
from __future__ import annotations

from ai.agents.AiTaskPlatform.troubleshoot import eval as E


def test_golden_cases_pass_thresholds():
    result = E.evaluate(E.load_cases())
    assert result["total"] >= 25
    assert result["failures"] == [], result["failures"]
    assert result["kind_accuracy"] >= 0.9
    assert result["domain_accuracy"] >= 0.85


def test_eval_cli_returns_zero_when_thresholds_met():
    assert E.main(["--min-kind", "0.9", "--min-domain", "0.85"]) == 0
