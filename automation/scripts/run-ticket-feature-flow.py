"""Run the approved feature ticket cases against the deployed test site."""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import tempfile
import warnings
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEST_NODES = {
    "lifecycle": (
        "automation/tests/ui/test_service_account_feature_ticket_lifecycle.py"
        "::test_feature_ticket_lifecycle"
    ),
    "suspend-resume": (
        "automation/tests/ui/test_service_account_ticket_suspend_resume.py"
        "::test_ticket_suspend_resume"
    ),
    "stage-number": (
        "automation/tests/ui/test_service_account_feature_ticket_lifecycle.py"
        "::test_feature_ticket_stage_number"
    ),
}


def _prompt_password(label: str, username: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(f"{label}（{username}）的测试站口令：")


def _write_summary(output: Path, *, preflight_error: str = "") -> Path:
    # Direct invocation starts with automation/scripts on sys.path.
    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    from automation.src.reporting.feature_flow_evidence import write_summary

    return write_summary(output, preflight_error=preflight_error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在摇人吧测试站运行功能工单验收并生成中文分步报告")
    parser.add_argument(
        "--case",
        action="append",
        choices=tuple(TEST_NODES),
        help="只执行指定用例，可传多次。默认运行全部三个用例。",
    )
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--non-interactive", action="store_true", help="只从环境变量读取口令")
    parser.add_argument("--pause-username", help="测试站有暂停权限的独立登录账号")
    parser.add_argument("--require-pause-account", action="store_true", help="暂停账号缺失时，保留其他结果并返回失败")
    args = parser.parse_args(argv)

    selected = tuple(dict.fromkeys(args.case)) if args.case else tuple(TEST_NODES)
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.update(
        UI_REGRESSION_E2E="1",
        UI_REGRESSION_DEPLOYED="1",
        UI_DEPLOYMENT_REPORT_SUITE="1",
        UI_REGRESSION_HEADLESS="0" if args.headed else "1",
        UI_REGRESSION_U1_USERNAME=env.get("UI_REGRESSION_U1_USERNAME", "").strip() or "u1_auto",
        UI_REGRESSION_U2_USERNAME=env.get("UI_REGRESSION_U2_USERNAME", "").strip() or "u2_auto",
        UI_REGRESSION_U2_DISPLAY_NAME=(
            env.get("UI_REGRESSION_U2_DISPLAY_NAME", "").strip() or "自动化处理人"
        ),
        UI_REGRESSION_PAUSE_USERNAME=(
            args.pause_username if args.pause_username is not None else env.get("UI_REGRESSION_PAUSE_USERNAME", "")
        ).strip(),
        ALLURE_AUTO_OPEN="0",
    )
    output_root = PROJECT_ROOT / "automation" / "output" / "ticket-feature-flow"
    output_root.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix=f"{datetime.now():%Y%m%d-%H%M%S}-", dir=output_root))
    env["UI_REGRESSION_FEATURE_FLOW_OUTPUT_DIR"] = str(output)
    print(f"本次验收结果目录 {output}", flush=True)

    def blocked(reason: str) -> int:
        print(reason, file=sys.stderr)
        try:
            print(f"中文分步报告 {_write_summary(output, preflight_error=reason)}", flush=True)
        except (ImportError, OSError, ValueError):
            print("未能生成启动报告。", file=sys.stderr)
        return 2

    if env["UI_REGRESSION_U1_USERNAME"] == env["UI_REGRESSION_U2_USERNAME"]:
        return blocked("提单人和处理人必须使用不同的测试账号。")

    can_prompt = not args.non_interactive and sys.stdin.isatty()
    missing_pause_account = False
    try:
        for role, label in (("U1", "提单人"), ("U2", "处理人")):
            username = env[f"UI_REGRESSION_{role}_USERNAME"]
            password_key = f"UI_REGRESSION_{role}_PASSWORD"
            if not env.get(password_key) and can_prompt:
                env[password_key] = _prompt_password(label, username)
            if not env.get(password_key):
                return blocked(f"缺少{label}的测试站口令，请设置 {password_key}。")

        if "suspend-resume" in selected:
            pause_username = env["UI_REGRESSION_PAUSE_USERNAME"]
            if pause_username and not env.get("UI_REGRESSION_PAUSE_PASSWORD") and can_prompt:
                env["UI_REGRESSION_PAUSE_PASSWORD"] = _prompt_password("暂停操作人", pause_username)
            missing_pause_account = not (pause_username and env.get("UI_REGRESSION_PAUSE_PASSWORD"))
            if missing_pause_account:
                print("暂停操作账号配置不完整，暂停恢复用例将在报告中注明未执行原因。", flush=True)
    except (EOFError, KeyboardInterrupt):
        return blocked("已取消口令输入。")
    except getpass.GetPassWarning:
        return blocked("终端无法安全隐藏口令输入，请通过环境变量提供测试凭据。")

    result = subprocess.run(
        [
            sys.executable, "-m", "pytest",
            *(TEST_NODES[case] for case in selected),
            "-q", "--tb=short", "--no-trace", "--allure-no-capture",
            f"--alluredir={output / 'allure-results'}",
            f"--junitxml={output / 'junit.xml'}",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        check=False,
    )
    try:
        summary = _write_summary(output)
    except (ImportError, OSError, ValueError) as error:
        print(f"生成中文报告失败，请查看运行目录。{type(error).__name__}", file=sys.stderr)
        return result.returncode or 2
    print(f"中文分步报告 {summary}", flush=True)
    if args.require_pause_account and missing_pause_account:
        print("暂停恢复用例未验证。请在 CI 配置暂停账号变量和口令 Secret。", file=sys.stderr)
        return result.returncode or 2
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
