"""Run the official Yaorenba ticket lifecycle against the deployed test site."""

from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEST_NODE = (
    "automation/tests/ui/test_service_account_ticket_lifecycle.py"
    "::test_service_account_ticket_lifecycle"
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="在摇人吧测试站运行正式的 17 步工单验收")
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--non-interactive", action="store_true", help="只从环境变量读取口令")
    args = parser.parse_args(argv)

    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.update(
        UI_REGRESSION_E2E="1",
        UI_REGRESSION_DEPLOYED="1",
        UI_REGRESSION_HEADLESS="0" if args.headed else "1",
        UI_REGRESSION_U1_USERNAME=env.get("UI_REGRESSION_U1_USERNAME", "").strip() or "u1_auto",
        UI_REGRESSION_U2_USERNAME=env.get("UI_REGRESSION_U2_USERNAME", "").strip() or "u2_auto",
        UI_REGRESSION_U2_DISPLAY_NAME=(
            env.get("UI_REGRESSION_U2_DISPLAY_NAME", "").strip() or "自动化处理人"
        ),
        ALLURE_AUTO_OPEN="0",
    )
    if env["UI_REGRESSION_U1_USERNAME"] == env["UI_REGRESSION_U2_USERNAME"]:
        print("提单人和处理人必须使用不同的测试账号。", file=sys.stderr)
        return 2

    for role, label in (("U1", "提单人"), ("U2", "处理人")):
        prefix = f"UI_REGRESSION_{role}"
        password_key = f"{prefix}_PASSWORD"
        if not env.get(password_key) and not args.non_interactive and sys.stdin.isatty():
            username = env[f"{prefix}_USERNAME"]
            try:
                env[password_key] = getpass.getpass(f"{label}（{username}）的测试站口令：")
            except (EOFError, KeyboardInterrupt):
                print("已取消输入。", file=sys.stderr)
                return 2
        if not env.get(password_key):
            print(f"缺少{label}的测试站口令，请设置 {password_key}。", file=sys.stderr)
            return 2

    output_root = PROJECT_ROOT / "automation" / "output" / "ticket-lifecycle"
    output_root.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix=f"{datetime.now():%Y%m%d-%H%M%S}-", dir=output_root))
    print(f"本次验收结果目录 {output}", flush=True)
    result = subprocess.run(
        [
            sys.executable,
            "-m", "pytest",
            TEST_NODE,
            "-q",
            "--tb=short",
            "--no-trace",
            "--allure-no-capture",
            f"--alluredir={output / 'allure-results'}",
            f"--junitxml={output / 'junit.xml'}",
        ],
        cwd=PROJECT_ROOT,
        env=env,
        check=False,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
