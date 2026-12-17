"""Verify the local launcher without connecting to the test site."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "run-ticket-lifecycle.py"
SPEC = importlib.util.spec_from_file_location("run_ticket_lifecycle", MODULE_PATH)
assert SPEC and SPEC.loader
launcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(launcher)


def test_launcher_selects_official_case_and_propagates_exit_code(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("UI_REGRESSION_U1_USERNAME", "reporter")
    monkeypatch.setenv("UI_REGRESSION_U2_USERNAME", "handler")
    monkeypatch.setenv("UI_REGRESSION_U1_PASSWORD", "demo-reporter")
    monkeypatch.setenv("UI_REGRESSION_U2_PASSWORD", "demo-handler")
    monkeypatch.delenv("UI_REGRESSION_U2_DISPLAY_NAME", raising=False)
    monkeypatch.setenv("UI_REGRESSION_DEPLOYED", "0")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--collect-only")

    def run(argv, *, cwd, env, check):
        assert argv[1:4] == [
            "-m", "pytest",
            "automation/tests/ui/test_service_account_ticket_lifecycle.py"
            "::test_service_account_ticket_lifecycle",
        ]
        assert cwd == tmp_path
        assert not check
        assert env["UI_REGRESSION_E2E"] == env["UI_REGRESSION_DEPLOYED"] == "1"
        assert env["UI_REGRESSION_HEADLESS"] == "0"
        assert env["UI_REGRESSION_U2_DISPLAY_NAME"] == "自动化处理人"
        assert env["UI_REGRESSION_U1_PASSWORD"] == "demo-reporter"
        assert env["UI_REGRESSION_U2_PASSWORD"] == "demo-handler"
        assert "demo-reporter" not in " ".join(argv)
        assert "demo-handler" not in " ".join(argv)
        assert "PYTEST_ADDOPTS" not in env
        assert "--allure-no-capture" in argv
        return subprocess.CompletedProcess(argv, 1)

    monkeypatch.setattr(launcher.subprocess, "run", run)

    assert launcher.main(["--non-interactive", "--headed"]) == 1


def test_launcher_stops_before_running_pytest_without_password(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(launcher, "PROJECT_ROOT", tmp_path)
    monkeypatch.setenv("UI_REGRESSION_U1_USERNAME", "reporter")
    monkeypatch.setenv("UI_REGRESSION_U2_USERNAME", "handler")
    monkeypatch.delenv("UI_REGRESSION_U1_PASSWORD", raising=False)

    def unexpected_run(*args, **kwargs):
        raise AssertionError("Missing credentials must stop before calling pytest")

    monkeypatch.setattr(launcher.subprocess, "run", unexpected_run)

    assert launcher.main(["--non-interactive"]) == 2
    assert "UI_REGRESSION_U1_PASSWORD" in capsys.readouterr().err
    assert not (tmp_path / "automation").exists()
