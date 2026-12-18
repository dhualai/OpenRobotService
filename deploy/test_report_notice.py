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
# Pages can take up to 10 minutes to publish after the report push.
PAGES_WAIT_SECONDS = 600
PAGES_POLL_SECONDS = 10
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
    deployment_id = request.get("deployment_id", "")
    if (
        request["run_id"] != run_id
        or request["run_attempt"] != attempt
        or request["sha"] != sha
        or context["env_name"] != "test"
        or context["ok"] is not True
        or context["sha"] != sha[:8]
    ):
        raise ValueError("报告请求与成功的测试部署不匹配")
    if not isinstance(deployment_id, str) or (deployment_id and not ID.fullmatch(deployment_id)):
        raise ValueError("报告请求中的测试部署记录编号无效")
    return context, deployment_id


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


def leadership_report_url(
    repository, sha, report_id, attempt, *, deployment_run_id, deployment_run_attempt,
    wait=PAGES_WAIT_SECONDS, poll=PAGES_POLL_SECONDS,
):
    if not SHA.fullmatch(sha) or not all(
        ID.fullmatch(value) for value in (report_id, attempt, deployment_run_id, deployment_run_attempt)
    ):
        return ""
    owner, repo = repository.split("/", 1)
    url = f"https://{owner.lower()}.github.io/{repo}/test-gate/reports/{report_id}/{attempt}/summary.html"
    markers = [
        f'<meta name="{key}" content="{value}">'.encode()
        for key, value in (
            ("report-commit", sha),
            ("report-run-id", report_id),
            ("report-run-attempt", attempt),
            ("report-deployment-run-id", deployment_run_id),
            ("report-deployment-run-attempt", deployment_run_attempt),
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
    context, deployment_id = deployment_request(path, run_id, attempt, sha)
    current_run = int(os.environ["GITHUB_RUN_ID"])
    current_attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
    if command == "prepare":
        verify_source(github_api, run_id, attempt, os.environ["GITHUB_REPOSITORY"])
        if notification_already_sent(github_api, sha, run_id, attempt, current_run):
            output("already_notified", "true")
            print(f"测试部署 {run_id}/{attempt} 已发送通知，跳过重复通知")
            return 0

        if deployment_id:
            output("deployment_id", deployment_id)
        print(f"为测试部署 {run_id}/{attempt}（{sha}）运行本次自动化验收")
        return 0

    from notify import main

    report_id = os.environ.get("REPORT_RUN_ID", "")
    report_attempt = os.environ.get("REPORT_RUN_ATTEMPT", "")
    if not ID.fullmatch(report_id) or not ID.fullmatch(report_attempt):
        raise ValueError("本次部署的业务报告未生成，部署通知未发送")
    if int(report_id) != current_run or int(report_attempt) != current_attempt:
        raise ValueError("业务报告不属于本次验收运行，部署通知未发送")
    if current_attempt > 1 and notification_already_sent(github_api, sha, run_id, attempt, current_run):
        print(f"测试部署 {run_id}/{attempt} 已发送通知，跳过重复通知")
        return 0
    repository = os.environ["GITHUB_REPOSITORY"]
    print(f"等待本次部署的 Pages 验收报告，最长 {PAGES_WAIT_SECONDS} 秒", flush=True)
    summary = leadership_report_url(
        repository, sha, report_id, report_attempt,
        deployment_run_id=run_id, deployment_run_attempt=attempt,
    )
    if not summary:
        print("等待 Pages 验收报告超时，使用本次运行的 Actions 报告")
    context["test_report_url"] = summary or (
        f"{os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{report_id}"
        f"/attempts/{report_attempt}#artifacts"
    )
    print(f"测试报告链接: {context['test_report_url']}")
    return main(context)


if __name__ == "__main__":
    command, *arguments = sys.argv[1:]
    if command not in {"prepare", "send"} or len(arguments) != 1:
        sys.exit("usage: test_report_notice.py (prepare|send) REQUEST.json")
    sys.exit(process(command, arguments[0]))
