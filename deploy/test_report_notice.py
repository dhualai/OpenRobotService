"""Defer a successful test deployment's notification until its report exists."""

from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.request import Request, urlopen


REPORT_WORKFLOW = "actions/workflows/test-gate.yml/runs"
BACKFILL_TITLE = "Test Gate for deployment "
BACKFILL_RUN = re.compile(r"Test Gate for deployment ([0-9a-f]{40}) \(([1-9][0-9]*)/([1-9][0-9]*)\)")
SHA = re.compile(r"[0-9a-f]{40}")
ID = re.compile(r"[1-9][0-9]*")


def github_api(path):
    request = Request(
        f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
        },
    )
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def deployment_request(path, run_id, attempt, sha):
    if not ID.fullmatch(run_id) or not ID.fullmatch(attempt) or not SHA.fullmatch(sha):
        raise ValueError("需要原部署运行号、尝试次数和完整部署提交")

    request = json.loads(Path(path).read_text(encoding="utf-8"))
    context = request["context"]
    if (
        request["run_id"] != run_id
        or request["run_attempt"] != attempt
        or request["sha"] != sha
        or context["env_name"] != "test"
        or context["ok"] is not True
        or context["sha"] != sha[:8]
    ):
        raise ValueError("报告请求与成功的测试部署不匹配")
    return context


def verify_source(api, run_id, attempt, repository):
    source = api(f"actions/runs/{run_id}")
    if (
        source["path"].split("@", 1)[0] != ".github/workflows/deploy-split.yml"
        or (source.get("head_repository") or {}).get("full_name", "").casefold() != repository.casefold()
        or source["event"] not in {"workflow_dispatch", "push"}
    ):
        raise ValueError("通知来源不是部署工作流")
    jobs = api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")["jobs"]
    if not any(
        job["name"] == "Deploy (self-hosted)" and job["conclusion"] == "success"
        for job in jobs
    ):
        raise ValueError("原部署任务没有成功")


def dispatched_runs(api):
    return api(f"{REPORT_WORKFLOW}?event=workflow_dispatch&per_page=100")["workflow_runs"]


def notification_already_sent(api, sha, source_run_id, attempt, current_run_id):
    title = f"{BACKFILL_TITLE}{sha} ({source_run_id}/{attempt})"
    for run in dispatched_runs(api):
        if run["id"] > current_run_id or run["display_title"] != title:
            continue
        jobs = api(f"actions/runs/{run['id']}/jobs?filter=all&per_page=100")["jobs"]
        if any(
            step["name"] == "Send test deployment notification" and step["conclusion"] == "success"
            for job in jobs
            if job["name"] == "Notify test deployment with its report"
            for step in job.get("steps", [])
        ):
            return True
    return False


def find_report_run(api, sha, current_run_id, *, allow_own_report=False, timeout=540, poll=15):
    """Return an exact-commit report, waiting for an older run if it is active."""
    deadline = time.monotonic() + timeout
    while True:
        exact = api(f"{REPORT_WORKFLOW}?head_sha={sha}&per_page=50")["workflow_runs"]
        # A dispatch can be queued against a newer test ref. Its run name
        # records the explicit checkout SHA used by every suite and the report.
        pinned = [
            run for run in dispatched_runs(api)
            if (match := BACKFILL_RUN.fullmatch(run["display_title"])) and match[1] == sha
        ]
        candidates = {run["id"]: run for run in exact + pinned}
        active = False
        for run_id, run in sorted(candidates.items(), reverse=True):
            pinned_run = BACKFILL_RUN.fullmatch(run["display_title"])
            intended_sha = pinned_run[1] if pinned_run else run["head_sha"]
            if run_id > current_run_id or intended_sha != sha:
                continue
            if run_id == current_run_id and not allow_own_report:
                continue
            artifacts = api(f"actions/runs/{run_id}/artifacts?per_page=100")["artifacts"]
            available = {
                item["name"]
                for item in artifacts
                if not item["expired"] and item["size_in_bytes"] > 0
            }
            # A custom run name alone cannot prove which commit was tested.
            if "test-report-business" in available and (
                not pinned_run or f"test-report-commit-{sha}" in available
            ):
                return str(run_id), str(run['run_attempt'])
            active = active or (run_id != current_run_id and run["status"] != "completed")
        if not active or time.monotonic() >= deadline:
            return "", ""
        time.sleep(min(poll, max(0, deadline - time.monotonic())))


def leadership_report_url(repository, sha, report_id, attempt, *, wait=120, poll=6):
    if not ID.fullmatch(attempt):
        return ""
    owner, repo = repository.split("/", 1)
    url = f"https://{owner.lower()}.github.io/{repo}/test-gate/reports/{report_id}/{attempt}/summary.html"
    markers = [
        f'<meta name="{key}" content="{value}">'.encode()
        for key, value in (
            ("report-commit", sha), ("report-run-id", report_id), ("report-run-attempt", attempt)
        )
    ]
    deadline = time.monotonic() + wait
    while True:
        try:
            remaining = deadline - time.monotonic()
            with urlopen(url, timeout=min(8, max(1, remaining))) as response:
                if response.status == 200 and response.geturl() == url:
                    page = response.read(128 * 1024)
                    if b"</html>" in page and all(marker in page for marker in markers):
                        return url
        except (OSError, HTTPException):
            pass
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        time.sleep(min(poll, remaining))


def output(name, value):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
        stream.write(f"{name}={value}\n")


def process(command, path):
    run_id = os.environ["DEPLOYMENT_RUN_ID"]
    attempt = os.environ["DEPLOYMENT_RUN_ATTEMPT"]
    sha = os.environ["DEPLOYMENT_SHA"]
    context = deployment_request(path, run_id, attempt, sha)
    current_run = int(os.environ["GITHUB_RUN_ID"])
    current_attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    if command == "prepare":
        verify_source(github_api, run_id, attempt, os.environ["GITHUB_REPOSITORY"])
        if notification_already_sent(github_api, sha, run_id, attempt, current_run):
            output("already_notified", "true")
            print(f"测试部署 {run_id}/{attempt} 已发送通知，跳过重复通知")
            return 0
        report_id, report_attempt = find_report_run(
            github_api, sha, current_run, allow_own_report=current_attempt > 1,
        )
        output("run_id", report_id)
        output("run_attempt", report_attempt)
        print(f"已找到提交 {sha} 的业务报告运行 {report_id}" if report_id else f"为提交 {sha} 补跑 Test Gate")
        return 0

    from notify import main

    report_id = os.environ.get("REPORT_RUN_ID", "")
    if not ID.fullmatch(report_id):
        raise ValueError("同提交的业务报告未生成，部署通知未发送")
    if current_attempt > 1 and notification_already_sent(github_api, sha, run_id, attempt, current_run):
        print(f"测试部署 {run_id}/{attempt} 已发送通知，跳过重复通知")
        return 0
    repository = os.environ["GITHUB_REPOSITORY"]
    summary = leadership_report_url(
        repository, sha, report_id, os.environ.get("REPORT_RUN_ATTEMPT", ""),
    )
    if not summary:
        print("同版本领导版摘要暂不可用，使用本次运行的 Actions 报告")
    context["test_report_url"] = summary or (
        f"{os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{report_id}"
    )
    print(f"测试报告链接: {context['test_report_url']}")
    return main(context)


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    if command not in {"prepare", "send"} or len(arguments) != 1:
        sys.exit("usage: test_report_notice.py (prepare|send) REQUEST.json")
    sys.exit(process(command, arguments[0]))
