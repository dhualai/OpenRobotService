from datetime import datetime, timezone

import pytest
from sqlalchemy import BigInteger, Integer, MetaData, select, text
from sqlalchemy.orm import Session

from backend.tests.test_usp_version_members import client, create_test_version
from app.core.db import get_db
from app.models.usp_version import UspVersion
from app.models.ors_version import OrsVersion
from app.models.notification import NotificationOutbox
from app.models.task import ArchiveReport, Task, TaskOperationLog, TaskRelation, TaskStep, TaskType
from app.modules.admin.api import kb_browse
from app.modules.admin.services import usp_version_schedule


BASE = "/api/admin/ors"


@pytest.fixture(autouse=True)
def production_sessions(client):
    OrsVersion.__table__.create(client.engine)
    metadata = MetaData()
    for model in (Task, TaskRelation, TaskStep, TaskOperationLog, NotificationOutbox, ArchiveReport):
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if isinstance(column.type, BigInteger):
                column.type = Integer()
    metadata.create_all(client.engine)
    def database():
        with Session(client.engine, autoflush=False) as session:
            yield session

    client.app.dependency_overrides[get_db] = database


def create_version(client, version_id="1.0.0"):
    response = client.post(BASE + "/versions", json={"version_id": version_id})
    assert response.status_code == 200, response.text
    return response.json()


def test_manual_versions_and_current_version_are_not_calendar_driven(client):
    initial = client.get(BASE + "/versions")
    assert initial.status_code == 200
    assert initial.json()["items"] == []
    assert initial.json()["current_version_id"] is None
    first = create_version(client, "2026.12-rc1")
    assert first["current_version_id"] == "2026.12-rc1"
    second = create_version(client, "2027.03")
    assert second["current_version_id"] == "2026.12-rc1"
    assert "next_refresh_at" not in second
    switched = client.put(BASE + "/versions/2027.03/current")
    assert switched.status_code == 200
    assert switched.json()["current_version_id"] == "2027.03"
    assert client.put(BASE + "/versions/missing/current").status_code == 404
    assert client.get(BASE + "/versions").json()["current_version_id"] == "2027.03"


def test_ors_version_ticket_can_be_sent_manually_and_is_idempotent(client):
    create_version(client, "1.1.0")
    with Session(client.engine) as session:
        session.add(TaskStep(id=101, task_type=TaskType.RELEASE, step_name="版本规划", sequence=0))
        session.commit()
    assert client.put(BASE + "/versions/1.1.0/members", json={"items": [{"role": "产品经理", "user_id": "u1"}]}).status_code == 200

    state = client.get(BASE + "/versions/1.1.0/release-task")
    assert state.status_code == 200, state.text
    assert state.json()["can_generate"] is True
    assert state.json()["product_manager"]["name"] == "张工"

    created = client.post(BASE + "/versions/1.1.0/release-task", json={"step_id": "101"})
    assert created.status_code == 200, created.text
    task = created.json()["task"]
    assert task["title"] == "ORS 版本单 · 1.1.0"
    assert task["step_name"] == "版本规划"

    repeated = client.post(BASE + "/versions/1.1.0/release-task", json={"step_id": "101"})
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["task"]["id"] == task["id"]
    with Session(client.engine) as session:
        rows = list(session.query(Task).all())
        assert len(rows) == 1
        assert rows[0].task_type == TaskType.RELEASE
        assert rows[0].metadata_info["trigger"] == "ors_manual"


def test_ors_manual_release_rechecks_the_manager_after_department_migration(client):
    create_version(client)
    base = BASE + "/versions/1.0.0"
    assert client.put(base + "/members", json={"items": [{"role": "产品经理", "user_id": "u1"}]}).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET department_id='migrated' WHERE id IN ('anchor','u2')"))
        connection.execute(text("UPDATE users SET usp_product_visible=1 WHERE id='editor'"))
    assert client.get(base + "/release-task").json()["can_generate"] is False
    assert client.post(base + "/release-task").status_code == 409
    assert client.put(base + "/members", json={"items": [{"role": "产品经理", "user_id": "u2"}]}).status_code == 200
    assert client.post(base + "/release-task").status_code == 200


def test_ors_and_usp_same_version_are_isolated_and_scheduler_preserves_ors(client, tmp_path):
    create_version(client, "2.11.0")
    create_test_version(client)
    assert client.put(BASE + "/versions/2.11.0/documents", json={"document_ids": ["ors-req"]}).status_code == 200
    assert client.get("/api/admin/usp/versions/2.11.0/documents").json()["document_ids"] == []
    with Session(client.engine) as session:
        row = session.get(OrsVersion, "ors:2.11.0")
        before = dict(row.version_meta)
        usp_version_schedule.sync_versions(session, datetime(2027, 1, 18, 4, tzinfo=timezone.utc), tmp_path)
        session.commit()
        assert session.get(OrsVersion, "ors:2.11.0").version_meta == before
        listing = usp_version_schedule.version_listing(session, datetime(2027, 1, 18, 4, tzinfo=timezone.utc))
        assert all(not item["version_id"].startswith("ors:") for item in listing["items"])
        assert not [row.version_id for row in session.scalars(select(UspVersion)) if row.version_id.startswith("ors:")]
        assert [row.version_id for row in session.scalars(select(OrsVersion))] == ["ors:2.11.0"]


def test_manual_rename_preserves_members_documents_and_current(client):
    create_version(client)
    url = BASE + "/versions/1.0.0"
    assert client.put(url + "/documents", json={"document_ids": ["req-1"]}).status_code == 200
    assert client.put(url + "/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    renamed = client.patch(url, json={"version_id": "3.0-beta"})
    assert renamed.status_code == 200
    assert renamed.json()["current_version_id"] == "3.0-beta"
    target = BASE + "/versions/3.0-beta"
    assert client.get(target + "/documents").json()["document_ids"] == ["req-1"]
    assert client.get(target + "/members").json()["items"][0]["user_id"] == "u1"
    assert client.put(url + "/documents", json={"document_ids": []}).status_code == 404
    assert client.post(BASE + "/versions", json={"version_id": "1.0.0"}).status_code == 409
    assert client.patch(target, json={"version_id": "1.0.0"}).status_code == 200
    assert client.get(url + "/members").json()["items"][0]["user_id"] == "u1"


def test_duplicate_versions_and_aliases_cannot_overwrite_other_versions(client):
    create_version(client)
    assert client.post(BASE + "/versions", json={"version_id": "1.0.0"}).status_code == 409
    create_version(client, "3.0")
    assert client.patch(BASE + "/versions/1.0.0", json={"version_id": "3.0"}).status_code == 409
    assert client.patch(BASE + "/versions/3.0", json={"version_id": "5.0"}).status_code == 200
    assert client.patch(BASE + "/versions/1.0.0", json={"version_id": "3.0"}).status_code == 409
    assert client.get(BASE + "/versions").json()["current_version_id"] == "1.0.0"


def test_version_identity_and_old_aliases_are_case_insensitive(client):
    create_version(client, "RC1")
    assert client.post(BASE + "/versions", json={"version_id": "rc1"}).status_code == 409
    assert client.patch(BASE + "/versions/rc1", json={"version_id": "RC2"}).status_code == 200
    assert client.post(BASE + "/versions", json={"version_id": "rc1"}).status_code == 409
    create_version(client, "another")
    assert client.patch(BASE + "/versions/another", json={"version_id": "rc1"}).status_code == 409
    assert client.put(BASE + "/versions/rc2/current").json()["version_id"] == "RC2"
    assert client.patch(BASE + "/versions/rc2", json={"version_id": "rc1"}).status_code == 200
    assert client.post(BASE + "/versions", json={"version_id": "rc2"}).status_code == 409


@pytest.mark.parametrize("filename", ["2026-11-01 vRC1 Release.md", "RC1.md", "old.md"])
def test_existing_ors_release_is_imported_without_calendar_generation(client, monkeypatch, tmp_path, filename):
    folder = tmp_path / "team/ORS/release_notes/版本历史"
    folder.mkdir(parents=True)
    path = folder / filename
    path.write_text("# 2026-11-01 vRC1 Release\n已有正文", encoding="utf-8", newline="\n")
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_version(client, "RC1")
    url = BASE + "/versions/RC1/release"
    initial = client.get(url)
    assert initial.status_code == 200
    assert initial.json()["content"] == "# 2026-11-01 vRC1 Release\n已有正文"
    assert initial.json()["path"] == path.relative_to(tmp_path).as_posix()
    saved = client.put(url, json={"content": "人工更新", "tip": "提示", "revision": initial.json()["revision"]})
    assert saved.status_code == 200
    assert path.read_text(encoding="utf-8") == "人工更新"
    assert len(list(folder.glob("*.md"))) == 1
    assert len(client.get(BASE + "/versions").json()["items"]) == 1
    history = client.get(url + "/history").json()["items"]
    assert [item["source"] for item in history] == ["ors", "knowledge_base_import"]


def test_duplicate_existing_ors_release_requires_manual_resolution(client, monkeypatch, tmp_path):
    folder = tmp_path / "team/ORS/release_notes/版本历史"
    folder.mkdir(parents=True)
    for day in ("2026-10-01", "2026-11-01"):
        (folder / f"{day} vRC1 Release.md").write_text("历史正文", encoding="utf-8")
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_version(client, "RC1")
    assert client.get(BASE + "/versions/RC1/release").status_code == 409
    assert len(list(folder.glob("*.md"))) == 2


def test_rename_before_first_view_preserves_existing_knowledge_release(client, monkeypatch, tmp_path):
    folder = tmp_path / "team/ORS/release_notes/版本历史"
    folder.mkdir(parents=True)
    existing = folder / "2026-11-01 vRC1 Release.md"
    existing.write_text("原版本正文", encoding="utf-8")
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_version(client, "RC1")
    assert client.patch(BASE + "/versions/RC1", json={"version_id": "RC2"}).status_code == 200
    response = client.get(BASE + "/versions/RC2/release")
    assert response.status_code == 200
    assert response.json()["content"] == "原版本正文"
    assert response.json()["path"] == existing.relative_to(tmp_path).as_posix()


@pytest.mark.parametrize("version_id", ["../x", "ors:1.0", "a\\b", "a b", "a\n", "a" * 97])
def test_manual_version_validation(client, version_id):
    assert client.post(BASE + "/versions", json={"version_id": version_id}).status_code == 422


def test_visibility_and_department_restrictions_match_usp(client):
    create_version(client)
    options = client.get(BASE + "/member-options").json()["items"]
    assert {item["id"] for item in options} == {"u1", "u2", "editor", "anchor"}
    url = BASE + "/versions/1.0.0/members"
    assert client.put(url, json={"items": [{"role": "研发", "user_id": "u3"}]}).status_code == 400
    assert client.put(url, json={"items": [{"role": "研发", "user_id": "u4"}]}).status_code == 400
    client.actor["permissions"] = []
    assert client.get(BASE + "/versions").json()["can_edit"] is False
    assert client.post(BASE + "/versions", json={"version_id": "9"}).status_code == 403
    assert client.put(BASE + "/versions/1.0.0/current").status_code == 403
    assert client.put(url, json={"items": []}).status_code == 403
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET status='inactive' WHERE id='editor'"))
    assert client.get(BASE + "/versions").status_code == 403


@pytest.mark.parametrize("prefix", ["ors:", "ORS:", "Ors:"])
def test_usp_cannot_read_ors_by_key_or_fallback(client, prefix):
    create_version(client)
    create_test_version(client)
    assert client.put(BASE + "/versions/1.0.0/members", json={"items": [{"role": "研发", "user_id": "u1"}]}).status_code == 200
    for resource in ("members", "documents", "release", "release/history"):
        assert client.get(f"/api/admin/usp/versions/{prefix}1.0.0/" + resource).status_code in {404, 422}
    assert client.get("/api/admin/usp/versions/2.11.0/members", params={"fallback_version_id": prefix + "1.0.0"}).status_code in {404, 422}


def test_release_sync_history_and_cross_product_path_rejection(client, monkeypatch, tmp_path):
    for product in ("USP", "ORS"):
        (tmp_path / f"team/{product}/release_notes/版本历史").mkdir(parents=True)
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_version(client, "release-7")
    url = BASE + "/versions/release-7/release"
    initial = client.get(url).json()
    saved = client.put(url, json={"content": "# ORS 更新", "tip": "ORS 提示", "revision": initial["revision"]})
    assert saved.status_code == 200, saved.text
    release = saved.json()
    assert release["version_id"] == "release-7"
    assert "/ORS/" in release["path"]
    kb_url = BASE + "/knowledge-release"
    assert client.get(kb_url, params={"path": release["path"]}).json()["content"] == "# ORS 更新"
    changed = client.put(kb_url, json={"path": release["path"], "content": "知识库更新", "revision": release["revision"]})
    assert changed.status_code == 200
    assert client.get(url).json()["tip"] == "ORS 提示"
    assert client.get(url).json()["content"] == "知识库更新"
    assert client.put(url, json={"content": "过期正文", "tip": "过期提示", "revision": release["revision"]}).status_code == 409
    assert client.get(url).json()["content"] == "知识库更新"
    assert client.get("/api/admin/usp/knowledge-release", params={"path": release["path"]}).json() is None
    assert client.put("/api/admin/usp/knowledge-release", json={"path": release["path"], "content": "bad", "revision": changed.json()["revision"]}).status_code == 404
    renamed = client.patch(BASE + "/versions/release-7", json={"version_id": "release-9"})
    assert renamed.status_code == 200
    history = client.get(BASE + "/versions/release-9/release/history").json()["items"]
    assert [item["source"] for item in history] == ["knowledge_base", "ors"]
    assert {item["updated_by"] for item in history} == {"editor"}
    assert client.get(kb_url, params={"path": release["path"]}).json()["version_id"] == "release-9"
    with Session(client.engine) as session:
        row = session.get(OrsVersion, "ors:release-9")
        row.version_meta = {**row.version_meta, "release": {"path": "team/USP/release_notes/版本历史/secret.md"}}
        session.commit()
    assert client.get(BASE + "/versions/release-9/release").status_code == 400


def test_ai_draft_uses_ors_context_and_does_not_publish(client, monkeypatch):
    from app.modules.admin.services import usp_release_ai

    create_version(client, "release-7")

    async def generate(db, actor, version_id, task_ids, *, product="usp"):
        assert version_id == "release-7"
        assert product == "ors"
        assert task_ids == ["1443"]
        return {"content": "ORS 草稿", "task_ids": task_ids}

    monkeypatch.setattr(usp_release_ai, "generate_release_draft", generate)
    result = client.post(BASE + "/versions/release-7/release-draft", json={"task_ids": ["1443"]})
    assert result.status_code == 200
    assert result.json()["content"] == "ORS 草稿"
    assert client.get(BASE + "/versions/release-7/release").json()["content"] is None
