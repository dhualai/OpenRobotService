import pytest
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.db import get_db
from app.models.ors_version import OrsVersion
from app.models.usp_version import UspVersion
from app.modules.admin import admin_router
from app.modules.admin.api.auth import get_current_active_user_from_token


DEPARTMENT_ID = "34555bff-3321-4628-9a21-31d3beb5a0d0"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, 'USP_ORG_REFERENCE_USER_ID', 'anchor')
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE companies (id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), status VARCHAR(16) DEFAULT 'approved')"))
        connection.execute(text("CREATE TABLE departments (id VARCHAR(64) PRIMARY KEY, name VARCHAR(128), company_id VARCHAR(64), status VARCHAR(16) DEFAULT 'approved')"))
        connection.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), name VARCHAR(128), status VARCHAR(32), department_id VARCHAR(64), usp_product_visible BOOLEAN NULL, company_id VARCHAR(64))"))
        connection.execute(text("CREATE TABLE usp_version_settings (version_id VARCHAR(100) PRIMARY KEY, document_ids JSON NOT NULL, members_configured BOOLEAN NOT NULL DEFAULT 0, updated_by VARCHAR(64) NOT NULL, members JSON NULL, version_meta JSON NULL)"))
        connection.execute(text("CREATE TABLE usp_version_members (version_id VARCHAR(100), role VARCHAR(16), user_id VARCHAR(64), updated_by VARCHAR(64) NOT NULL, default_for JSON NULL, PRIMARY KEY (version_id, role, user_id))"))
        connection.execute(text("INSERT INTO users (id,username,name,status,department_id) VALUES ('u1','alice','张工','active',:dept),('u2','bob','李工','active',:dept),('u3','other','其他部门','active','other-dept'),('u4','inactive','停用人员','inactive',:dept),('editor','editor','配置人','active',:dept)"), {"dept": DEPARTMENT_ID})
        connection.execute(text("INSERT INTO companies (id,name) VALUES ('company-a','研发公司'), ('company-b','其他公司')"))
        connection.execute(text("INSERT INTO departments (id,name,company_id) VALUES (:dept,'智能规划研究院','company-a'), ('other-dept','其他部门','company-a'), ('migrated','新规划研究院','company-a'), ('same-name','新规划研究院','company-b')"), {"dept": DEPARTMENT_ID})
        connection.execute(text("UPDATE users SET company_id='company-a'"))
        connection.execute(text("INSERT INTO users (id,username,name,status,company_id,department_id) VALUES ('anchor','wechat_test','董华来','active','company-a',:dept)"), {"dept": DEPARTMENT_ID})
    application = FastAPI()
    application.include_router(admin_router, prefix="/api")
    actor = {"id": "editor", "username": "editor", "name": "配置人", "status": "active", "department_id": DEPARTMENT_ID, "permissions": ["frontend:kb:write"]}
    application.dependency_overrides[get_current_active_user_from_token] = lambda: actor

    def database():
        with Session(engine) as session:
            yield session

    application.dependency_overrides[get_db] = database
    with TestClient(application, raise_server_exceptions=False) as test_client:
        test_client.actor = actor
        test_client.engine = engine
        yield test_client
    engine.dispose()


def create_test_version(client, version_id="2.11.0"):
    assert client.post("/api/admin/usp/versions", json={"version_id": version_id}).status_code == 200


def add_stored_version(session, **values):
    session.add(UspVersion(**values))
    for member in values.get("members") or []:
        session.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES (:version_id, :role, :user_id, :updated_by)"), {"version_id": values["version_id"], **member})


def test_options_only_expose_active_institute_users(client):
    response = client.get("/api/admin/usp/member-options")
    assert response.status_code == 200
    data = response.json()
    assert data["department_id"] == DEPARTMENT_ID
    assert {row["id"] for row in data["items"]} == {"u1", "u2", "editor", "anchor"}
    assert all(set(row) == {"id", "username", "name"} for row in data["items"])


def test_usp_and_ors_follow_the_anchor_after_department_migration(client):
    OrsVersion.__table__.create(client.engine)
    create_test_version(client)
    assert client.post('/api/admin/ors/versions', json={'version_id': '1.0.0'}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET username='renamed' WHERE id='anchor'"))
        connection.execute(text("UPDATE users SET department_id='migrated' WHERE id IN ('anchor','u1')"))
        connection.execute(text("UPDATE users SET company_id='company-b', department_id='same-name', name='董华来' WHERE id='u3'"))
        connection.execute(text("UPDATE users SET department_id='migrated' WHERE id='u4'"))
    assert client.get('/api/admin/ors/member-options').status_code == 403

    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET usp_product_visible=1 WHERE id='editor'"))
    for product, version in [('usp', '2.11.0'), ('ors', '1.0.0')]:
        base = f'/api/admin/{product}'
        options = client.get(f'{base}/member-options')
        assert options.status_code == 200, options.text
        assert options.json()['department_id'] == 'migrated'
        assert options.json()['department_name'] == '新规划研究院'
        assert {row['id'] for row in options.json()['items']} == {'anchor', 'u1'}
        url = f'{base}/versions/{version}/members'
        for user_id in ('u2', 'u3', 'u4'):
            response = client.put(url, json={'items': [{'role': '产品经理', 'user_id': user_id}]})
            assert response.status_code == 400, response.text
        response = client.put(url, json={'items': [{'role': '产品经理', 'user_id': 'u1'}]})
        assert response.status_code == 200, response.text


@pytest.mark.parametrize('anchor_update', [
    "company_id=NULL", "company_id='company-b'", "status='inactive'",
])
def test_member_options_do_not_fall_back_to_a_display_name_or_old_department(client, anchor_update):
    with client.engine.begin() as connection:
        connection.execute(text(f"UPDATE users SET {anchor_update} WHERE id='anchor'"))
        connection.execute(text("UPDATE users SET username='董华来', name='董华来' WHERE id='u1'"))
    response = client.get('/api/admin/usp/member-options')
    assert response.status_code == 200, response.text
    assert response.json() == {'department_id': None, 'department_name': None, 'items': []}


def test_documents_are_saved_per_calendar_version_and_can_be_cleared(client):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.get(url).json() == {"document_ids": [], "can_edit": True}
    payload = {"document_ids": ["req-2", "req-1"]}
    assert client.put(url, json=payload).status_code == 200
    assert client.get(url).json()["document_ids"] == ["req-2", "req-1"]
    assert client.get("/api/admin/usp/versions/2.11.1/documents").json()["document_ids"] == []
    assert client.put(url, json={"document_ids": []}).status_code == 200
    assert client.get(url).json()["document_ids"] == []


@pytest.mark.parametrize("payload", [
    {"document_ids": [""]},
    {"document_ids": ["x" * 256]},
    {"document_ids": ["req-1"], "can_edit": True},
])
def test_invalid_document_payload_does_not_overwrite_saved_selection(client, payload):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.put(url, json={"document_ids": ["req-1"]}).status_code == 200
    assert client.put(url, json=payload).status_code == 422
    assert client.get(url).json()["document_ids"] == ["req-1"]


def test_duplicate_documents_are_rejected_without_overwriting(client):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.put(url, json={"document_ids": ["req-2"]}).status_code == 200
    assert client.put(url, json={"document_ids": ["req-1", "req-1"]}).status_code == 400
    assert client.get(url).json()["document_ids"] == ["req-2"]


def test_document_configuration_requires_existing_edit_permission(client):
    client.actor["permissions"] = []
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.get(url).json() == {"document_ids": [], "can_edit": False}
    assert client.put(url, json={"document_ids": ["req-1"]}).status_code == 403


@pytest.mark.parametrize("permission", ["admin", "*", "frontend:kb:admin", "frontend:kb:*"])
def test_existing_management_permissions_allow_document_configuration(client, permission):
    create_test_version(client)
    client.actor["permissions"] = [permission]
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.put(url, json={"document_ids": ["req-1"]}).status_code == 200


def test_document_selection_limit_does_not_erase_existing_configuration(client):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.put(url, json={"document_ids": ["req-1"]}).status_code == 200
    assert client.put(url, json={"document_ids": [f"req-{index}" for index in range(201)]}).status_code == 422
    assert client.get(url).json()["document_ids"] == ["req-1"]


def test_document_endpoints_require_login(client):
    client.app.dependency_overrides.pop(get_current_active_user_from_token)
    url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.get(url).status_code == 401
    assert client.put(url, json={"document_ids": []}).status_code == 401


@pytest.mark.parametrize("version_id", ["2.11.0", "v2.11.0", "V02.011.00"])
def test_calendar_members_can_read_legacy_release_without_resurrecting_cleared_members(client, version_id):
    create_test_version(client)
    legacy_url = "/api/admin/usp/versions/release-1/members"
    with Session(client.engine) as session:
        add_stored_version(session, version_id="release-1", members=[{"role": "研发", "user_id": "u1", "updated_by": "old-editor"}], members_configured=True, updated_by="old-editor")
        session.commit()
    url = f"/api/admin/usp/versions/{version_id}/members?fallback_version_id=release-1"
    documents_url = "/api/admin/usp/versions/2.11.0/documents"
    assert client.put(documents_url, json={"document_ids": ["req-1"]}).status_code == 200
    assert client.get(url).json()["items"][0]["user_id"] == "u1"
    assert client.put(url, json={"items": []}).status_code == 200
    assert client.get(url).json()["items"] == []
    assert client.get(legacy_url).json()["items"][0]["user_id"] == "u1"
    assert client.put(legacy_url, json={"items": []}).status_code == 422
    assert client.get(legacy_url).json()["items"][0]["user_id"] == "u1"
    assert client.get(documents_url).json()["document_ids"] == ["req-1"]
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.0").members_configured is True


def test_document_save_does_not_erase_members(client):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0"
    assert client.put(f"{url}/members", json={"items": [{"role": "测试", "user_id": "u2"}]}).status_code == 200
    assert client.put(f"{url}/documents", json={"document_ids": ["req-1"]}).status_code == 200
    assert client.get(f"{url}/members").json()["items"][0]["user_id"] == "u2"


def test_members_are_persisted_per_version_and_can_be_cleared(client):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/members"
    assert client.get(url).json() == {"items": [], "can_edit": True}
    payload = {"items": [{"role": "负责人", "user_id": "u1"}, {"role": "研发", "user_id": "u2"}]}
    saved = client.put(url, json=payload)
    assert saved.status_code == 200
    assert {(row["role"], row["name"]) for row in saved.json()["items"]} == {("负责人", "张工"), ("研发", "李工")}
    assert client.get(url).json()["items"] == saved.json()["items"]
    assert client.get("/api/admin/usp/versions/2.11.1/members").json()["items"] == []
    assert client.put(url, json={"items": []}).status_code == 200
    assert client.get(url).json()["items"] == []


@pytest.mark.parametrize("user_id", ["u3", "u4", "missing"])
def test_invalid_member_does_not_erase_previous_configuration(client, user_id):
    create_test_version(client)
    url = "/api/admin/usp/versions/2.11.0/members"
    assert client.put(url, json={"items": [{"role": "测试", "user_id": "u1"}]}).status_code == 200
    response = client.put(url, json={"items": [{"role": "研发", "user_id": user_id}]})
    assert response.status_code == 400
    assert client.get(url).json()["items"][0]["user_id"] == "u1"


def test_read_only_user_cannot_write_even_when_selecting_valid_users(client):
    client.actor["permissions"] = []
    url = "/api/admin/usp/versions/2.11.0/members"
    assert client.get(url).json() == {"items": [], "can_edit": False}
    assert client.put(url, json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 403


@pytest.mark.parametrize("permission", ["admin", "*", "frontend:kb:admin", "frontend:kb:*"])
def test_existing_kb_management_permissions_allow_editing(client, permission):
    create_test_version(client)
    client.actor["permissions"] = [permission]
    response = client.put("/api/admin/usp/versions/2.11.0/members", json={"items": []})
    assert response.status_code == 200


@pytest.mark.parametrize("items", [[{"role": "访客", "user_id": "u1"}], [{"role": "研发", "user_id": "u1", "name": "伪造姓名"}], [{"role": "研发", "user_id": "u1", "updated_by": "forged-editor"}]])
def test_invalid_role_and_client_supplied_identity_are_rejected(client, items):
    assert client.put("/api/admin/usp/versions/2.11.0/members", json={"items": items}).status_code == 422


def test_duplicate_bindings_are_rejected(client):
    member = {"role": "研发", "user_id": "u1"}
    assert client.put("/api/admin/usp/versions/2.11.0/members", json={"items": [member, member]}).status_code == 400


@pytest.mark.parametrize("version_id", ["2.11.1", "v2.11.1", "V2.11.1", "v02.011.01"])
def test_member_version_aliases_persist_the_canonical_number(client, version_id):
    create_test_version(client, version_id)
    response = client.put(f"/api/admin/usp/versions/{version_id}/members", json={"items": [{"role": "负责人", "user_id": "u1"}]})
    assert response.status_code == 200
    for alias in ("2.11.1", "v2.11.1", "V02.011.01"):
        assert client.get(f"/api/admin/usp/versions/{alias}/members").json()["items"] == response.json()["items"]
    with Session(client.engine) as session:
        versions = session.scalars(select(UspVersion)).all()
        assert [(version.version_id, version.members) for version in versions] == [("2.11.1", [{"role": "负责人", "user_id": "u1", "updated_by": "editor", "default_for": []}])]
        settings = session.get(UspVersion, "2.11.1")
        assert settings.members_configured is True
        assert settings.updated_by == "editor"


def test_alias_updates_only_the_selected_version_and_records_the_last_editor(client):
    create_test_version(client)
    create_test_version(client, "2.11.1")
    first_url = "/api/admin/usp/versions/2.11.0/members"
    second_url = "/api/admin/usp/versions/2.11.1/members"
    assert client.put(first_url, json={"items": [{"role": "负责人", "user_id": "u1"}]}).status_code == 200
    assert client.put(second_url, json={"items": [{"role": "测试", "user_id": "u2"}]}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("INSERT INTO users (id,username,status,company_id,department_id) VALUES ('another-editor','another-account','active','company-a',:dept)"), {"dept": DEPARTMENT_ID})
    client.actor.update(id="another-editor", username="another-account")
    payload = {"items": [{"role": "研发", "user_id": "u1"}, {"role": "研发", "user_id": "u2"}, {"role": "负责人", "user_id": "u1"}]}
    assert client.put("/api/admin/usp/versions/v2.11.1/members", json=payload).status_code == 200
    assert {(member["role"], member["user_id"]) for member in client.get(second_url).json()["items"]} == {("研发", "u1"), ("研发", "u2"), ("负责人", "u1")}
    with Session(client.engine) as session:
        versions = session.scalars(select(UspVersion)).all()
        assert {(version.version_id, member["role"], member["user_id"], member["updated_by"]) for version in versions for member in version.members} == {
            ("2.11.0", "负责人", "u1", "editor"),
            ("2.11.1", "研发", "u1", "another-editor"),
            ("2.11.1", "研发", "u2", "another-editor"),
            ("2.11.1", "负责人", "u1", "another-editor"),
        }
    assert client.put("/api/admin/usp/versions/V02.011.01/members", json={"items": []}).status_code == 200
    assert client.get(second_url).json()["items"] == []
    assert client.get(first_url).json()["items"][0]["user_id"] == "u1"


def test_document_version_aliases_share_settings_without_changing_members(client):
    create_test_version(client, "2.11.1")
    url = "/api/admin/usp/versions/2.11.1"
    assert client.put(f"{url}/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    assert client.put("/api/admin/usp/versions/v2.11.1/documents", json={"document_ids": ["req-1"]}).status_code == 200
    assert client.get(f"{url}/documents").json()["document_ids"] == ["req-1"]
    assert client.get("/api/admin/usp/versions/V02.011.01/documents").json()["document_ids"] == ["req-1"]
    assert client.get(f"{url}/members").json()["items"][0]["user_id"] == "u1"
    with Session(client.engine) as session:
        settings = session.scalars(select(UspVersion)).all()
        assert [(item.version_id, item.document_ids, item.members_configured) for item in settings] == [("2.11.1", ["req-1"], True)]


@pytest.mark.parametrize("version_id", ["0.0.0", "v0.1.4", "1.1.3", "2.11.4", "1.1.8", "2.11.8"])
def test_calendar_boundary_versions_allow_zero_and_leap_years(client, version_id):
    create_test_version(client, version_id)
    response = client.put(f"/api/admin/usp/versions/{version_id}/members", json={"items": [{"role": "测试", "user_id": "u1"}]})
    assert response.status_code == 200
    assert response.json()["items"][0]["user_id"] == "u1"


@pytest.mark.parametrize("resource,payload", [("members", {"items": [{"role": "研发", "user_id": "u1"}]}), ("documents", {"document_ids": ["req-1"]})])
@pytest.mark.parametrize("version_id", ["release-1", "2.12.0", "-1.0.0", "2.-1.0", "2.11.-1", "v2.11", "2.11.1-extra", "２.１１.１"])
def test_invalid_version_writes_preserve_existing_configuration(client, resource, payload, version_id):
    create_test_version(client, "2.11.1")
    canonical_url = f"/api/admin/usp/versions/2.11.1/{resource}"
    saved = client.put(canonical_url, json=payload)
    assert saved.status_code == 200
    assert client.put(f"/api/admin/usp/versions/{version_id}/{resource}", json=payload).status_code == 422
    assert client.get(canonical_url).json() == saved.json()
    with Session(client.engine) as session:
        assert session.get(UspVersion, version_id) is None


def persist_historical_alias(client, version_id, document_ids, *, has_member=True):
    with Session(client.engine) as session:
        members = [{"role": "研发", "user_id": "u1", "updated_by": "old-editor"}] if has_member else []
        add_stored_version(session, version_id=version_id, members=members, document_ids=document_ids, members_configured=True, updated_by="old-editor")
        session.commit()


@pytest.mark.parametrize("version_id", ["v2.11.1", "02.011.01"])
def test_historical_alias_configuration_is_readable_and_preserved_on_member_save(client, version_id):
    persist_historical_alias(client, version_id, ["req-1"])
    url = "/api/admin/usp/versions/2.11.1"
    for alias in ("2.11.1", "v2.11.1", "V02.011.01"):
        assert [member["user_id"] for member in client.get(f"/api/admin/usp/versions/{alias}/members").json()["items"]] == ["u1"]
        assert client.get(f"/api/admin/usp/versions/{alias}/documents").json()["document_ids"] == ["req-1"]
    assert client.put(f"{url}/members", json={"items": [{"role": "测试", "user_id": "u2"}]}).status_code == 200
    assert client.get(f"{url}/members").json()["items"][0]["user_id"] == "u2"
    assert client.get(f"{url}/documents").json()["document_ids"] == ["req-1"]
    with Session(client.engine) as session:
        assert session.get(UspVersion, version_id).document_ids == ["req-1"]
        assert session.get(UspVersion, version_id).members[0]["updated_by"] == "old-editor"


@pytest.mark.parametrize("has_member", [True, False])
def test_document_save_preserves_historical_alias_members_and_clear_state(client, has_member):
    persist_historical_alias(client, "v2.11.1", ["req-1"], has_member=has_member)
    with Session(client.engine) as session:
        add_stored_version(session, version_id="release-1", members=[{"role": "测试", "user_id": "u2", "updated_by": "old-editor"}], members_configured=True, updated_by="old-editor")
        session.commit()
    url = "/api/admin/usp/versions/2.11.1"
    members_url = f"{url}/members?fallback_version_id=release-1"
    assert [member["user_id"] for member in client.get(members_url).json()["items"]] == (["u1"] if has_member else [])
    assert client.put(f"{url}/documents", json={"document_ids": ["req-2"]}).status_code == 200
    assert [member["user_id"] for member in client.get(members_url).json()["items"]] == (["u1"] if has_member else [])
    assert client.get(f"{url}/documents").json()["document_ids"] == ["req-2"]


def test_canonical_configuration_overrides_historical_aliases(client):
    persist_historical_alias(client, "v2.11.1", ["req-1"])
    persist_historical_alias(client, "2.11.1", [], has_member=False)
    url = "/api/admin/usp/versions/2.11.1"
    assert client.get(f"{url}/members?fallback_version_id=v2.11.1").json()["items"] == []
    assert client.get(f"{url}/documents").json()["document_ids"] == []


def test_conflicting_historical_aliases_fail_closed_and_allow_explicit_replacement(client):
    persist_historical_alias(client, "v2.11.1", ["req-1"])
    persist_historical_alias(client, "02.011.01", [], has_member=False)
    url = "/api/admin/usp/versions/2.11.1"
    assert client.get(f"{url}/members?fallback_version_id=release-1").status_code == 409
    assert client.get(f"{url}/documents").status_code == 409
    assert client.put(f"{url}/documents", json={"document_ids": ["req-2"]}).status_code == 200
    assert client.get(f"{url}/documents").json()["document_ids"] == ["req-2"]
    assert client.put(f"{url}/members", json={"items": []}).status_code == 200
    assert client.get(f"{url}/members").json()["items"] == []


def test_member_endpoints_require_authentication(client):
    client.app.dependency_overrides.pop(get_current_active_user_from_token)
    assert client.get("/api/admin/usp/member-options").status_code == 401
    assert client.get("/api/admin/usp/versions/release-1/members").status_code == 401
    assert client.put("/api/admin/usp/versions/2.11.0/members", json={"items": []}).status_code == 401


def test_managed_versions_start_empty_without_generated_calendar_entries(client):
    response = client.get("/api/admin/usp/versions")
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["current_version_id"] is None
    assert response.json()["can_edit"] is True
    assert response.json()["next_refresh_at"].endswith("09:00:00+08:00")


def test_scheduled_list_defaults_to_current_week_not_the_greatest_future_version(client, monkeypatch, tmp_path):
    from app.modules.admin.services import usp_version_schedule as schedule
    now = datetime(2026, 12, 9, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(schedule, "utcnow", lambda: now)
    with Session(client.engine) as session:
        schedule.sync_versions(session, now, tmp_path)
        session.commit()
        before = set(session.scalars(select(UspVersion.version_id)))
    response = client.get("/api/admin/usp/versions")
    assert response.status_code == 200
    assert response.json()["current_version_id"] == "2.11.0"
    assert response.json()["next_refresh_at"] == "2026-12-14T09:00:00+08:00"
    assert any(item["status"] == "计划中" for item in response.json()["items"])
    with Session(client.engine) as session:
        assert set(session.scalars(select(UspVersion.version_id))) == before


def test_knowledge_release_is_read_from_the_database(client, monkeypatch, tmp_path):
    from app.modules.admin.api import kb_browse
    folder = tmp_path / "team" / "USP" / "release_notes" / "版本历史"
    folder.mkdir(parents=True)
    path = folder / "2026-12-04 v2.11.1 功能与问题.md"
    path.write_text("磁盘上的历史文件", encoding="utf-8")
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    with Session(client.engine) as session:
        session.add(UspVersion(
            version_id="2.11.1", document_ids=[], updated_by="seed",
            version_meta={
                "release": {"path": path.relative_to(tmp_path).as_posix(), "date": "2026-12-04", "title": "版本说明"},
                "release_state": {"content": "# 知识库 Release\n\n真实知识库内容", "published_at": "2026-12-04T00:00:00Z"},
            },
        ))
        session.commit()
    response = client.get("/api/admin/usp/versions/2.11.1/release")
    assert response.status_code == 200
    assert "真实知识库内容" in response.json()["content"]
    assert response.json()["date"] == "2026-12-04"
    assert client.get("/api/admin/usp/versions/2.11.2/release").json()["content"] is None
    monkeypatch.setattr(kb_browse, "is_kb_viewer", lambda actor: False)
    assert client.get("/api/admin/usp/versions/2.11.1/release").status_code == 200
    assert client.get("/api/admin/kb/file", params={"path": path.relative_to(tmp_path).as_posix()}).status_code == 403


def test_release_metadata_cannot_read_arbitrary_knowledge_files(client, monkeypatch, tmp_path):
    from app.modules.admin.api import kb_browse
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    with Session(client.engine) as session:
        session.add(UspVersion(version_id="2.11.1", document_ids=[], updated_by="seed", version_meta={"release": {"path": "../private.md"}}))
        session.commit()
    assert client.get("/api/admin/usp/versions/2.11.1/release").status_code == 400


def test_manual_rename_preserves_schedule_release_and_suppresses_previous_number(client):
    meta = {"origin": "knowledge", "development_start": "2026-12-07T09:00:00+08:00", "release": {"path": "team/USP/release_notes/版本历史/2026-12-11 v2.11.2.md", "date": "2026-12-11"}}
    with Session(client.engine) as session:
        session.add(UspVersion(version_id="2.11.2", document_ids=["req-keep"], updated_by="seed", version_meta=meta))
        session.commit()
    response = client.patch("/api/admin/usp/versions/2.11.2", json={"version_id": "2.11.8"})
    assert response.status_code == 200
    with Session(client.engine) as session:
        row = session.get(UspVersion, "2.11.8")
        assert row.version_meta["origin"] == "manual"
        assert row.version_meta["development_start"] == meta["development_start"]
        assert row.version_meta["release"] == meta["release"]
        assert "2.11.2" in row.version_meta["previous_ids"]
        assert row.document_ids == ["req-keep"]


def test_manual_rename_can_replace_only_an_unconfigured_automatic_placeholder(client):
    with Session(client.engine) as session:
        session.add_all([
            UspVersion(version_id="2.11.1", document_ids=["req-keep"], updated_by="editor", version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00"}),
            UspVersion(version_id="2.11.3", document_ids=[], updated_by="seed", version_meta={"origin": "calendar", "development_start": "2026-12-21T09:00:00+08:00"}),
        ])
        session.commit()
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"})
    assert response.status_code == 200
    with Session(client.engine) as session:
        row = session.get(UspVersion, "2.11.3")
        assert row.document_ids == ["req-keep"]
        assert row.version_meta["development_start"] == "2026-12-07T09:00:00+08:00"


def test_automatic_placeholder_with_legacy_member_alias_cannot_be_replaced(client):
    with Session(client.engine) as session:
        add_stored_version(session, version_id="2.11.0", document_ids=[], updated_by="source", members=[{"role": "研发", "user_id": "u1", "updated_by": "source"}], members_configured=True)
        session.add(UspVersion(version_id="2.11.1", document_ids=[], updated_by="seed", version_meta={"origin": "calendar", "development_start": "2026-12-14T09:00:00+08:00"}))
        session.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES ('v2.11.1', '测试', 'u2', 'legacy-editor')"))
        session.commit()
    response = client.patch("/api/admin/usp/versions/2.11.0", json={"version_id": "2.11.1"})
    assert response.status_code == 409
    assert [member["user_id"] for member in client.get("/api/admin/usp/versions/2.11.1/members").json()["items"]] == ["u2"]
    assert [member["user_id"] for member in client.get("/api/admin/usp/versions/2.11.0/members").json()["items"]] == ["u1"]


@pytest.mark.parametrize("operation", ["create", "rename"])
@pytest.mark.parametrize("previous_id", ["2.11.0", "v02.011.00"])
def test_previous_number_owned_by_another_version_cannot_be_reused(client, operation, previous_id):
    with Session(client.engine) as session:
        session.add_all([
            UspVersion(version_id="2.11.8", document_ids=[], updated_by="editor", version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00", "previous_ids": [previous_id]}),
            UspVersion(version_id="2.11.1", document_ids=[], updated_by="seed", version_meta={"origin": "calendar", "development_start": "2026-12-14T09:00:00+08:00"}),
        ])
        session.commit()
    response = client.post("/api/admin/usp/versions", json={"version_id": "2.11.0"}) if operation == "create" else client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.0"})
    assert response.status_code == 409
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.0") is None
        assert session.get(UspVersion, "2.11.8").version_meta["previous_ids"] == [previous_id]


def test_manual_rename_can_restore_its_own_previous_number(client):
    release = {"version_id": "2.11.0", "path": "team/USP/release_notes/release.md", "date": "2026-12-11"}
    with Session(client.engine) as session:
        session.add(UspVersion(version_id="2.11.8", document_ids=["req-keep"], updated_by="editor", version_meta={"origin": "manual", "development_start": "2026-12-07T09:00:00+08:00", "previous_ids": ["v2.11.0"], "release": release}))
        session.commit()
    response = client.patch("/api/admin/usp/versions/2.11.8", json={"version_id": "2.11.0"})
    assert response.status_code == 200
    with Session(client.engine) as session:
        row = session.get(UspVersion, "2.11.0")
        assert row.document_ids == ["req-keep"]
        assert row.version_meta["release"] == release
        assert row.version_meta["previous_ids"] == ["2.11.8"]
        assert session.get(UspVersion, "2.11.8") is None


def test_managed_versions_include_configuration_and_deduplicate_aliases(client):
    with Session(client.engine) as session:
        session.add_all([
            UspVersion(version_id="v02.009.01", document_ids=["req-1"], updated_by="old"),
            UspVersion(version_id="2.9.1", document_ids=[], updated_by="old"),
            UspVersion(version_id="2.10.0", members=[{"role": "研发", "user_id": "u1", "updated_by": "old"}], updated_by="old"),
            UspVersion(version_id="release-1", members=[{"role": "测试", "user_id": "u2", "updated_by": "old"}], updated_by="old"),
        ])
        session.commit()
    response = client.get("/api/admin/usp/versions").json()
    assert [item["version_id"] for item in response["items"]] == ["2.10.0", "2.9.1"]
    assert response["current_version_id"] == "2.10.0"


def test_current_version_internal_endpoint_for_ai(client, monkeypatch):
    from app.core.config import settings
    from app.modules.admin.services import usp_version_schedule as schedule

    now = schedule.utcnow()
    slot = schedule.current_slot(now)
    future_slot = (slot + timedelta(days=7)).isoformat()
    release = {"version_id": "2.11.2", "date": "2026-12-18", "path": "team/USP/release_notes/v2.11.2.md", "title": "v2.11.2"}
    with Session(client.engine) as session:
        session.add_all([
            UspVersion(version_id="2.11.2", document_ids=[], updated_by="editor", version_meta={
                "origin": "manual", "development_start": slot.isoformat(), "release": release,
            }),
            UspVersion(version_id="2.11.3", document_ids=[], updated_by="editor", version_meta={
                "origin": "manual", "development_start": future_slot,
            }),
        ])
        session.commit()
    monkeypatch.setattr(settings, "HELPDESK_SYNC_API_KEY", "ai-test-key")
    monkeypatch.setattr(schedule, "utcnow", lambda: now)

    assert client.get("/api/admin/usp/current-version").status_code == 401
    assert client.get("/api/admin/usp/current-version", headers={"X-API-Key": "bad"}).status_code == 401
    response = client.get("/api/admin/usp/current-version", headers={"X-API-Key": "ai-test-key"})
    assert response.status_code == 200
    assert response.json() == {
        "current_version_id": "2.11.2",
        "status": "当前",
        "development_start": slot.isoformat(),
        "release": release,
        "planned_versions": [
            {"version_id": "2.11.3", "development_start": future_slot},
        ],
        "next_refresh_at": schedule.next_refresh(now).isoformat(),
    }


def test_create_managed_version_can_skip_numbers_and_records_actual_editor(client):
    for version in ["2.11.1", "v02.011.03"]:
        assert client.post("/api/admin/usp/versions", json={"version_id": version}).status_code == 200
    versions = client.get("/api/admin/usp/versions").json()
    assert [item["version_id"] for item in versions["items"]] == ["2.11.3", "2.11.1"]
    assert versions["current_version_id"] == "2.11.3"
    with Session(client.engine) as session:
        settings = session.get(UspVersion, "2.11.3")
        assert settings.updated_by == "editor"
        assert settings.document_ids == []
        assert settings.members_configured is False


@pytest.mark.parametrize("version", ["release-1", "2.12.0", "", "-1.0.0"])
def test_managed_version_rejects_invalid_numbers(client, version):
    assert client.post("/api/admin/usp/versions", json={"version_id": version}).status_code == 422


def test_create_rejects_existing_historical_alias_without_overwriting(client):
    persist_historical_alias(client, "v2.11.1", ["req-1"], has_member=True)
    assert client.post("/api/admin/usp/versions", json={"version_id": "02.011.01"}).status_code == 409
    assert client.get("/api/admin/usp/versions/2.11.1/documents").json()["document_ids"] == ["req-1"]


def test_rename_version_moves_configuration_and_removes_source_aliases(client):
    persist_historical_alias(client, "v2.11.1", ["req-1"], has_member=True)
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "v02.011.03"})
    assert response.status_code == 200
    assert response.json()["version_id"] == "2.11.3"
    assert [item["version_id"] for item in response.json()["items"]] == ["2.11.3"]
    assert client.get("/api/admin/usp/versions/2.11.3/documents").json()["document_ids"] == ["req-1"]
    assert client.get("/api/admin/usp/versions/2.11.3/members").json()["items"][0]["user_id"] == "u1"
    with Session(client.engine) as session:
        assert session.get(UspVersion, "v2.11.1") is None
        assert session.get(UspVersion, "2.11.1") is None
        version = session.get(UspVersion, "2.11.3")
        assert version.updated_by == "editor"
        assert version.members == [{"role": "研发", "user_id": "u1", "updated_by": "editor"}]


@pytest.mark.parametrize("has_member", [True, False])
def test_rename_preserves_member_clear_or_migrates_legacy_release_fallback(client, has_member):
    create_test_version(client, "2.11.1")
    client.put("/api/admin/usp/versions/2.11.1/documents", json={"document_ids": ["req-1"]})
    with Session(client.engine) as session:
        add_stored_version(session, version_id="release-1", members=[{"role": "测试", "user_id": "u2", "updated_by": "old"}], members_configured=True, updated_by="old")
        session.commit()
    if not has_member:
        client.put("/api/admin/usp/versions/2.11.1/members", json={"items": []})
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3", "fallback_version_id": "release-1"})
    assert response.status_code == 200
    members = client.get("/api/admin/usp/versions/2.11.3/members?fallback_version_id=release-1").json()["items"]
    assert [member["user_id"] for member in members] == (["u2"] if has_member else [])


def test_rename_rejects_destination_alias_and_keeps_both_configurations(client):
    persist_historical_alias(client, "2.11.1", ["req-1"], has_member=True)
    persist_historical_alias(client, "v2.11.3", ["req-2"], has_member=False)
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 409
    assert client.get("/api/admin/usp/versions/2.11.1/documents").json()["document_ids"] == ["req-1"]
    assert client.get("/api/admin/usp/versions/2.11.3/documents").json()["document_ids"] == ["req-2"]


def test_rename_missing_or_unchanged_version_does_not_change_data(client):
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 404
    client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"})
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "v02.011.01"}).status_code == 400


def test_quick_ticket_reference_data_is_readable_outside_the_institute(client):
    """生产 1211 回归：非研究院账号在「我要摇人」快速提单时版本面板/指派人 403。"""
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET department_id='other-dept' WHERE id='editor'"))
    client.actor["permissions"] = []
    assert client.get("/api/admin/usp/versions").status_code == 200
    assert client.get("/api/admin/usp/versions").json()["can_edit"] is False
    assert {row["id"] for row in client.get("/api/admin/usp/member-options").json()["items"]} == {"u1", "u2", "anchor"}
    # 编辑类接口仍按 USP 产品权限拦截。
    assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 403
    assert client.get("/api/admin/usp/release-work-orders").status_code == 403


def test_version_management_requires_login_and_existing_edit_permission(client):
    client.actor["permissions"] = []
    assert client.get("/api/admin/usp/versions").json()["can_edit"] is False
    assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 403
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 403
    client.app.dependency_overrides.pop(get_current_active_user_from_token)
    assert client.get("/api/admin/usp/versions").status_code == 401
    assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 401
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 401


def test_members_and_documents_share_one_row_without_overwriting_each_other(client):
    create_test_version(client, "2.11.1")
    url = "/api/admin/usp/versions/2.11.1"
    assert client.put(f"{url}/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("INSERT INTO users (id,username,status,company_id,department_id) VALUES ('document-editor','document-editor','active','company-a',:dept)"), {"dept": DEPARTMENT_ID})
    client.actor["id"] = "document-editor"
    assert client.put(f"{url}/documents", json={"document_ids": ["req-1"]}).status_code == 200
    with Session(client.engine) as session:
        versions = session.scalars(select(UspVersion)).all()
        assert len(versions) == 1
        assert versions[0].members == [{"role": "研发", "user_id": "u1", "updated_by": "editor", "default_for": []}]
        assert versions[0].document_ids == ["req-1"]
        assert versions[0].updated_by == "document-editor"


def test_rename_rolls_back_when_alias_configuration_conflicts(client):
    persist_historical_alias(client, "v2.11.1", ["req-1"], has_member=True)
    persist_historical_alias(client, "02.011.01", ["req-2"], has_member=False)
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 409
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.3") is None
        assert session.get(UspVersion, "v2.11.1").document_ids == ["req-1"]
        assert session.get(UspVersion, "02.011.01").document_ids == ["req-2"]


def test_rename_unconfigured_version_does_not_turn_it_into_an_explicit_clear(client):
    assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 200
    with Session(client.engine) as session:
        add_stored_version(session, version_id="release-1", members=[{"role": "研发", "user_id": "u1", "updated_by": "old"}], members_configured=True, updated_by="old")
        session.commit()
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 200
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.3").members_configured is False
    response = client.get("/api/admin/usp/versions/2.11.3/members?fallback_version_id=release-1")
    assert [member["user_id"] for member in response.json()["items"]] == ["u1"]


@pytest.mark.parametrize("resource,payload", [("members", {"items": []}), ("documents", {"document_ids": ["req-late"]})])
def test_late_configuration_save_cannot_recreate_renamed_version(client, resource, payload):
    assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 200
    assert client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"}).status_code == 200
    response = client.put(f"/api/admin/usp/versions/2.11.1/{resource}", json=payload)
    assert response.status_code == 404
    assert [item["version_id"] for item in client.get("/api/admin/usp/versions").json()["items"]] == ["2.11.3"]


def test_member_configuration_uses_existing_settings_and_keeps_rollback_rows(client):
    create_test_version(client, "2.11.1")
    url = "/api/admin/usp/versions/2.11.1"
    assert client.put(f"{url}/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    assert client.put(f"{url}/documents", json={"document_ids": ["req-1"]}).status_code == 200
    with Session(client.engine) as session:
        settings = session.get(UspVersion, "2.11.1")
        assert settings.members == [{"role": "研发", "user_id": "u1", "updated_by": "editor", "default_for": []}]
        assert settings.document_ids == ["req-1"]
        assert session.execute(text("SELECT role, user_id, updated_by FROM usp_version_members WHERE version_id = '2.11.1'")).all() == [("研发", "u1", "editor")]
    assert "usp_versions" not in inspect(client.engine).get_table_names()


def test_old_member_only_version_is_readable_and_consolidated_without_bulk_migration(client):
    with client.engine.begin() as connection:
        connection.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES ('2.11.1', '研发', 'u1', 'old-editor')"))
        connection.execute(text("INSERT INTO usp_version_settings (version_id, document_ids, members_configured, updated_by, members) VALUES ('v2.11.1', '[\"req-keep\"]', 1, 'doc-editor', NULL)"))
    assert [item["version_id"] for item in client.get("/api/admin/usp/versions").json()["items"]] == ["2.11.1"]
    url = "/api/admin/usp/versions/2.11.1"
    assert [member["user_id"] for member in client.get(f"{url}/members").json()["items"]] == ["u1"]
    assert client.get(f"{url}/documents").json()["document_ids"] == ["req-keep"]
    with client.engine.connect() as connection:
        assert connection.execute(text("SELECT members FROM usp_version_settings WHERE version_id = 'v2.11.1'")).scalar_one() is None
        assert connection.execute(text("SELECT COUNT(*) FROM usp_version_settings")).scalar_one() == 1
    assert client.put(f"{url}/members", json={"items": [{"role": "测试", "user_id": "u2"}]}).status_code == 200
    with Session(client.engine) as session:
        settings = session.get(UspVersion, "2.11.1")
        assert settings.document_ids == ["req-keep"]
        assert settings.members == [{"role": "测试", "user_id": "u2", "updated_by": "editor", "default_for": []}]


@pytest.mark.parametrize("clear", [False, True])
def test_old_writer_changes_after_code_rollback_do_not_resurrect_stale_json(client, clear):
    create_test_version(client, "2.11.1")
    url = "/api/admin/usp/versions/2.11.1"
    assert client.put(f"{url}/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("DELETE FROM usp_version_members WHERE version_id = '2.11.1'"))
        if not clear:
            connection.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES ('2.11.1', '测试', 'u2', 'rollback-editor')"))
        connection.execute(text("UPDATE usp_version_settings SET members_configured = 1, updated_by = 'rollback-editor' WHERE version_id = '2.11.1'"))
    assert [member["user_id"] for member in client.get(f"{url}/members?fallback_version_id=release-1").json()["items"]] == ([] if clear else ["u2"])
    assert client.put(f"{url}/documents", json={"document_ids": ["req-new"]}).status_code == 200
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.1").members == ([] if clear else [{"role": "测试", "user_id": "u2", "updated_by": "rollback-editor", "default_for": []}])


def test_rename_member_only_version_moves_settings_and_compatibility_rows_together(client):
    with client.engine.begin() as connection:
        connection.execute(text("INSERT INTO usp_version_members (version_id, role, user_id, updated_by) VALUES ('2.11.1', '研发', 'u1', 'old-editor')"))
        connection.execute(text("INSERT INTO usp_version_settings (version_id, document_ids, members_configured, updated_by, members) VALUES ('v2.11.1', '[\"req-keep\"]', 1, 'doc-editor', NULL)"))
    response = client.patch("/api/admin/usp/versions/2.11.1", json={"version_id": "2.11.3"})
    assert response.status_code == 200
    assert [item["version_id"] for item in response.json()["items"]] == ["2.11.3"]
    with Session(client.engine) as session:
        settings = session.get(UspVersion, "2.11.3")
        assert settings.document_ids == ["req-keep"]
        assert settings.members == [{"role": "研发", "user_id": "u1", "updated_by": "editor"}]
        assert session.execute(text("SELECT version_id, user_id FROM usp_version_members")).all() == [("2.11.3", "u1")]
        assert session.execute(text("SELECT version_id FROM usp_version_settings")).scalars().all() == ["2.11.3"]


def test_compatibility_write_failure_rolls_back_members_and_settings(client):
    create_test_version(client, "2.11.1")
    url = "/api/admin/usp/versions/2.11.1/members"
    assert client.put(url, json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("CREATE TRIGGER reject_compatibility_write BEFORE INSERT ON usp_version_members BEGIN SELECT RAISE(ABORT, 'compatibility write failed'); END"))
    assert client.put(url, json={"items": [{"role": "测试", "user_id": "u2"}]}).status_code == 409
    with Session(client.engine) as session:
        assert session.get(UspVersion, "2.11.1").members == [{"role": "研发", "user_id": "u1", "updated_by": "editor", "default_for": []}]
        assert session.execute(text("SELECT user_id FROM usp_version_members")).scalars().all() == ["u1"]
