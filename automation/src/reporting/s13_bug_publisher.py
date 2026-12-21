"""File a confirmed S13 defect through the test site's application API."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path

import httpx

from automation.src.ui_regression.s13_defect import S13_ERROR_DETAIL, load_confirmed_s13


TEST_SITE = "https://usp.ep-zl.com/t"
TASKS = "/api/tasks/"
PROJECT = "Leo_test"
FINGERPRINT = "ci-defect-tasks-complete-step-assignee-id"
TITLE = "[自动化缺陷][测试] 普通报障工单推进到最终解决时返回 400"
ORIGIN_ENV = {
    "deployment_commit": "DEPLOYMENT_SHA",
    "deployment_id": "DEPLOYMENT_ID",
    "deployment_run_id": "DEPLOYMENT_RUN_ID",
    "deployment_run_attempt": "DEPLOYMENT_RUN_ATTEMPT",
    "gate_run_id": "GITHUB_RUN_ID",
    "gate_run_attempt": "GITHUB_RUN_ATTEMPT",
}
SCENARIO_LABELS = {"lifecycle": "我要摇人", "transfer": "工单转派", "rework": "打回重验"}
UNCERTAIN_CLIENT_STATUSES = {408, 409, 429}


def _response_object(response: httpx.Response) -> dict:
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    return payload


def _matching_bug_id(item: object, *, manual: bool = False) -> int | None:
    if not isinstance(item, dict):
        return None
    ticket_id = item.get("id")
    if (
        type(ticket_id) is not int or ticket_id <= 0
        or item.get("project_id") != PROJECT or item.get("ticket_type") != "bug"
    ):
        return None
    tags = item.get("tags")
    if isinstance(tags, list) and FINGERPRINT in tags:
        return ticket_id
    if manual:
        text = " ".join(
            value for key in ("title", "description") if isinstance(value := item.get(key), str)
        )
        if (
            S13_ERROR_DETAIL in text and "最终解决" in text
            and ("complete-step" in text or "next_assignee_id" in text)
        ):
            return ticket_id
    return None


def _lookup(client: httpx.Client, headers: dict, *, manual: bool = False) -> int | None:
    # The test API's ticket_type and JSON tag filters can hide matching Bug rows.
    # Search by text and validate the project, type and fingerprint on each result.
    criteria = {"keyword": S13_ERROR_DETAIL} if manual else {"title": TITLE, "title_op": "equals"}
    oldest_match = None
    for page in range(1, 11):
        response = client.get(TASKS, headers=headers, params={
            "project_id": PROJECT, **criteria, "page": page, "size": 100,
        })
        payload = _response_object(response)
        items = payload.get("items")
        pages = payload.get("pages")
        if not isinstance(items, list) or type(pages) is not int or pages < 0:
            raise ValueError("invalid ticket list")
        for item in items:
            ticket_id = _matching_bug_id(item, manual=manual)
            if ticket_id is not None and (oldest_match is None or ticket_id < oldest_match):
                oldest_match = ticket_id
        if page >= pages:
            return oldest_match
    raise ValueError("ticket lookup exceeded the pagination limit")


def _origin_is_valid(origin: dict) -> bool:
    for key in ORIGIN_ENV:
        value = origin.get(key)
        pattern = r"[a-f0-9]{40}" if key == "deployment_commit" else r"[1-9][0-9]*"
        if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
            return False
    return True


def _ticket_payload(origin: dict, initial: list[dict], recheck: dict) -> dict:
    run_id = origin["gate_run_id"]
    attempt = origin["gate_run_attempt"]
    workflow = f"https://github.com/dhualai/OpenRobotService/actions/runs/{run_id}/attempts/{attempt}"
    initial_cases = "、".join(
        f"{SCENARIO_LABELS[row['scenario']]} #{row['ticket_id']}" for row in initial
    )
    return {
        "title": TITLE,
        "description": "\n".join([
            f"测试站版本 {origin['deployment_commit']}",
            f"部署记录 {origin['deployment_id']}（运行 {origin['deployment_run_id']}，"
            f"第 {origin['deployment_run_attempt']} 次）",
            "复现步骤：提交并接单，同一张工单推进到「临时解决」。提单人确认后，"
            "处理人打开工单，选择「最终解决」和阶段结束时间并提交。",
            "预期：接口返回 HTTP 200，工单进入「最终解决」并等待确认。",
            f"实际：POST /api/tasks/{{id}}/complete-step 返回 HTTP 400「{S13_ERROR_DETAIL}」。",
            f"首次失败：{initial_cases}。",
            f"同版本复查：新建测试工单 #{recheck['ticket_id']}，同一步骤返回相同错误。",
            f"自动化证据：{workflow}",
        ]),
        "ticket_type": "bug",
        "project_id": PROJECT,
        "project_name": "摇人吧服务号-测试",
        "tags": ["automation-defect", FINGERPRINT],
        "metadata_info": {"automation_defect_fingerprint": FINGERPRINT},
    }


def publish(
    client: httpx.Client,
    evidence: dict | None,
    origin: dict,
    username: str,
    password: str,
    *,
    wait=time.sleep,
) -> dict:
    """Use an already serialized publisher slot. Never repeat an ambiguous POST."""

    affected = []

    def result(status: str, reason: str, ticket_id: int | None = None) -> dict:
        value = {**origin, "status": status, "reason": reason, "affected": affected}
        if ticket_id is not None:
            value["ticket_id"] = ticket_id
            value["ticket_url"] = f"{TEST_SITE}/app/call/ticket/db_{ticket_id}"
        return value

    if evidence is None:
        return result("not_confirmed", "no_evidence")
    if not isinstance(evidence, dict):
        return result("not_confirmed", "invalid_evidence")
    if not _origin_is_valid(origin) or any(evidence.get(key) != origin[key] for key in ORIGIN_ENV):
        return result("not_confirmed", "origin_mismatch")
    initial = load_confirmed_s13(evidence)
    if not initial:
        return result("not_confirmed", "no_matching_recheck")
    affected = sorted({row["scenario"] for row in initial})
    if client.base_url != httpx.URL(TEST_SITE + "/"):
        return result("failed", "wrong_test_target")
    if not username or not password:
        return result("failed", "missing_credentials")

    try:
        auth = _response_object(client.post(
            "/api/auth/login", json={"username": username, "password": password},
        ))
        token = auth.get("access_token")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("missing access token")
        headers = {"Authorization": f"Bearer {token}"}
    except (httpx.HTTPError, ValueError):
        return result("failed", "login_failed")
    try:
        existing = _lookup(client, headers)
        if existing is None:
            existing = _lookup(client, headers, manual=True)
    except (httpx.HTTPError, ValueError):
        return result("failed", "lookup_failed")
    if existing is not None:
        return result("linked", "existing", existing)

    try:
        response = client.post(
            TASKS, headers=headers, json=_ticket_payload(origin, initial, evidence["observations"][-1]),
        )
        if 400 <= response.status_code < 500 and response.status_code not in UNCERTAIN_CLIENT_STATUSES:
            return result("failed", "create_rejected")
        created = _matching_bug_id(_response_object(response))
        if created is not None:
            return result("created", "created", created)
    except (httpx.HTTPError, ValueError):
        pass

    for delay in (0, 2, 5):
        wait(delay)
        try:
            recovered = _lookup(client, headers)
        except (httpx.HTTPError, ValueError):
            continue
        if recovered is not None:
            return result("linked", "recovered", recovered)
    return result("unconfirmed", "create_uncertain")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    origin = {key: os.environ.get(env, "") for key, env in ORIGIN_ENV.items()}
    try:
        evidence = json.loads(args.input.read_text(encoding="utf-8"))
    except FileNotFoundError:
        evidence = None
    except (OSError, ValueError):
        evidence = {}
    with httpx.Client(base_url=TEST_SITE, timeout=10, follow_redirects=False) as client:
        result = publish(
            client, evidence, origin, os.environ.get("UI_REGRESSION_U1_USERNAME", ""),
            os.environ.get("UI_REGRESSION_U1_PASSWORD", ""),
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    pending_result = args.output.with_suffix(".tmp")
    pending_result.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    pending_result.replace(args.output)
    print(f"S13 defect result: {result['status']} ({result['reason']})")


if __name__ == "__main__":
    main()
