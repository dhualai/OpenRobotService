import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.db import get_db
from app.models.usp_version import UspVersionMember
from app.modules.admin import admin_router
from app.modules.admin.api.auth import get_current_active_user_from_token


DEPARTMENT_ID = "34555bff-3321-4628-9a21-31d3beb5a0d0"


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), name VARCHAR(128), status VARCHAR(32), department_id VARCHAR(64))"))
        UspVersionMember.__table__.create(connection)
        connection.execute(text("INSERT INTO users VALUES ('u1','alice','张工','active',:dept),('u2','bob','李工','active',:dept),('u3','other','其他部门','active','other-dept'),('u4','inactive','停用人员','inactive',:dept)"), {"dept": DEPARTMENT_ID})
    application = FastAPI()
    application.include_router(admin_router, prefix="/api")
    actor = {"id": "editor", "username": "editor", "permissions": ["frontend:kb:write"]}
    application.dependency_overrides[get_current_active_user_from_token] = lambda: actor

    def database():
        with Session(engine) as session:
            yield session

    application.dependency_overrides[get_db] = database
    with TestClient(application) as test_client:
        test_client.actor = actor
        yield test_client
    engine.dispose()


def test_options_only_expose_active_institute_users(client):
    response = client.get("/api/admin/usp/member-options")
    assert response.status_code == 200
    data = response.json()
    assert data["department_id"] == DEPARTMENT_ID
    assert {row["id"] for row in data["items"]} == {"u1", "u2"}
    assert all(set(row) == {"id", "username", "name"} for row in data["items"])


def test_members_are_persisted_per_version_and_can_be_cleared(client):
    url = "/api/admin/usp/versions/release-1/members"
    assert client.get(url).json() == {"items": [], "can_edit": True}
    payload = {"items": [{"role": "负责人", "user_id": "u1"}, {"role": "研发", "user_id": "u2"}]}
    saved = client.put(url, json=payload)
    assert saved.status_code == 200
    assert {(row["role"], row["name"]) for row in saved.json()["items"]} == {("负责人", "张工"), ("研发", "李工")}
    assert client.get(url).json()["items"] == saved.json()["items"]
    assert client.get("/api/admin/usp/versions/release-2/members").json()["items"] == []
    assert client.put(url, json={"items": []}).status_code == 200
    assert client.get(url).json()["items"] == []


@pytest.mark.parametrize("user_id", ["u3", "u4", "missing"])
def test_invalid_member_does_not_erase_previous_configuration(client, user_id):
    url = "/api/admin/usp/versions/release-1/members"
    assert client.put(url, json={"items": [{"role": "测试", "user_id": "u1"}]}).status_code == 200
    response = client.put(url, json={"items": [{"role": "研发", "user_id": user_id}]})
    assert response.status_code == 400
    assert client.get(url).json()["items"][0]["user_id"] == "u1"


def test_read_only_user_cannot_write_even_when_selecting_valid_users(client):
    client.actor["permissions"] = []
    url = "/api/admin/usp/versions/release-1/members"
    assert client.get(url).json() == {"items": [], "can_edit": False}
    assert client.put(url, json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 403


@pytest.mark.parametrize("permission", ["admin", "*", "frontend:kb:admin", "frontend:kb:*"])
def test_existing_kb_management_permissions_allow_editing(client, permission):
    client.actor["permissions"] = [permission]
    response = client.put("/api/admin/usp/versions/release-1/members", json={"items": []})
    assert response.status_code == 200


@pytest.mark.parametrize("items", [[{"role": "访客", "user_id": "u1"}], [{"role": "研发", "user_id": "u1", "name": "伪造姓名"}]])
def test_invalid_role_and_client_supplied_identity_are_rejected(client, items):
    assert client.put("/api/admin/usp/versions/release-1/members", json={"items": items}).status_code == 422


def test_duplicate_bindings_are_rejected(client):
    member = {"role": "研发", "user_id": "u1"}
    assert client.put("/api/admin/usp/versions/release-1/members", json={"items": [member, member]}).status_code == 400


def test_member_endpoints_require_authentication(client):
    client.app.dependency_overrides.pop(get_current_active_user_from_token)
    assert client.get("/api/admin/usp/member-options").status_code == 401
    assert client.get("/api/admin/usp/versions/release-1/members").status_code == 401
    assert client.put("/api/admin/usp/versions/release-1/members", json={"items": []}).status_code == 401
