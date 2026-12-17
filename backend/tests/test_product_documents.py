from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.tests.test_usp_version_members import client
from app.core.db import get_db
from app.models.ors_version import OrsVersion
from app.models.usp_version import UspVersion


@pytest.fixture(autouse=True)
def versions(client):
    with client.engine.begin() as connection:
        connection.execute(text("ALTER TABLE usp_version_members ADD COLUMN default_for JSON"))
    OrsVersion.__table__.create(client.engine)

    def database():
        with Session(client.engine, autoflush=False) as session:
            yield session

    client.app.dependency_overrides[get_db] = database
    for product in ("usp", "ors"):
        assert client.post(f"/api/admin/{product}/versions", json={"version_id": "2.11.0"}).status_code == 200


def endpoint(product="usp", version="2.11.0"):
    return f"/api/admin/{product}/versions/{version}/managed-documents"


def body(kind="technical", **values):
    return {"kind": kind, "title": "技术讨论纪要", "content": "# 原始方案\n人工维护内容", **values}


@pytest.mark.parametrize("product", ["usp", "ors"])
@pytest.mark.parametrize("kind", ["technical", "test", "bug"])
def test_create_edit_list_and_conflict_preserve_current_document(client, product, kind):
    base = endpoint(product)
    response = client.post(base, json=body(kind))
    assert response.status_code == 200, response.text
    document = response.json()
    assert document["kind"] == ("test" if kind == "bug" else kind)
    assert document["updated_by"] == "editor"
    assert document["updated_by_name"] == "配置人"
    assert document["updated_at"] and document["revision"]
    assert client.get(base).json()["items"] == [document]
    update = client.put(base + "/" + document["id"], json=body(kind, content="更新的方案", revision=document["revision"]))
    assert update.status_code == 200
    assert update.json()["revision"] != document["revision"]
    stale = client.put(base + "/" + document["id"], json=body(kind, content="过期正文", revision=document["revision"]))
    assert stale.status_code == 409
    assert client.get(base).json()["items"][0]["content"] == "更新的方案"


def test_documents_are_physically_product_and_version_isolated(client):
    document = client.post(endpoint("ors"), json=body()).json()
    assert client.get(endpoint("usp")).json()["items"] == []
    assert client.put(endpoint("usp") + "/" + document["id"], json=body(revision=document["revision"])).status_code == 404
    assert client.post("/api/admin/ors/versions", json={"version_id": "2.11.1"}).status_code == 200
    assert client.get(endpoint("ors", "2.11.1")).json()["items"] == []
    with Session(client.engine) as session:
        assert "managed_documents" not in (session.get(UspVersion, "2.11.0").version_meta or {})
        assert len(session.get(OrsVersion, "ors:2.11.0").version_meta["managed_documents"]) == 1
        assert list(session.scalars(select(UspVersion.version_id))) == ["2.11.0"]


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_legacy_bug_documents_remain_readable_and_editable_as_test_documents(client, product):
    saved = client.post(endpoint(product), json=body()).json()
    model, version_id = (UspVersion, "2.11.0") if product == "usp" else (OrsVersion, "ors:2.11.0")
    with Session(client.engine) as session:
        row = session.get(model, version_id)
        previous = {**row.version_meta["managed_documents"][0], "kind": "bug"}
        row.version_meta = {**row.version_meta, "managed_documents": [previous]}
        session.commit()
    listed = client.get(endpoint(product)).json()["items"][0]
    assert listed["kind"] == "test"
    assert listed["id"] == saved["id"] and listed["content"] == saved["content"]
    assert listed["revision"] == saved["revision"]
    with Session(client.engine) as session:
        assert session.get(model, version_id).version_meta["managed_documents"][0] == previous
    updated = client.put(endpoint(product) + "/" + saved["id"], json=body("test", revision=listed["revision"]))
    assert updated.status_code == 200, updated.text
    assert updated.json()["kind"] == "test"


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_topology_selection_is_kind_product_and_version_scoped_and_preserves_other_documents(client, product):
    base = endpoint(product)
    document = client.post(base, json=body()).json()
    initial = client.get(base).json()
    assert initial["topology_links"] == {"technical": [], "test": []}
    refs = [{"type": "requirement", "id": "req-tech"}, {"type": "module", "id": "scheduling"}]
    response = client.put(base + "/topology-links", json={"kind": "technical", "items": refs, "revision": initial["topology_revisions"]["technical"]})
    assert response.status_code == 200, response.text
    assert response.json()["items"] == refs
    latest = client.get(base).json()
    assert latest["items"] == [document]
    assert latest["topology_links"] == {"technical": refs, "test": []}
    assert latest["topology_revisions"]["technical"] != initial["topology_revisions"]["technical"]
    test_refs = [{"type": "requirement", "id": "req-tests"}]
    assert client.put(base + "/topology-links", json={"kind": "test", "items": test_refs, "revision": initial["topology_revisions"]["test"]}).status_code == 200
    assert client.get(base).json()["topology_links"] == {"technical": refs, "test": test_refs}
    other = "ors" if product == "usp" else "usp"
    assert client.get(endpoint(other)).json()["topology_links"] == {"technical": [], "test": []}
    assert client.post("/api/admin/ors/versions", json={"version_id": "2.11.1"}).status_code == 200
    assert client.get(endpoint("ors", "2.11.1")).json()["topology_links"] == {"technical": [], "test": []}
    if product == "usp":
        assert client.post("/api/admin/usp/versions", json={"version_id": "2.11.1"}).status_code == 200
        assert client.get(endpoint("usp", "2.11.1")).json()["topology_links"] == {"technical": [], "test": []}
    revision = client.get(base).json()["topology_revisions"]["technical"]
    assert client.put(base + "/topology-links", json={"kind": "technical", "items": [], "revision": revision}).status_code == 200
    assert client.get(base).json()["topology_links"]["technical"] == []
    assert client.get(base).json()["topology_links"]["test"] == test_refs


def test_topology_selection_rejects_conflicts_and_invalid_or_forged_payloads(client):
    base = endpoint()
    initial = client.get(base).json()
    request = {"kind": "test", "items": [{"type": "module", "id": "test-plan"}], "revision": initial["topology_revisions"]["test"]}
    assert client.put(base + "/topology-links", json=request).status_code == 200
    assert client.put(base + "/topology-links", json={**request, "items": []}).status_code == 409
    for invalid in (
        {**request, "kind": "bug"},
        {**request, "items": [{"type": "url", "id": "https://example.invalid"}]},
        {**request, "items": [{"type": "module", "id": "test-plan", "title": "forged"}]},
        {**request, "items": [{"type": "module", "id": ""}]},
        {**request, "items": [{"type": "module", "id": " "}]},
        {**request, "items": [{"type": "module", "id": "line\nbreak"}]},
        {**request, "revision": "invalid"},
        {**request, "items": request["items"] * 201},
        {**request, "product": "ors"},
    ):
        assert client.put(base + "/topology-links", json=invalid).status_code == 422
    current = client.get(base).json()
    duplicates = {**request, "revision": current["topology_revisions"]["test"], "items": request["items"] * 2}
    assert client.put(base + "/topology-links", json=duplicates).status_code == 400
    client.actor["permissions"] = []
    assert client.put(base + "/topology-links", json={**request, "revision": current["topology_revisions"]["test"]}).status_code == 403
    assert client.get(base).json()["topology_links"]["test"] == request["items"]


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_topology_selection_preserves_release_metadata_sources_and_local_edits(client, product):
    model, version_id = (UspVersion, "2.11.0") if product == "usp" else (OrsVersion, "ors:2.11.0")
    unrelated = {"release_ref": {"path": "history/release.md"}, "release_history": [{"id": "history-entry"}], "document_sources": [], "manual_version": True}
    with Session(client.engine) as session:
        row = session.get(model, version_id)
        row.version_meta = {**row.version_meta, **unrelated}
        session.commit()
    base = endpoint(product)
    initial = client.get(base).json()
    document = client.post(base, json=body()).json()
    refs = [{"type": "module", "id": "test-plan"}]
    assert client.put(base + "/topology-links", json={"kind": "test", "items": refs, "revision": initial["topology_revisions"]["test"]}).status_code == 200
    assert client.put(base + "/" + document["id"], json=body(content="刚修改的本地方案", revision=document["revision"])).status_code == 200
    with Session(client.engine) as session:
        row = session.get(model, version_id)
        assert all(row.version_meta[key] == value for key, value in unrelated.items())
        assert row.version_meta["topology_document_links"] == {"technical": [], "test": refs}
        assert row.version_meta["managed_documents"][0]["content"] == "刚修改的本地方案"
        assert row.updated_by == "editor"


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_permissions_and_invalid_inputs_do_not_mutate_documents(client, product):
    base = endpoint(product)
    for invalid in (body(kind="other"), body(title=" "), body(object_path="arbitrary/path"), body(content="x" * 65537)):
        assert client.post(base, json=invalid).status_code == 422
    client.actor["permissions"] = []
    assert client.get(base).json()["can_edit"] is False
    assert client.post(base, json=body()).status_code == 403
    assert client.post(base + "/summary", json=body()).status_code == 403
    assert client.post(base + "/import", files={"file": ("notes.txt", b"notes", "text/plain")}).status_code == 403
    assert client.get(base).json()["items"] == []


@pytest.mark.parametrize("product", ["usp", "ors"])
def test_upload_is_a_preview_and_original_source_is_scoped(client, monkeypatch, product):
    from app.modules.admin.services import product_documents as service

    async def convert(filename, data, authorization):
        assert filename == "meeting.txt" and data == b"meeting notes"
        return {"filename": filename, "markdown": "原始纪要正文", "object_path": "kb-supplement-doc/0123456789ab/original/meeting.txt", "truncated": False}

    monkeypatch.setattr(service, "convert_upload", convert)
    monkeypatch.setattr(service, "original_bytes", lambda source: b"meeting notes")
    base = endpoint(product)
    imported = client.post(base + "/import", files={"file": ("meeting.txt", b"meeting notes", "text/plain")})
    assert imported.status_code == 200, imported.text
    preview = imported.json()
    assert preview["content"] == "原始纪要正文"
    assert client.get(base).json()["items"] == []
    source_id = preview["source"]["id"]
    original = client.get(base + "/sources/" + source_id)
    assert original.status_code == 200 and original.content == b"meeting notes"
    assert original.headers["x-content-type-options"] == "nosniff"
    other = "ors" if product == "usp" else "usp"
    assert client.get(endpoint(other) + "/sources/" + source_id).status_code == 404
    assert client.post(endpoint(other), json=body(source_id=source_id)).status_code == 400
    saved = client.post(base, json=body(content=preview["content"], source_id=source_id))
    assert saved.status_code == 200
    assert saved.json()["source"]["id"] == source_id


@pytest.mark.parametrize("filename,content", [("notes.exe", b"x"), ("notes.txt", b"")])
def test_invalid_upload_is_rejected_before_conversion(client, filename, content):
    assert client.post(endpoint() + "/import", files={"file": (filename, content)}).status_code == 400


def test_ai_draft_is_redacted_read_only_and_does_not_invent_assignments(client, monkeypatch):
    from app.modules.admin.services import product_documents as service

    document = client.post(endpoint("ors"), json=body()).json()
    calls = []

    async def complete(**kwargs):
        calls.append(kwargs)
        return "# 核心结论\n采用队列优化\n# 待确认\n负责人及时间未明确"

    monkeypatch.setattr(service.llm_client, "get_llm_client", lambda: SimpleNamespace(complete=complete))
    response = client.post(endpoint("ors") + "/summary", json=body(content="讨论队列优化。密码=should-not-reach-model"))
    assert response.status_code == 200, response.text
    assert "should-not-reach-model" not in str(calls)
    assert "不得编造" in calls[0]["system_prompt"]
    assert "ORS" in calls[0]["prompt"]
    assert client.get(endpoint("ors")).json()["items"] == [document]


def test_ai_failure_preserves_saved_document(client, monkeypatch):
    from app.modules.admin.services import product_documents as service

    document = client.post(endpoint(), json=body()).json()

    async def complete(**kwargs):
        raise service.llm_client.LLMError("unavailable")

    monkeypatch.setattr(service.llm_client, "get_llm_client", lambda: SimpleNamespace(complete=complete))
    assert client.post(endpoint() + "/summary", json=body()).status_code == 503
    assert client.get(endpoint()).json()["items"] == [document]


def test_conversion_proxy_forwards_auth_and_normalizes_existing_bucket_prefix(client, monkeypatch):
    from app.core.config import settings
    from app.modules.admin.services import product_document_uploads as uploads

    authorization = "Bearer " + uuid4().hex
    real_client = httpx.AsyncClient

    def convert(request):
        assert request.headers["authorization"] == authorization
        assert request.url.path == "/api/ai/kb/convert-document"
        assert b"notes.txt" in request.content
        return httpx.Response(200, json={"code": 0, "data": {"markdown": "服务端转换内容", "object_path": f"{settings.COMMENT_BUCKET}/kb-supplement-doc/abcdef012345/original/notes.txt", "truncated": False}})

    monkeypatch.setattr(uploads.httpx, "AsyncClient", lambda **kwargs: real_client(transport=httpx.MockTransport(convert), **kwargs))
    response = client.post(endpoint() + "/import", files={"file": ("notes.txt", b"meeting notes")}, headers={"Authorization": authorization})
    assert response.status_code == 200, response.text
    with Session(client.engine) as session:
        source = session.get(UspVersion, "2.11.0").version_meta["document_sources"][0]
        assert source["object_path"] == "kb-supplement-doc/abcdef012345/original/notes.txt"


@pytest.mark.parametrize("converted,status", [
    ({"markdown": "正文", "object_path": "", "truncated": False}, 502),
    ({"markdown": "截断正文", "object_path": "kb-supplement-doc/abcdef012345/original/notes.txt", "truncated": True}, 413),
    ({"markdown": "", "object_path": "kb-supplement-doc/abcdef012345/original/notes.txt"}, 400),
    ({"markdown": "正文", "object_path": "foreign-bucket/kb-supplement-doc/abcdef012345/original/notes.txt"}, 502),
])
def test_failed_import_does_not_bind_source_or_replace_body(client, monkeypatch, converted, status):
    from app.modules.admin.services import product_documents as service

    document = client.post(endpoint(), json=body()).json()

    async def convert(*args):
        return converted

    monkeypatch.setattr(service, "convert_upload", convert)
    assert client.post(endpoint() + "/import", files={"file": ("notes.txt", b"notes")}).status_code == status
    assert client.get(endpoint()).json()["items"] == [document]
    with Session(client.engine) as session:
        assert not session.get(UspVersion, "2.11.0").version_meta.get("document_sources")


def test_document_byte_limit_is_enforced_for_multibyte_text(client):
    assert client.post(endpoint(), json=body(content="中" * 50000)).status_code == 413
    assert client.get(endpoint()).json()["items"] == []


def test_upload_source_cannot_be_reused_by_other_version(client, monkeypatch):
    from app.modules.admin.services import product_documents as service

    async def convert(*args):
        return {"markdown": "原始内容", "object_path": "kb-supplement-doc/abcdef012345/original/notes.txt"}

    monkeypatch.setattr(service, "convert_upload", convert)
    source = client.post(endpoint("ors") + "/import", files={"file": ("notes.txt", b"notes")}).json()["source"]
    client.post("/api/admin/ors/versions", json={"version_id": "2.11.1"})
    assert client.post(endpoint("ors", "2.11.1"), json=body(source_id=source["id"])).status_code == 400
    assert client.get(endpoint("ors", "2.11.1") + "/sources/" + source["id"]).status_code == 404
