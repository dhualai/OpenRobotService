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


@pytest.mark.parametrize("attempt", ["1", "2"])
def test_prepare_checks_original_attempt_and_does_not_request_old_reports(tmp_path, monkeypatch, attempt):
    request = tmp_path / "request.json"
    request.write_text(json.dumps({
        "run_id": "12", "run_attempt": attempt, "sha": SHA,
        "deployment_id": "563",
        "context": {"env_name": "test", "ok": True, "sha": SHA[:8]},
    }), encoding="utf-8")
    for key, value in {
        "DEPLOYMENT_RUN_ID": "12", "DEPLOYMENT_RUN_ATTEMPT": attempt, "DEPLOYMENT_SHA": SHA,
        "GITHUB_REPOSITORY": "example/repo", "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)
    title = f"{notice.BACKFILL_TITLE}{SHA} (12/1)"
    paths = []

    def api(path):
        paths.append(path)
        if path == "actions/runs/12":
            return {
                "path": ".github/workflows/deploy-split.yml",
                "head_repository": {"full_name": "example/repo"},
                "event": "workflow_dispatch",
            }
        if path == f"actions/runs/12/attempts/{attempt}/jobs?per_page=100":
            return {"jobs": [{"name": "Deploy (self-hosted)", "conclusion": "success"}]}
        if path == f"{notice.REPORT_WORKFLOW}?event=workflow_dispatch&per_page=100":
            return {"workflow_runs": [run(25, title=title)]}
        if path == "actions/runs/25/jobs?filter=all&per_page=100":
            return {"jobs": [{
                "name": "Notify test deployment with its report",
                "steps": [{"name": "Send test deployment notification", "conclusion": "success"}],
            }]}
        pytest.fail(f"Unexpected lookup: {path}")

    outputs = {}
    monkeypatch.setattr(notice, "github_api", api)
    monkeypatch.setattr(notice, "output", outputs.__setitem__)
    assert notice.process("prepare", request) == 0
    assert outputs == ({"already_notified": "true"} if attempt == "1" else {"deployment_id": "563"})
    assert not any("artifacts" in path or "head_sha" in path for path in paths)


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
    assert notice.deployment_request(request, "12", "2", SHA) == (payload["context"], "")
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "1", SHA)
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "2", OTHER_SHA)
    payload["context"]["env_name"] = "prod"
    request.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError):
        notice.deployment_request(request, "12", "2", SHA)


@pytest.mark.parametrize("deployment_id", [None, 563, "0", "563\nignored=true"])
def test_request_rejects_invalid_deployment_record_id(tmp_path, deployment_id):
    request = tmp_path / "request.json"
    request.write_text(json.dumps({
        "run_id": "12", "run_attempt": "2", "sha": SHA, "deployment_id": deployment_id,
        "context": {"env_name": "test", "ok": True, "sha": SHA[:8]},
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="部署记录编号无效"):
        notice.deployment_request(request, "12", "2", SHA)


PAGES_URL = "https://example.github.io/repo/test-gate/reports/42/2/summary.html"
DEPLOYMENT = {"deployment_run_id": "12", "deployment_run_attempt": "1"}


def pages_response(
    sha=SHA, run_id="42", attempt="2", url=PAGES_URL,
    deployment_run_id="12", deployment_run_attempt="1",
):
    markers = {
        "report-commit": sha,
        "report-run-id": run_id,
        "report-run-attempt": attempt,
        "report-deployment-run-id": deployment_run_id,
        "report-deployment-run-attempt": deployment_run_attempt,
    }
    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def geturl(self):
            return url

        def read(self, size):
            html = "".join(
                f'<meta name="{key}" content="{value}">'
                for key, value in markers.items() if value is not None
            )
            return (html + "</html>").encode()[:size]

    return Response()


@pytest.fixture
def pages_clock(monkeypatch):
    elapsed = 0

    def monotonic():
        return elapsed

    def sleep(delay):
        nonlocal elapsed
        assert delay > 0
        elapsed += delay

    monkeypatch.setattr(notice.time, "monotonic", monotonic)
    monkeypatch.setattr(notice.time, "sleep", sleep)
    return monotonic


def test_waits_for_correct_pages_summary_beyond_the_old_budget(monkeypatch, pages_clock):
    def fetch(url, timeout):
        assert url == PAGES_URL
        if pages_clock() < 130:
            raise HTTPError(url, 404, "Not yet published", None, None)
        if pages_clock() < 150:
            return pages_response(deployment_run_attempt="2")
        return pages_response()

    monkeypatch.setattr(notice, "urlopen", fetch)
    assert notice.leadership_report_url("example/repo", SHA, "42", "2", **DEPLOYMENT) == PAGES_URL
    assert pages_clock() == 150


@pytest.mark.parametrize("invalid", [
    {"sha": OTHER_SHA}, {"run_id": "41"}, {"attempt": "1"},
    {"deployment_run_id": "11"}, {"deployment_run_attempt": "2"},
    {"deployment_run_id": None}, {"deployment_run_attempt": None},
    {"url": "https://example.github.io/repo/test-gate/summary.html"},
])
def test_rejects_a_pages_summary_from_another_report(monkeypatch, invalid):
    monkeypatch.setattr(notice, "urlopen", lambda *args, **kwargs: pages_response(**invalid))
    assert notice.leadership_report_url("example/repo", SHA, "42", "2", **DEPLOYMENT, wait=0) == ""


def test_unavailable_pages_returns_no_url(monkeypatch):
    def fetch(url, timeout):
        raise TimeoutError()

    monkeypatch.setattr(notice, "urlopen", fetch)
    assert notice.leadership_report_url("example/repo", SHA, "42", "2", **DEPLOYMENT, wait=0) == ""


def test_send_requires_a_report_and_keeps_original_notification_context(tmp_path, monkeypatch, pages_clock):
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
        "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "2",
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
    monkeypatch.setenv("REPORT_RUN_ID", "41")
    monkeypatch.setenv("REPORT_RUN_ATTEMPT", "2")
    with pytest.raises(ValueError, match="不属于本次"):
        notice.process("send", request)
    monkeypatch.setenv("REPORT_RUN_ID", "42")
    monkeypatch.setenv("REPORT_RUN_ATTEMPT", "1")
    with pytest.raises(ValueError, match="不属于本次"):
        notice.process("send", request)
    assert sent == []
    monkeypatch.setenv("REPORT_RUN_ATTEMPT", "2")
    monkeypatch.setattr(notice, "notification_already_sent", lambda *args: False)
    def wrong_summary(url, timeout):
        assert sent == []
        return pages_response(sha=OTHER_SHA)

    monkeypatch.setattr(notice, "urlopen", wrong_summary)
    assert notice.process("send", request) == 0
    assert pages_clock() == 600
    assert sent == [{
        **context, "test_report_url": "https://github.com/example/repo/actions/runs/42/attempts/2#artifacts",
    }]

    def pages(repository, sha, report_id, attempt, **deployment):
        assert (repository, sha, report_id, attempt) == ("example/repo", SHA, "42", "2")
        assert deployment == DEPLOYMENT
        return PAGES_URL

    monkeypatch.setattr(notice, "leadership_report_url", pages)
    assert notice.process("send", request) == 0
    assert sent[-1] == {**context, "test_report_url": PAGES_URL}

    monkeypatch.setattr(notice, "notification_already_sent", lambda *args: True)
    assert notice.process("send", request) == 0
    assert len(sent) == 2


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
