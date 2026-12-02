import json
from urllib.error import HTTPError

import notify
import pytest
import test_report_notice as notice


SHA = "a" * 40
OTHER_SHA = "b" * 40


def run(run_id, head=SHA, title="Test Gate", status="completed", attempt=1):
    return {
        "id": run_id, "head_sha": head, "display_title": title, "status": status,
        "run_attempt": attempt,
    }


def artifact(name="test-report-business", expired=False):
    return {"name": name, "expired": expired, "size_in_bytes": 100}


def api_for(runs, artifacts):
    def api(path):
        if "/artifacts?" in path:
            return {"artifacts": artifacts.get(int(path.split("/")[2]), [])}
        if "event=workflow_dispatch" in path:
            return {"workflow_runs": runs}
        assert f"head_sha={SHA}" in path
        return {"workflow_runs": [item for item in runs if item["head_sha"] == SHA]}

    return api


def test_reuses_ready_exact_commit_and_ignores_expired_wrong_and_self():
    api = api_for(
        [run(5), run(4, head=OTHER_SHA), run(3), run(2, attempt=2)],
        {5: [artifact()], 4: [artifact()], 3: [artifact(expired=True)], 2: [artifact()]},
    )
    assert notice.find_report_run(api, SHA, 5) == ("2", "2")


def test_pinned_report_requires_artifact_commit_marker():
    title = f"{notice.BACKFILL_TITLE}{SHA} (12/1)"
    api = api_for(
        [run(4, head=OTHER_SHA, title=title), run(3, head=OTHER_SHA, title=title)],
        {
            4: [artifact(), artifact(f"test-report-commit-{OTHER_SHA}")],
            3: [artifact(), artifact(f"test-report-commit-{SHA}")],
        },
    )
    assert notice.find_report_run(api, SHA, 5) == ("3", "1")


def test_pinned_report_for_different_commit_cannot_be_reused_even_if_head_matches():
    api = api_for(
        [run(3, head=SHA, title=f"{notice.BACKFILL_TITLE}{OTHER_SHA} (12/1)")],
        {3: [artifact(), artifact(f"test-report-commit-{OTHER_SHA}")]},
    )
    assert notice.find_report_run(api, SHA, 5) == ("", "")


def test_waits_for_in_progress_report_then_reuses_it(monkeypatch):
    reports = {}
    api = api_for([run(3, status="in_progress")], reports)
    monkeypatch.setattr(notice.time, "sleep", lambda _delay: reports.update({3: [artifact()]}))
    assert notice.find_report_run(api, SHA, 5) == ("3", "1")


def test_missing_report_or_wait_expiry_requests_backfill():
    assert notice.find_report_run(api_for([run(3)], {}), SHA, 5) == ("", "")
    assert notice.find_report_run(api_for([run(3, status="queued")], {}), SHA, 5, timeout=0) == ("", "")


def test_retry_does_not_resend_the_same_deployment_attempt():
    def api(path):
        if "event=workflow_dispatch" in path:
            return {"workflow_runs": [
                run(8, title=f"{notice.BACKFILL_TITLE}{SHA} (12/1)"),
                run(7, title=f"{notice.BACKFILL_TITLE}{SHA} (12/2)"),
            ]}
        assert path == "actions/runs/8/jobs?filter=all&per_page=100"
        return {"jobs": [{
            "name": "Notify test deployment with its report",
            "steps": [{"name": "Send test deployment notification", "conclusion": "success"}],
        }]}

    assert notice.notification_already_sent(api, SHA, "12", "1", 8)
    assert not notice.notification_already_sent(api, SHA, "12", "1", 7)


def test_retry_can_reuse_its_own_existing_pinned_artifact_without_waiting_for_itself():
    runs = [run(5, head=OTHER_SHA, title=f"{notice.BACKFILL_TITLE}{SHA} (12/1)", status="in_progress")]
    assert notice.find_report_run(
        api_for(runs, {5: [artifact(), artifact(f"test-report-commit-{SHA}")]}),
        SHA, 5, allow_own_report=True,
    ) == ("5", "1")
    assert notice.find_report_run(api_for(runs, {}), SHA, 5, allow_own_report=True) == ("", "")


def test_verifies_source_workflow_and_its_original_successful_deploy_attempt():
    source = {
        "path": ".github/workflows/deploy-split.yml@refs/heads/test",
        "event": "workflow_dispatch", "head_repository": {"full_name": "example/repo"},
    }

    def api(path):
        if path == "actions/runs/12":
            return source
        assert path == "actions/runs/12/attempts/2/jobs?per_page=100"
        return {"jobs": [{"name": "Deploy (self-hosted)", "conclusion": "success"}]}

    notice.verify_source(api, "12", "2", "example/repo")
    with pytest.raises(ValueError, match="来源"):
        notice.verify_source(api, "12", "2", "example/fork")


def test_request_must_match_its_successful_test_deployment(tmp_path):
    request = tmp_path / "request.json"
    payload = {
        "run_id": "12", "run_attempt": "2", "sha": SHA,
        "context": {"env_name": "test", "ok": True, "sha": SHA[:8]},
    }
    request.write_text(json.dumps(payload), encoding="utf-8")
    assert notice.deployment_request(request, "12", "2", SHA) == payload["context"]
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "1", SHA)
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "2", OTHER_SHA)
    payload["context"]["env_name"] = "prod"
    request.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "2", SHA)


PAGES_URL = "https://example.github.io/repo/test-gate/reports/42/2/summary.html"


def pages_response(sha=SHA, run_id="42", attempt="2", url=PAGES_URL):
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def geturl(self):
            return url

        def read(self, size):
            return (
                f'<meta name="report-commit" content="{sha}">'
                f'<meta name="report-run-id" content="{run_id}">'
                f'<meta name="report-run-attempt" content="{attempt}"></html>'
            ).encode()[:size]

    return Response()


def test_waits_for_pages_to_publish_the_verified_summary(monkeypatch):
    responses = iter([None, pages_response()])

    def fetch(url, timeout):
        assert url == PAGES_URL
        response = next(responses)
        if response is None:
            raise HTTPError(url, 404, "Not yet published", None, None)
        return response

    monkeypatch.setattr(notice, "urlopen", fetch)
    monkeypatch.setattr(notice.time, "sleep", lambda _delay: None)
    assert notice.leadership_report_url("example/repo", SHA, "42", "2") == PAGES_URL


@pytest.mark.parametrize("invalid", [
    {"sha": OTHER_SHA}, {"run_id": "41"}, {"attempt": "1"},
    {"url": "https://example.github.io/repo/test-gate/summary.html"},
])
def test_rejects_a_pages_summary_from_another_report(monkeypatch, invalid):
    monkeypatch.setattr(notice, "urlopen", lambda *args, **kwargs: pages_response(**invalid))
    assert notice.leadership_report_url("example/repo", SHA, "42", "2", wait=0) == ""


def test_unavailable_pages_returns_no_url(monkeypatch):
    def fetch(url, timeout):
        raise TimeoutError()

    monkeypatch.setattr(notice, "urlopen", fetch)
    assert notice.leadership_report_url("example/repo", SHA, "42", "2", wait=0) == ""


def test_send_requires_a_report_and_keeps_original_notification_context(tmp_path, monkeypatch):
    request = tmp_path / "request.json"
    context = {
        "env_name": "test", "ok": True, "sha": SHA[:8],
        "run_url": "https://github.com/example/repo/actions/runs/12",
        "elapsed": "3 分", "release_notes": [["修复", ["示例"]]],
    }
    request.write_text(json.dumps({
        "run_id": "12", "run_attempt": "1", "sha": SHA, "context": context,
    }), encoding="utf-8")
    for key, value in {
        "DEPLOYMENT_RUN_ID": "12", "DEPLOYMENT_RUN_ATTEMPT": "1", "DEPLOYMENT_SHA": SHA,
        "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "example/repo",
        "GITHUB_RUN_ID": "25", "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("REPORT_RUN_ID", raising=False)
    monkeypatch.delenv("REPORT_RUN_ATTEMPT", raising=False)
    sent = []

    def send(payload):
        sent.append(payload)
        return 0

    monkeypatch.setattr(notify, "main", send)
    with pytest.raises(ValueError, match="业务报告未生成"):
        notice.process("send", request)
    assert sent == []
    monkeypatch.setenv("REPORT_RUN_ID", "42")
    assert notice.process("send", request) == 0
    assert sent == [{
        **context, "test_report_url": "https://github.com/example/repo/actions/runs/42",
    }]

    monkeypatch.setenv("REPORT_RUN_ATTEMPT", "2")
    monkeypatch.setattr(notice, "urlopen", lambda *args, **kwargs: pages_response())
    assert notice.process("send", request) == 0
    assert sent[-1] == {**context, "test_report_url": PAGES_URL}


@pytest.mark.parametrize(("errcode", "expected"), [(0, 0), (45009, 1)])
def test_report_notification_requires_accepted_image_followup(monkeypatch, errcode, expected):
    monkeypatch.setenv("NOTIFY_WEBHOOKS", "")
    monkeypatch.setenv("NOTIFY_WEBHOOK", "https://qyapi.weixin.qq.com/robot")
    monkeypatch.setenv("NOTIFY_PROVIDER", "wecom")
    monkeypatch.setenv("NOTIFY_STYLE", "image")
    monkeypatch.setattr(notify, "render_image", lambda _context: b"image")

    def post(_webhook, payload):
        code = errcode if payload["msgtype"] == "text" else 0
        return 200, json.dumps({"errcode": code})

    monkeypatch.setattr(notify, "post", post)
    assert notify.main({
        "ok": True, "env_name": "test", "run_url": "https://example.com/deploy",
        "test_report_url": "https://example.com/report",
    }) == expected
