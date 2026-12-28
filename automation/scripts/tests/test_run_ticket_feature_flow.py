"""CI credentials and result propagation for the feature ticket runner."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def launcher(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "run-ticket-feature-flow.py"
    spec = importlib.util.spec_from_file_location("run_ticket_feature_flow", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    for key in (
        "UI_REGRESSION_U1_USERNAME",
        "UI_REGRESSION_U2_USERNAME",
        "UI_REGRESSION_U1_PASSWORD",
        "UI_REGRESSION_U2_PASSWORD",
        "UI_REGRESSION_PAUSE_USERNAME",
        "UI_REGRESSION_PAUSE_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("UI_REGRESSION_U1_PASSWORD", "fixture-u1")
    monkeypatch.setenv("UI_REGRESSION_U2_PASSWORD", "fixture-u2")
    return module


def test_ci_runs_remaining_cases_and_reports_missing_pause_account(launcher, monkeypatch):
    calls = []

    def run(command, *, env, **kwargs):
        calls.append(command)
        assert env["UI_REGRESSION_DEPLOYED"] == "1"
        assert env["UI_REGRESSION_PAUSE_USERNAME"] == ""
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(launcher.subprocess, "run", run)

    assert launcher.main(["--non-interactive", "--require-pause-account"]) == 2
    assert set(launcher.TEST_NODES.values()).issubset(calls[0])
    assert list(launcher.PROJECT_ROOT.rglob("summary.html"))


def test_ci_preserves_pytest_exit_with_all_accounts_configured(launcher, monkeypatch):
    monkeypatch.setenv("UI_REGRESSION_PAUSE_USERNAME", "fixture-operator")
    monkeypatch.setenv("UI_REGRESSION_PAUSE_PASSWORD", "fixture-pause")
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1))

    assert launcher.main(["--non-interactive", "--require-pause-account"]) == 1


def test_ci_missing_base_credential_writes_a_preflight_report(launcher, monkeypatch):
    monkeypatch.delenv("UI_REGRESSION_U2_PASSWORD")
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: pytest.fail("pytest must not start"))

    assert launcher.main(["--non-interactive", "--require-pause-account"]) == 2
    report, = launcher.PROJECT_ROOT.rglob("summary.html")
    assert "缺少处理人的测试站口令" in report.read_text(encoding="utf-8")
