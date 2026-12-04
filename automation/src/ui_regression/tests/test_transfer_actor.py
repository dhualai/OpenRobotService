import json

import httpx
import pytest

from automation.src.ui_regression import transfer_actor
from automation.src.ui_regression.transfer_actor import run_with_temporary_actor


def test_temporary_actor_is_ordinary_and_deactivated_even_when_case_fails():
    account = {}
    updates = []
    statuses = []

    def request(req):
        path = req.url.path
        if path == "/t/api/auth/login":
            return httpx.Response(200, json={"access_token": "local-test-token"})
        assert req.headers["Authorization"] == "Bearer local-test-token"
        if req.method == "POST":
            assert path == "/t/api/admin/users/"
            body = json.loads(req.content)
            assert set(body) == {"username", "name", "password", "status"}
            account.update(body, id="test-id", permissions=[])
            return httpx.Response(200, json={key: value for key, value in account.items() if key != "password"})
        url = f"/t/api/admin/users/{account['username']}"
        if req.method == "PUT":
            assert path == url
            updates.append(json.loads(req.content))
            account.update(updates[-1])
        else:
            assert req.method == "GET" and path == url + "/detail"
        return httpx.Response(200, json={key: value for key, value in account.items() if key != "password"})

    def run_case(username, password):
        assert username == account["username"]
        assert password == account["password"]
        assert account["status"] == "active" and account["permissions"] == []
        return 1

    with httpx.Client(base_url="https://test.example/t", transport=httpx.MockTransport(request)) as client:
        result = run_with_temporary_actor(client, "admin", "local-password", run_case, statuses.append)
    assert result == 1
    assert account["status"] == "inactive"
    assert updates == [{"status": "inactive"}]
    assert statuses == ["unconfirmed", "disabled"]


def test_missing_admin_credentials_record_no_account_without_contacting_site(tmp_path, monkeypatch):
    monkeypatch.setenv("UI_REGRESSION_DEPLOYED", "1")
    monkeypatch.setenv("UI_TICKET_TRANSFER_RESULT", str(tmp_path / "transfer.json"))
    monkeypatch.setenv("UI_REGRESSION_CLEANUP_USERNAME", "admin")
    monkeypatch.delenv("UI_REGRESSION_CLEANUP_PASSWORD", raising=False)

    def unreachable(*args, **kwargs):
        pytest.fail("no HTTP client should be opened")

    monkeypatch.setattr(transfer_actor.httpx, "Client", unreachable)
    with pytest.raises(RuntimeError, match="未配置"):
        transfer_actor.main(["pytest"])
    status = json.loads((tmp_path / "p0-ticket-transfer-actor-status.json").read_text(encoding="utf-8"))
    assert status == {"temporary_actor": "not_created"}
