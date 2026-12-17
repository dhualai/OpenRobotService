"""Run a direct test-site transfer case with an ordinary, temporary third actor."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import httpx


TEST_BACKEND = "https://usp.ep-zl.com/t"
USERS = "/api/admin/users"


def _expect_response(response: httpx.Response, operation: str) -> dict:
    if not response.is_success:
        raise RuntimeError(f"{operation}失败: HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{operation}响应格式异常") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"{operation}响应格式异常")
    return payload


def run_with_temporary_actor(client, admin_username, admin_password, run_case, record_status):
    """Run the case with an ordinary account and verify deactivation on exit."""
    auth = _expect_response(
        client.post("/api/auth/login", json={"username": admin_username, "password": admin_password}),
        "测试站管理账号登录",
    )
    token = auth.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("测试站管理账号未取得有效会话")
    headers = {"Authorization": f"Bearer {token}"}

    suffix = secrets.token_hex(5)
    username, name = f"ui_transfer_{suffix}", f"自动化临时转派-{suffix}"
    password = secrets.token_urlsafe(15) + "-Aa7!"
    detail_path = f"{USERS}/{username}/detail"
    update_path = f"{USERS}/{username}"
    actor_id = None
    create_may_have_succeeded = True
    try:
        response = client.post(
            f"{USERS}/",
            json={"username": username, "name": name, "password": password, "status": "active"},
            headers=headers,
        )
        create_may_have_succeeded = response.status_code >= 500 or response.is_success
        actor = _expect_response(response, "创建临时普通账号")
        actor_id = actor.get("id")
        if not actor_id or actor.get("username") != username or actor.get("name") != name:
            raise RuntimeError("临时账号身份回查不一致")
        permissions = actor.get("permissions")
        elevated = {"admin", "*", "backend:*", "backend:tasks:*", "backend:tasks:operate"}
        if actor.get("status") != "active" or not isinstance(permissions, list) or elevated.intersection(permissions):
            raise RuntimeError("临时账号状态或直接权限不符合普通账号要求")
        return run_case(username, password)
    finally:
        if create_may_have_succeeded:
            record_status("unconfirmed")
            current = client.get(detail_path, headers=headers)
            if current.status_code == 404 and actor_id is None:
                record_status("not_created")
            else:
                actor = _expect_response(current, "清理前回查临时账号")
                valid = actor.get("username") == username and actor.get("name") == name
                if not valid or (actor_id is not None and actor.get("id") != actor_id):
                    raise RuntimeError("临时账号身份不一致，无法确认停用")
                _expect_response(
                    client.put(update_path, json={"status": "inactive"}, headers=headers),
                    "停用临时普通账号",
                )
                verified = _expect_response(client.get(detail_path, headers=headers), "回查临时账号停用")
                if verified.get("id") != actor.get("id") or verified.get("status") != "inactive":
                    raise RuntimeError("临时账号停用未确认")
                record_status("disabled")


def main(command: list[str]) -> int:
    result = os.getenv("UI_TICKET_TRANSFER_RESULT", "")
    if os.getenv("UI_REGRESSION_DEPLOYED") != "1" or not result or not command:
        raise RuntimeError("临时转派账号只用于已部署测试站的转派专项")
    status_path = Path(result).with_name("p0-ticket-transfer-actor-status.json")

    def record(outcome: str) -> None:
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps({"temporary_actor": outcome}), encoding="utf-8")

    def run_case(actor_username: str, actor_password: str) -> int:
        if os.getenv("GITHUB_ACTIONS") == "true":
            print(f"::add-mask::{actor_password}", flush=True)
        env = dict(os.environ, UI_REGRESSION_U3_USERNAME=actor_username, UI_REGRESSION_U3_PASSWORD=actor_password)
        env.pop("UI_REGRESSION_CLEANUP_PASSWORD", None)
        return subprocess.run(command, env=env, check=False).returncode

    record("not_created")
    username = os.getenv("UI_REGRESSION_CLEANUP_USERNAME", "")
    password = os.getenv("UI_REGRESSION_CLEANUP_PASSWORD", "")
    if not username or not password:
        raise RuntimeError("未配置用于发放临时账号的测试站管理凭据")
    with httpx.Client(base_url=TEST_BACKEND, timeout=20, follow_redirects=False) as client:
        return run_with_temporary_actor(client, username, password, run_case, record)


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ValueError, RuntimeError, httpx.HTTPError) as exc:
        message = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print(message, file=sys.stderr)
        raise SystemExit(1) from None
