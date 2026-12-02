import json
from fnmatch import fnmatchcase
from pathlib import Path

import allure
import httpx
import pytest
import yaml

from automation.config.models import ApiConfig
from automation.src.clients.api_client import ApiClient
from automation.src.reporting.business_report import business_summary_page, main


@pytest.mark.asyncio
async def test_business_report_redacts_login_response(monkeypatch, tmp_path):
    secrets = {
        "access_token": "synthetic-private-access-token",
        "refresh_token": "synthetic-private-refresh-token",
        "cookie": "synthetic-private-session-cookie",
        "api_key": "synthetic-private-api-key",
        "query": "synthetic-private-query-token",
        "redirect_code": "synthetic-private-redirect-code",
        "password": "synthetic-private-password",
    }
    payload = {
        "access_token": secrets["access_token"],
        "sessions": [{"refreshToken": secrets["refresh_token"], "status": "active"}],
        "credentials": {"password": secrets["password"]},
    }
    headers = {
        "Set-Cookie": f"session={secrets['cookie']}; HttpOnly",
        "X-Api-Key": secrets["api_key"],
        "Location": f"/callback?code={secrets['redirect_code']}",
        "X-Request-ID": "trace-485",
    }
    attachments = []

    def capture_attachment(body, name, **_kwargs):
        source = f"{len(attachments)}-attachment.json"
        (tmp_path / source).write_text(body, encoding="utf-8")
        attachments.append({"name": name, "source": source})

    def respond(request):
        assert request.url.params["token"] == secrets["query"]
        assert json.loads(request.content) == {"password": secrets["password"]}
        return httpx.Response(200, json=payload, headers=headers)

    monkeypatch.setattr(allure, "attach", capture_attachment)
    config = ApiConfig(base_url="http://test.local")
    async with ApiClient(config, transport=httpx.MockTransport(respond)) as api:
        response = await api.post(
            "/api/auth/login",
            params={"token": secrets["query"], "locale": "zh-CN"},
            json={"password": secrets["password"]},
        )

    assert response.json() == payload
    assert response.headers["set-cookie"] == headers["Set-Cookie"]

    attachment_data = {
        attachment["name"]: (tmp_path / attachment["source"]).read_text(encoding="utf-8")
        for attachment in attachments
    }
    logged_request = json.loads(attachment_data["Request"])
    assert logged_request["params"] == {"token": "***", "locale": "zh-CN"}
    logged_response = json.loads(attachment_data["Response"])
    assert logged_response["status_code"] == 200
    assert logged_response["url"] == "http://test.local/api/auth/login"
    assert logged_response["headers"]["location"] == "/callback"
    assert logged_response["headers"]["set-cookie"] == "***"
    assert logged_response["headers"]["x-api-key"] == "***"
    assert logged_response["headers"]["x-request-id"] == "trace-485"
    assert logged_response["body"] == {
        "access_token": "***",
        "sessions": [{"refreshToken": "***", "status": "active"}],
        "credentials": "***",
    }

    result = {
        "name": "Synthetic login scenario",
        "status": "passed",
        "steps": [
            {"name": "POST /api/auth/login", "status": "passed", "attachments": attachments}
        ],
    }
    (tmp_path / "login-result.json").write_text(json.dumps(result), encoding="utf-8")
    report_path = tmp_path / "business-report.html"
    main(["--results", str(tmp_path), "--out", str(report_path)])
    report = report_path.read_text(encoding="utf-8")
    assert "Synthetic login scenario" in report
    assert "trace-485" in report
    for secret in secrets.values():
        assert all(secret not in body for body in attachment_data.values())
        assert secret not in report


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers_and_body",
    [
        {"text": "synthetic-private-response"},
        {"json": "synthetic-private-response"},
    ],
)
async def test_api_client_omits_unstructured_response_body(monkeypatch, headers_and_body):
    attachments = {}
    monkeypatch.setattr(allure, "attach", lambda body, name, **_: attachments.update({name: body}))
    transport = httpx.MockTransport(lambda _: httpx.Response(400, **headers_and_body))

    async with ApiClient(ApiConfig(base_url="http://test.local"), transport=transport) as api:
        response = await api.get("/api/example")

    assert "synthetic-private-response" in response.text
    detail = json.loads(attachments["Response"])
    assert detail["status_code"] == 400
    assert detail["body"] == "[unstructured response body omitted]"
    assert "synthetic-private-response" not in attachments["Response"]


def test_scenario_artifact_matches_allure_download_and_keeps_results_flat():
    workflow = Path(__file__).resolve().parents[4] / ".github/workflows/test-gate.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    report_job = jobs["allure-report"]
    download = next(
        step["with"] for step in report_job["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert "scenarios" in report_job["needs"]
    assert download["merge-multiple"] is False

    scenario_steps = jobs["scenarios"]["steps"]
    uploads = [
        step for step in scenario_steps
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    for name in ("allure-results-scenarios", "allure-results-service-account-rules"):
        [allure_upload] = [step for step in uploads if step["with"]["name"] == name]
        assert fnmatchcase(name, download["pattern"])
        assert allure_upload["if"] == "always()"
        # A directory-only upload puts its files at the artifact root.
        allure_path = allure_upload["with"]["path"]
        assert allure_path == f"automation/output/{name}"
        assert any(f"--alluredir={allure_path}" in step.get("run", "") for step in scenario_steps)
    assert any(
        step["with"]["path"] == "automation/output/safe-junit/junit-scenarios.xml"
        for step in uploads
    )
    assert any(
        "automation.src.reporting.gate_junit" in step.get("run", "")
        and "scenarios" in step["run"].split()
        and step["if"] == "always()"
        for step in scenario_steps
    )


def test_leadership_summary_keeps_verdicts_and_version_without_case_payloads():
    sample = (
        '<details class="business-scenario"><summary>'
        '<span class="module-name">工单</span><strong>提单到关闭</strong>'
        '<span class="business-status success">通过</span>'
        '<span class="coverage">页面实跑</span></summary>'
        '<div>PRIVATE_PAYLOAD</div></details>'
        '<details class="business-scenario"><summary>'
        '<span class="module-name">知识库</span><strong>归档奖励</strong>'
        '<span class="business-status neutral">部分验证</span>'
        '<span class="coverage">接口</span>'
        '<span class="business-snapshot">本次验证 · 1 步<br>卡点 · 财务审核待验证</span>'
        '</summary></details>'
    )
    page = business_summary_page(
        sample, commit="a" * 40, run_id="123", run_attempt="2",
        details_url="https://example.test/allure/?a=1&b=2", details_label="查看 Allure",
    )
    assert f'<meta name="report-commit" content="{"a" * 40}">' in page
    assert '<meta name="report-run-id" content="123">' in page
    assert '<meta name="report-run-attempt" content="2">' in page
    assert "通过 1 条 · 部分验证 1 条" in page
    assert "财务审核待验证" in page
    assert "PRIVATE_PAYLOAD" not in page
    assert '<a href="https://example.test/allure/?a=1&amp;b=2">查看 Allure</a>' in page
