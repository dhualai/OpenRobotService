import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.tests.test_usp_version_members import client
from app.models.ors_version import OrsVersion
from app.models.usp_version import UspVersion, UspVersionMember
from app.modules.tasks.usp_participant_sync import fetch_default_participants


@pytest.fixture
def development_client(client):
    OrsVersion.__table__.create(client.engine)
    return client


@pytest.mark.parametrize("product", ["usp", "ors"])
@pytest.mark.parametrize("specialty", ["前端", "后端", "算法", "数据"])
def test_development_specialties_are_saved_and_read_per_product(development_client, product, specialty):
    base = f"/api/admin/{product}/versions"
    assert development_client.post(base, json={"version_id": "2.11.0"}).status_code == 200
    other_product = "ors" if product == "usp" else "usp"
    other_base = f"/api/admin/{other_product}/versions"
    assert development_client.post(other_base, json={"version_id": "2.11.0"}).status_code == 200
    url = f"{base}/2.11.0/members"
    payload = {"items": [{"role": specialty, "user_id": "u1"}]}
    saved = development_client.put(url, json=payload)
    assert saved.status_code == 200
    assert [(member["role"], member["name"]) for member in saved.json()["items"]] == [(specialty, "张工")]
    assert development_client.get(url).json()["items"] == saved.json()["items"]
    assert development_client.get(f"{other_base}/2.11.0/members").json()["items"] == []
    assert development_client.put(url, json={"items": []}).status_code == 200
    assert development_client.get(url).json()["items"] == []


@pytest.mark.parametrize("specialty", ["前端", "后端", "算法", "数据"])
def test_development_specialty_defaults_join_task_developers(development_client, specialty):
    base = "/api/admin/usp/versions"
    assert development_client.post(base, json={"version_id": "2.11.0"}).status_code == 200
    payload = {"items": [{"role": specialty, "user_id": "u1", "default_for": ["requirement"]}]}
    saved = development_client.put(f"{base}/2.11.0/members", json=payload)
    assert saved.status_code == 200
    assert saved.json()["items"][0]["default_for"] == ["requirement"]
    with Session(development_client.engine) as session:
        assert fetch_default_participants(session, "requirement", "2.11.0")["开发"] == ["alice"]
        assert fetch_default_participants(session, "fix", "2.11.0")["开发"] == []
        stored = session.scalars(select(UspVersionMember).where(UspVersionMember.version_id == "2.11.0")).one()
        assert stored.role == specialty
        assert stored.default_for == ["requirement"]
        assert session.get(UspVersion, "2.11.0").members[0]["role"] == specialty


def test_development_specialties_deduplicate_the_same_task_developer(development_client):
    with Session(development_client.engine) as session:
        session.add_all([
            UspVersionMember(version_id="2.11.0", role=specialty, user_id="u1", updated_by="editor", default_for=["fix"])
            for specialty in ["前端", "后端", "算法", "数据"]
        ])
        session.commit()
        assert fetch_default_participants(session, "fix", "2.11.0")["开发"] == ["alice"]


def test_default_participants_recheck_membership_without_deleting_configuration(development_client):
    with Session(development_client.engine) as session:
        session.add(UspVersionMember(version_id="2.11.0", role="后端", user_id="u1", updated_by="editor", default_for=["fix"]))
        session.commit()
        assert fetch_default_participants(session, "fix", "2.11.0")["开发"] == ["alice"]
        session.execute(text("UPDATE users SET department_id='migrated' WHERE id='anchor'"))
        session.commit()
        assert fetch_default_participants(session, "fix", "2.11.0")["开发"] == []
        assert session.get(UspVersionMember, ("2.11.0", "后端", "u1")) is not None
