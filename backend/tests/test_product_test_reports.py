import copy
import json
import re
from pathlib import Path

import pytest
from sqlalchemy import text

from backend.tests.test_usp_version_members import client
from app.core.config import settings


def test_report_upload_is_controlled_when_feature_is_disabled(client, monkeypatch):
    monkeypatch.setitem(settings.__dict__, "PRODUCT_TEST_REPORTS_ENABLED", False)
    response = client.post("/api/admin/usp/versions/2.11.0/test-reports")
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "FEATURE_DISABLED"


BASE = "/api/admin/usp/versions/2.11.0/test-reports"


@pytest.fixture
def reports(client, monkeypatch):
    from app.models.product_test_report import ProductTestReport
    from app.models.ors_version import OrsVersion
    from app.modules.admin.api import auth
    from app.modules.admin.services import product_report_uploads as uploads

    ProductTestReport.__table__.create(client.engine)
    OrsVersion.__table__.create(client.engine)
    with client.engine.begin() as connection:
        connection.execute(text("ALTER TABLE usp_version_members ADD COLUMN default_for JSON"))
    for product in ("usp", "ors"):
        for version in ("2.11.0", "2.11.1"):
            assert client.post(f"/api/admin/{product}/versions", json={"version_id": version}).status_code == 200
    from app.core.security import create_access_token

    monkeypatch.setitem(settings.__dict__, "PRODUCT_TEST_REPORTS_ENABLED", True)
    monkeypatch.setitem(settings.__dict__, "PRODUCT_TEST_REPORT_RATE_LIMIT", 0)
    objects = {}
    monkeypatch.setattr(uploads, "put_object", lambda key, data: objects.__setitem__(key, data))
    monkeypatch.setattr(uploads, "get_object", lambda key, size: objects[key])
    monkeypatch.setattr(uploads, "remove_object", lambda key: objects.pop(key, None))

    def current_user(username):
        with client.engine.connect() as connection:
            row = connection.execute(text("SELECT * FROM users WHERE username=:username"), {"username": username}).mappings().first()
        return {**client.actor, **row} if row else None

    monkeypatch.setattr(auth, "get_user_with_roles", current_user)

    def sign_in(username):
        client.report_headers = {"Authorization": f"Bearer {create_access_token({'sub': username})}"}
        client.headers.update(client.report_headers)

    client.sign_in = sign_in
    sign_in("editor")
    document = (Path(__file__).resolve().parents[2] / "docs/product-test-report-api.md").read_text(encoding="utf-8")
    manifest = json.loads(next(block for block in re.findall(r"```json\n(.*?)```", document, re.S) if '"schema_version"' in block))
    client.report_manifest = manifest
    client.report_objects = objects
    return client


def upload(client, manifest=None, base=BASE, attachments=(), headers=None):
    return client.post(base, headers=client.report_headers if headers is None else headers, files=[("manifest", (None, json.dumps(manifest or client.report_manifest), "application/json")), *attachments])


def test_complete_business_report_and_replay(reports):
    response = upload(reports)
    assert response.status_code == 201, response.text
    saved = response.json()
    assert saved["summary"] == {"expected": 18, "total": 18, "missing": 0, "passed": 18, "failed": 0, "errors": 0, "skipped": 0, "blocked": 0, "pass_rate": 100.0}
    assert saved["duration_ms"] == 1093000 and saved["status"] == "passed"
    assert saved["replayed"] is False
    replay = upload(reports)
    assert replay.status_code == 200 and replay.json()["report_id"] == saved["report_id"]
    assert replay.json()["replayed"] is True
    detail = reports.get(BASE + "/" + saved["report_id"])
    assert len(detail.json()["cases"]) == 18
    assert detail.json()["uploaded_by_name"] == "配置人"
    assert detail.json()["uploaded_by_id"] == "editor"
    assert detail.json()["uploaded_by_username"] == "editor"
    assert len(reports.get(BASE).json()["items"]) == 1


@pytest.mark.parametrize("change", ["title", "version"])
def test_replay_never_overwrites_content_or_version(reports, change):
    assert upload(reports).status_code == 201
    payload = copy.deepcopy(reports.report_manifest)
    base = BASE
    if change == "title":
        payload["title"] = "different"
    else:
        base = BASE.replace("2.11.0", "2.11.1")
    assert upload(reports, payload, base).status_code == 409
    assert len(reports.get(BASE).json()["items"]) == 1


@pytest.mark.parametrize("status,overall", [("failed", "failed"), ("error", "error"), ("skipped", "incomplete"), ("blocked", "incomplete")])
def test_result_comes_from_cases_not_success_title(reports, status, overall):
    payload = copy.deepcopy(reports.report_manifest)
    payload["cases"][0]["status"] = status
    response = upload(reports, payload)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == overall
    assert response.json()["summary"]["passed"] == 17


def test_missing_elevator_cases_are_not_full_success(reports):
    payload = copy.deepcopy(reports.report_manifest)
    payload["cases"] = payload["cases"][:16]
    saved = upload(reports, payload).json()
    assert saved["status"] == "incomplete"
    assert saved["summary"]["missing"] == 2


def test_upgrade_failure_can_be_saved_without_executed_cases(reports):
    payload = copy.deepcopy(reports.report_manifest)
    payload["upgrade"].update(status="failed", actual_version="v2.11.1")
    payload["upgrade"]["checks"][0]["status"] = "failed"
    payload["cases"] = []
    payload["stages"] = [{"stage_id": "gate", "title": "未执行", "status": "blocked", "exit_code": None}]
    response = upload(reports, payload)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "failed"


@pytest.mark.parametrize("invalid", ["duplicate", "timezone", "stage", "count", "unknown", "upgrade"])
def test_invalid_manifest_is_rejected_without_saved_record(reports, invalid):
    payload = copy.deepcopy(reports.report_manifest)
    if invalid == "duplicate":
        payload["cases"][1]["case_id"] = payload["cases"][0]["case_id"]
    elif invalid == "timezone":
        payload["started_at"] = "2026-12-14T08:39:09"
    elif invalid == "stage":
        payload["cases"][0]["stage_id"] = "missing"
    elif invalid == "count":
        payload["expected_case_count"] = 16
    elif invalid == "unknown":
        payload["uploaded_by"] = "spoofed"
    else:
        payload["upgrade"]["actual_version"] = "wrong"
    response = upload(reports, payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "VALIDATION_ERROR"
    assert reports.get(BASE).json()["items"] == []


def test_upload_requires_personal_login(reports):
    assert upload(reports, headers={"Authorization": ""}).status_code == 401
    assert upload(reports, headers={"Authorization": "Bearer orsr_invalid"}).status_code == 401
    assert upload(reports, headers={"Authorization": "Bearer invalid-login"}).status_code == 401


def test_existing_account_password_login_can_upload_report(reports, monkeypatch):
    import secrets
    from types import SimpleNamespace
    from app.core import auth_routes, auth_service
    from app.core.security import get_password_hash

    password = secrets.token_urlsafe(32)
    user = {**reports.actor, 'password_hash': get_password_hash(password)}
    monkeypatch.setattr(auth_service, 'db_manager', SimpleNamespace(
        get_user_by_usp_username=lambda username: None,
        get_user=lambda username: user if username == 'editor' else None,
    ))
    monkeypatch.setattr(auth_routes.rate_limit, 'login_ip_would_exceed', lambda address: False)
    monkeypatch.setattr(auth_routes.rate_limit, 'login_account_locked', lambda username: False)
    for action in ('login_ip_hit', 'login_record_failure', 'login_record_success'):
        monkeypatch.setattr(auth_routes.rate_limit, action, lambda value: None)
    reports.app.include_router(auth_routes.router, prefix='/api/auth')
    assert reports.post('/api/auth/login', json={'username': 'editor', 'password': secrets.token_urlsafe(32)}).status_code == 401
    login = reports.post('/api/auth/login', json={'username': 'editor', 'password': password})
    assert login.status_code == 200, login.text
    response = upload(reports, headers={'Authorization': 'Bearer ' + login.json()['access_token']})
    assert response.status_code == 201, response.text
    assert response.json()['uploaded_by_id'] == 'editor'


def test_account_version_directory_checks_product_access(reports):
    response = reports.get("/api/admin/usp/test-report-versions", headers=reports.report_headers)
    assert response.status_code == 200, response.text
    assert "2.11.0" in {item["version_id"] for item in response.json()["items"]}
    assert reports.get("/api/admin/ors/test-report-versions").status_code == 200
    reports.sign_in("other")
    assert reports.get("/api/admin/usp/test-report-versions").status_code == 403
    assert reports.get("/api/admin/ors/test-report-versions").status_code == 403


def test_attachments_are_saved_once_and_downloaded_with_scope(reports):
    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "full", "filename": "report.md", "kind": "full_report"}]
    payload["cases"][0]["artifact_refs"] = ["full"]
    files = [("files", ("report.md", b"# offline evidence", "text/markdown"))]
    saved = upload(reports, payload, attachments=files).json()
    assert len(reports.report_objects) == 1
    assert upload(reports, payload, attachments=files).json()["replayed"] is True
    assert len(reports.report_objects) == 1
    url = BASE + "/" + saved["report_id"]
    detail = reports.get(url).json()
    artifact = detail["artifacts"][0]
    assert "object_key" not in json.dumps(detail)
    assert f"/{saved['report_id']}/{artifact['artifact_id']}" not in next(iter(reports.report_objects))
    download = reports.get(url + "/artifacts/" + artifact["artifact_id"])
    assert download.content == b"# offline evidence"
    assert download.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in download.headers["content-disposition"]
    assert reports.get(url.replace("2.11.0", "2.11.1")).status_code == 404
    assert reports.get(url.replace("/usp/", "/ors/")).status_code == 404


@pytest.mark.parametrize("filename,status", [("../outside.json", 422), ("run.html", 415)])
def test_unsafe_attachment_names_and_types_are_rejected(reports, filename, status):
    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "evidence", "filename": filename, "kind": "evidence"}]
    response = upload(reports, payload, attachments=[("files", (filename, b"data", "application/octet-stream"))])
    assert response.status_code == status, response.text
    assert reports.report_objects == {}


def test_missing_attachment_is_rejected(reports):
    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "evidence", "filename": "test.json", "kind": "evidence"}]
    assert upload(reports, payload).status_code == 400


def test_history_filter_pagination_and_late_upload(reports):
    assert upload(reports).status_code == 201
    payload = copy.deepcopy(reports.report_manifest)
    payload.update(run_id="older", started_at="2026-12-13T08:39:09+08:00", finished_at="2026-12-13T08:57:22+08:00")
    payload["environment"]["name"] = "other"
    assert upload(reports, payload).status_code == 201
    first = reports.get(BASE + "?limit=1").json()
    assert first["items"][0]["run_id"] != "older"
    second = reports.get(BASE, params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert second["items"][0]["run_id"] == "older"
    assert len(reports.get(BASE + "?environment=other").json()["items"]) == 1
    assert reports.get(BASE + "?cursor=invalid").status_code == 422


def test_missing_schema_is_explicit_not_server_crash(reports):
    with reports.engine.begin() as connection:
        connection.execute(text("DROP TABLE product_test_reports"))
    response = upload(reports)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "SCHEMA_NOT_READY"


def test_user_visibility_is_checked_for_reads(reports):
    assert upload(reports).status_code == 201
    with reports.engine.begin() as connection:
        connection.execute(text("UPDATE users SET usp_product_visible=0 WHERE id='editor'"))
    assert reports.get(BASE).status_code == 403


def test_filtered_environment_directory_is_not_limited_to_current_page(reports):
    assert upload(reports).status_code == 201
    payload = copy.deepcopy(reports.report_manifest)
    payload["run_id"] = "other-environment"
    payload["environment"]["name"] = "staging"
    assert upload(reports, payload).status_code == 201
    response = reports.get(BASE + "?environment=staging&limit=1").json()
    assert response["environments"] == ["staging", "usp-auto-test"]


def test_storage_failure_removes_partial_uploads_and_does_not_save(reports, monkeypatch):
    from app.modules.admin.services import product_report_uploads as uploads

    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "first", "filename": "first.json", "kind": "evidence"}, {"key": "second", "filename": "second.json", "kind": "evidence"}]

    def failing_put(key, data):
        if reports.report_objects:
            raise RuntimeError("offline storage failure")
        reports.report_objects[key] = data

    monkeypatch.setattr(uploads, "put_object", failing_put)
    files = [("files", ("first.json", b"{}", "application/json")), ("files", ("second.json", b"{}", "application/json"))]
    response = upload(reports, payload, attachments=files)
    assert response.status_code == 503
    assert reports.report_objects == {}
    assert reports.get(BASE).json()["items"] == []


def test_uncertain_commit_does_not_delete_committed_attachments(reports, monkeypatch):
    from sqlalchemy.orm import Session
    from sqlalchemy.exc import OperationalError

    original = Session.commit

    def uncertain_commit(session):
        original(session)
        raise OperationalError("offline commit acknowledgment lost", None, None)

    monkeypatch.setattr(Session, "commit", uncertain_commit)
    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "full", "filename": "report.md", "kind": "full_report"}]
    response = upload(reports, payload, attachments=[("files", ("report.md", b"report", "text/markdown"))])
    assert response.status_code == 200, response.text
    assert response.json()["replayed"] is True
    assert len(reports.report_objects) == 1


def test_renamed_version_keeps_history_and_idempotency(reports):
    saved = upload(reports).json()
    renamed = reports.patch("/api/admin/usp/versions/2.11.0", json={"version_id": "2.11.4"})
    assert renamed.status_code == 200, renamed.text
    new_base = BASE.replace("2.11.0", "2.11.4")
    assert reports.get(new_base + "/" + saved["report_id"]).status_code == 200
    replay = upload(reports, base=new_base)
    assert replay.status_code == 200 and replay.json()["replayed"] is True


def test_ors_report_uses_ors_versions_and_survives_manual_rename(reports):
    base = BASE.replace("/usp/", "/ors/")
    saved = upload(reports, base=base)
    assert saved.status_code == 201, saved.text
    renamed = reports.patch("/api/admin/ors/versions/2.11.0", json={"version_id": "2.11.4"})
    assert renamed.status_code == 200
    assert reports.get(base.replace("2.11.0", "2.11.4") + "/" + saved.json()["report_id"]).status_code == 200
    assert reports.get(BASE).json()["items"] == []


def test_malformed_cursor_object_is_a_validation_error(reports):
    import base64

    cursor = base64.urlsafe_b64encode(b"{}").decode()
    assert reports.get(BASE, params={"cursor": cursor}).status_code == 422


def test_account_reads_and_file_size_limit(reports, monkeypatch):
    from app.modules.admin.services import product_report_uploads as uploads

    assert reports.get(BASE).status_code == 200
    monkeypatch.setattr(uploads, "MAX_FILE_BYTES", 2)
    payload = copy.deepcopy(reports.report_manifest)
    payload["artifacts"] = [{"key": "full", "filename": "report.md", "kind": "full_report"}]
    assert upload(reports, payload, attachments=[("files", ("report.md", b"too large", "text/plain"))]).status_code == 413


def test_upload_rate_limit_and_unavailable_limiter_fail_closed(reports, monkeypatch):
    from app.core import rate_limit

    monkeypatch.setitem(settings.__dict__, 'PRODUCT_TEST_REPORT_RATE_LIMIT', 1)
    monkeypatch.setattr(rate_limit, '_hit', lambda key, seconds: 2)
    response = upload(reports)
    assert response.status_code == 429 and response.headers['Retry-After'] == '60'
    monkeypatch.setattr(rate_limit, '_hit', lambda key, seconds: None)
    assert upload(reports).status_code == 503
    assert reports.get(BASE).json()['items'] == []


@pytest.mark.parametrize("product", ["usp", "ors"])
@pytest.mark.parametrize("username", ["other", "inactive"])
def test_account_without_active_product_access_cannot_operate_reports(reports, product, username):
    reports.sign_in(username)
    base = BASE.replace("/usp/", f"/{product}/")
    assert upload(reports, base=base).status_code == 403
    assert reports.get(base).status_code == 403
    assert reports.get(base + "/unknown").status_code == 403
    assert reports.get(base + "/unknown/artifacts/unknown").status_code == 403
    assert reports.get(f"/api/admin/{product}/test-report-versions").status_code == 403
    assert reports.report_objects == {}


def test_account_is_rechecked_after_product_access_is_revoked(reports):
    assert upload(reports).status_code == 201
    with reports.engine.begin() as connection:
        connection.execute(text("UPDATE users SET usp_product_visible=0 WHERE id='editor'"))
    assert upload(reports).status_code == 403
    assert reports.get(BASE).status_code == 403


def test_upload_identity_is_server_owned_and_stays_with_original_account(reports):
    saved = upload(reports)
    assert saved.status_code == 201, saved.text
    original = saved.json()
    reports.sign_in("alice")
    second = upload(reports)
    assert second.status_code == 201, second.text
    assert second.json()["uploaded_by_id"] == "u1"
    assert second.json()["uploaded_by_name"] == "张工"
    assert second.json()["report_id"] != original["report_id"]
    with reports.engine.begin() as connection:
        connection.execute(text("UPDATE users SET name='已改名' WHERE id='editor'"))
    detail = reports.get(BASE + "/" + original["report_id"]).json()
    assert detail["uploaded_by_id"] == "editor"
    assert detail["uploaded_by_username"] == "editor"
    assert detail["uploaded_by_name"] == "配置人"


def test_same_account_rename_keeps_original_upload_and_replay(reports):
    original = upload(reports).json()
    with reports.engine.begin() as connection:
        connection.execute(text("UPDATE users SET name='新姓名' WHERE id='editor'"))
    reports.sign_in('editor')
    replay = upload(reports)
    assert replay.status_code == 200, replay.text
    assert replay.json()['report_id'] == original['report_id']
    assert replay.json()['uploaded_by_name'] == '配置人'


def test_legacy_machine_report_keeps_source_without_inventing_personal_identity(reports):
    from sqlalchemy.orm import Session
    from app.models.product_test_report import ProductTestReport

    original = upload(reports).json()
    with Session(reports.engine) as session:
        row = session.get(ProductTestReport, original['report_id'])
        row.payload = {name: value for name, value in row.payload.items() if name != 'uploaded_by'}
        row.source_id = 'legacy-runner'
        row.source_name = '历史回归程序'
        session.commit()
    detail = reports.get(BASE + '/' + original['report_id']).json()
    assert detail['uploaded_by_id'] is None
    assert detail['uploaded_by_username'] is None
    assert detail['uploaded_by_name'] == '历史回归程序'
    assert upload(reports).status_code == 201


def test_upload_rate_limit_is_scoped_to_current_account(reports, monkeypatch):
    from app.core import rate_limit

    counts = {}

    def hit(key, seconds):
        counts[key] = counts.get(key, 0) + 1
        return counts[key]

    monkeypatch.setitem(settings.__dict__, 'PRODUCT_TEST_REPORT_RATE_LIMIT', 1)
    monkeypatch.setattr(rate_limit, '_hit', hit)
    assert upload(reports).status_code == 201
    assert upload(reports).status_code == 429
    reports.sign_in('alice')
    assert upload(reports).status_code == 201


@pytest.mark.parametrize("field,value", [("uploaded_by", {"id": "u2"}), ("uploaded_by_id", "u2"), ("uploaded_by_name", "李工"), ("source_id", "another-user")])
def test_manifest_cannot_impersonate_another_account(reports, field, value):
    payload = copy.deepcopy(reports.report_manifest)
    payload[field] = value
    assert upload(reports, payload).status_code == 422
    assert reports.get(BASE).json()["items"] == []


def test_reports_reject_query_login_and_refresh_credentials(reports, monkeypatch):
    from datetime import timedelta
    from app.core import security
    from app.core.security import create_access_token, create_refresh_token

    monkeypatch.setattr(security, 'is_refresh_token_blacklisted', lambda identifier: False)
    refresh = create_refresh_token({"sub": "editor"})
    expired = create_access_token({"sub": "editor"}, expires_delta=timedelta(seconds=-1))
    for credential in (refresh, expired):
        assert upload(reports, headers={"Authorization": f"Bearer {credential}"}).status_code == 401
    assert reports.get(BASE, params={"token": reports.report_headers["Authorization"][7:]}, headers={"Authorization": ""}).status_code == 401


def test_old_machine_credentials_no_longer_grant_report_access(reports, monkeypatch):
    import hashlib
    import secrets

    token = 'orsr_' + secrets.token_urlsafe(32)
    source = {"source_id": "legacy-runner", "name": "旧程序", "token_sha256": hashlib.sha256(token.encode()).hexdigest(), "products": ["usp"], "scopes": ["versions:read", "test-reports:read", "test-reports:write"]}
    monkeypatch.setitem(settings.__dict__, 'PRODUCT_TEST_REPORT_SOURCES', json.dumps([source]))
    headers = {"Authorization": f"Bearer {token}"}
    assert upload(reports, headers=headers).status_code == 401
    assert reports.get(BASE, headers=headers).status_code == 401
    assert reports.get('/api/admin/usp/test-report-versions', headers=headers).status_code == 401


def test_report_operations_record_current_account_without_credentials(reports, caplog):
    import logging

    caplog.set_level(logging.INFO, logger='AAS.operation')
    payload = copy.deepcopy(reports.report_manifest)
    payload['artifacts'] = [{"key": "full", "filename": "report.md", "kind": "full_report"}]
    files = [("files", ("report.md", b"# regression", "text/markdown"))]
    saved = upload(reports, payload, attachments=files)
    assert saved.status_code == 201, saved.text
    report_id = saved.json()['report_id']
    assert upload(reports, payload, attachments=files).status_code == 200
    reports.sign_in('alice')
    assert reports.get('/api/admin/usp/test-report-versions').status_code == 200
    assert reports.get(BASE).status_code == 200
    detail = reports.get(BASE + '/' + report_id).json()
    artifact_id = detail['artifacts'][0]['artifact_id']
    assert reports.get(BASE + '/' + report_id + '/artifacts/' + artifact_id).content == b'# regression'
    events = [json.loads(record.message) for record in caplog.records if record.name == 'AAS.operation']
    by_action = {event['action']: event for event in events}
    assert set(by_action) == {'upload', 'replay', 'versions', 'list', 'view', 'download'}
    assert by_action['upload']['user_id'] == 'editor'
    assert by_action['replay']['user_id'] == 'editor'
    for action in ('versions', 'list', 'view', 'download'):
        assert by_action[action]['user_id'] == 'u1'
        assert by_action[action]['username'] == 'alice'
        assert by_action[action]['user_name'] == '张工'
        assert by_action[action]['occurred_at']
    assert by_action['download']['report_id'] == report_id
    assert by_action['download']['artifact_id'] == artifact_id
    assert reports.report_headers['Authorization'][7:] not in caplog.text
    assert '# regression' not in caplog.text


def test_malformed_multipart_is_a_client_error(reports):
    response = reports.post(BASE, headers={**reports.report_headers, 'Content-Type': 'multipart/form-data; boundary=report-boundary'}, content=b'not a multipart body')
    assert response.status_code == 400
    assert response.json()['detail']['code'] == 'INVALID_MULTIPART'


def test_streaming_parser_stops_oversized_files_before_buffering_remaining_bytes(monkeypatch):
    import asyncio
    from starlette.datastructures import Headers
    from fastapi import HTTPException
    from app.modules.admin.services import product_report_uploads as uploads

    consumed = []

    class StreamRequest:
        headers = Headers({'Content-Type': 'multipart/form-data; boundary=report-boundary'})

        async def stream(self):
            consumed.append('first')
            yield b'--report-boundary\r\nContent-Disposition: form-data; name="files"; filename="report.md"\r\n\r\ntoo large'
            consumed.append('remaining')
            yield b'\r\n--report-boundary--\r\n'

    async def parse():
        async with uploads.report_form(StreamRequest()):
            pytest.fail('Oversized file accepted')

    monkeypatch.setattr(uploads, 'MAX_FILE_BYTES', 2)
    with pytest.raises(HTTPException) as error:
        asyncio.run(parse())
    assert error.value.status_code == 413
    assert consumed == ['first']


def test_private_reports_cannot_use_generic_file_proxies_or_presigned_links(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from unittest.mock import MagicMock
    from app.modules.tasks.api.attachment import router as task_files
    from app.modules.call.api.attachment import router as call_files
    from app.utils.minio_client import minio_client
    from app.utils.attachment_proxy import minio_ranged_response

    storage = MagicMock()
    storage.stat_object.return_value.size = 10
    storage.stat_object.return_value.content_type = 'text/plain'
    monkeypatch.setattr(minio_client, '_client', storage)
    application = FastAPI()
    application.include_router(task_files, prefix='/tasks')
    application.include_router(call_files, prefix='/call')
    path = f'{settings.COMMENT_BUCKET}/product-test-reports/' + 'a' * 32 + '/' + 'b' * 32
    with TestClient(application, raise_server_exceptions=False) as proxy:
        for prefix in ('/tasks/files/', '/call/files/'):
            assert proxy.get(prefix + path).status_code == 404
    for signer in (minio_client.get_presigned_url, minio_client.get_presigned_put_url):
        with pytest.raises(HTTPException) as error:
            signer(path)
        assert error.value.status_code == 404
    with pytest.raises(HTTPException):
        minio_ranged_response(settings.COMMENT_BUCKET, path.split('/', 1)[1], 10, None, 'text/plain', 'attachment')
    storage.stat_object.assert_not_called()
    storage.get_object.assert_not_called()
    storage.presigned_get_object.assert_not_called()
    storage.presigned_put_object.assert_not_called()


@pytest.mark.parametrize('key', ['product-test-reports/private', 'product-test-reports%2Fprivate', 'product-test-reports%252Fprivate', 'other/../product-test-reports/private'])
def test_reserved_report_prefix_cannot_be_encoded_to_bypass_isolation(key):
    from fastapi import HTTPException
    from app.utils.private_objects import ensure_generic_object

    with pytest.raises(HTTPException) as error:
        ensure_generic_object(key)
    assert error.value.status_code == 404
    ensure_generic_object('ticket-comments/safe/image.png')


def test_report_bearing_calendar_version_cannot_be_replaced_as_empty_placeholder(reports):
    from sqlalchemy.orm import Session
    from app.models.usp_version import UspVersion

    with Session(reports.engine) as session:
        version = session.get(UspVersion, '2.11.0')
        version.version_meta = {'origin': 'calendar'}
        session.commit()
    saved = upload(reports)
    assert saved.status_code == 201
    response = reports.patch('/api/admin/usp/versions/2.11.1', json={'version_id': '2.11.0'})
    assert response.status_code == 409
    assert reports.get(BASE).json()['items'][0]['report_id'] == saved.json()['report_id']


def test_member_only_historical_versions_are_readable_without_creating_settings(reports):
    with reports.engine.begin() as connection:
        connection.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES ('v02.010.00', '测试', 'u1', 'editor')"))
    directory = reports.get('/api/admin/usp/test-report-versions', headers=reports.report_headers).json()
    assert '2.10.0' in {item['version_id'] for item in directory['items']}
    base = BASE.replace('2.11.0', '2.10.0')
    assert reports.get(base).status_code == 200
    saved = upload(reports, base=base)
    assert saved.status_code == 201, saved.text
    assert reports.get(base).json()['items'][0]['report_id'] == saved.json()['report_id']
    with reports.engine.connect() as connection:
        assert connection.scalar(text("SELECT COUNT(*) FROM usp_version_settings WHERE version_id IN ('2.10.0','v02.010.00')")) == 0


def test_usp_numeric_version_aliases_use_existing_canonicalization(reports):
    saved = upload(reports, base=BASE.replace('2.11.0', 'V02.011.00'))
    assert saved.status_code == 201, saved.text
    assert saved.json()['version_id'] == '2.11.0'
    assert upload(reports).json()['replayed'] is True
