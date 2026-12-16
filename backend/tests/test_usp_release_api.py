from sqlalchemy import text

from backend.tests.test_usp_version_members import client, create_test_version
from app.modules.admin.api import kb_browse


def prepare(client, monkeypatch, tmp_path):
    (tmp_path / "team/USP/release_notes/版本历史").mkdir(parents=True)
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_test_version(client)
    return "/api/admin/usp/versions/2.11.0/release"


def test_draft_and_published_release_are_separate(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    initial = client.get(url).json()
    assert initial["can_edit"] is True
    response = client.put(url, json={"content": "# 更新", "tip": "重启", "revision": initial["revision"]})
    assert response.status_code == 200
    saved = response.json()
    assert saved["content"] is None and saved["draft_content"] == "# 更新"
    assert client.put(url, json={"content": "过期", "tip": "", "revision": initial["revision"]}).status_code == 409
    response = client.put(url, json={"content": "# 审核后发布", "tip": "重启", "revision": saved["revision"], "publish": True})
    assert response.status_code == 200
    published = response.json()
    assert published["content"] == "# 审核后发布" and published["draft_content"] is None
    assert published["tip"] == "重启" and published["updated_by"] == "editor"
    assert published["published_at"]
    assert client.put(url, json={"content": "下次更新", "tip": "", "revision": published["revision"]}).status_code == 200
    client.actor["permissions"] = []
    viewer = client.get(url).json()
    assert viewer["content"] == "# 审核后发布" and "draft_content" not in viewer
    assert not list(tmp_path.rglob("*.md")) and not list(tmp_path.rglob("*.json"))


def test_read_only_viewer_cannot_edit_generate_or_access_work_order_sources(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    client.actor["permissions"] = []
    snapshot = client.get(url).json()
    assert snapshot["can_edit"] is False
    assert client.put(url, json={"content": "edit", "tip": "", "revision": "a" * 64}).status_code == 403
    assert client.post(url + "-draft", json={"task_ids": ["1"]}).status_code == 403
    assert client.get("/api/admin/usp/release-work-orders").status_code == 403


def test_user_override_applies_to_usp_management_apis_but_not_intake_reference_data(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET department_id='other', usp_product_visible=1 WHERE id='editor'"))
    assert client.get(url).status_code == 200
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET usp_product_visible=0 WHERE id='editor'"))
    for endpoint in (url, url + "/history", "/api/admin/usp/knowledge-release?path=x.md"):
        assert client.get(endpoint).status_code == 403
    # 快速提单的只读参考数据不受 USP 产品可见性限制：版本面板/指派人候选对所有
    # 登录用户可用，否则非研究院用户提单必挂（生产 1211：/p/app/call → /usp/versions 403）。
    assert client.get("/api/admin/usp/versions").status_code == 200
    assert client.get("/api/admin/usp/member-options").status_code == 200


def test_unassociated_kb_document_does_not_get_a_write_endpoint(client, monkeypatch, tmp_path):
    prepare(client, monkeypatch, tmp_path)
    endpoint = "/api/admin/usp/knowledge-release"
    path = "team/USP/release_notes/版本历史/unrelated.md"
    (tmp_path / path).write_text("not linked", encoding="utf-8")
    assert client.get(endpoint, params={"path": path}).json() is None
    assert client.put(endpoint, json={"path": path, "content": "changed", "revision": "a" * 64}).status_code == 404
    assert (tmp_path / path).read_text(encoding="utf-8") == "not linked"


def test_internal_audit_snapshots_are_not_exposed_by_generic_kb_reader(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    current = client.get(url).json()
    assert client.put(url, json={"content": "公开", "tip": "", "revision": current["revision"]}).status_code == 200
    identifier = "a" * 32
    snapshots = tmp_path / ".usp-release-history"
    snapshots.mkdir()
    (snapshots / f"{identifier}.json").write_text("{}", encoding="utf-8")
    assert client.get("/api/admin/kb/file", params={"path": f".usp-release-history/{identifier}.json"}).status_code == 403
    assert client.get("/api/admin/kb/tree", params={"path": ".usp-release-history"}).status_code == 403


def test_unknown_or_renamed_version_cannot_be_edited(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    current = client.get(url).json()
    assert client.patch("/api/admin/usp/versions/2.11.0", json={"version_id": "2.11.9"}).status_code == 200
    assert client.put(url, json={"content": "stale", "tip": "", "revision": current["revision"]}).status_code == 404


def test_ai_endpoints_return_only_draft_and_never_publish(client, monkeypatch, tmp_path):
    from app.modules.admin.services import usp_release_ai

    url = prepare(client, monkeypatch, tmp_path)
    initial = client.get(url).json()
    monkeypatch.setattr(usp_release_ai, "work_order_options", lambda db, actor, query: {"items": [{"id": "1443", "title": query, "status": "resolved"}]})

    async def generate(db, actor, version_id, task_ids):
        assert actor["id"] == "editor"
        assert version_id == "2.11.0"
        return {"content": "# AI 草稿", "task_ids": task_ids}

    monkeypatch.setattr(usp_release_ai, "generate_release_draft", generate)
    options = client.get("/api/admin/usp/release-work-orders", params={"query": "版本需求"}).json()
    assert options["items"][0]["title"] == "版本需求"
    generated = client.post(url + "-draft", json={"task_ids": ["1443"]})
    assert generated.status_code == 200
    assert generated.json()["content"] == "# AI 草稿"
    assert client.get(url).json()["revision"] == initial["revision"]
    assert list(tmp_path.rglob("*.md")) == []
    assert client.post(url + "-draft", json={"task_ids": []}).status_code == 422
    assert client.post(url + "-draft", json={"task_ids": ["../../1"]}).status_code == 422


def test_legacy_numeric_alias_can_publish_and_canonical_copy_keeps_release(client, monkeypatch, tmp_path):
    url = prepare(client, monkeypatch, tmp_path)
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE usp_version_settings SET version_id='v2.11.0' WHERE version_id='2.11.0'"))
    current = client.get(url).json()
    response = client.put(url, json={"content": "兼容旧编号", "tip": "兼容", "revision": current["revision"], "publish": True})
    assert response.status_code == 200
    assert response.json()["version_id"] == "2.11.0"
    assert client.put("/api/admin/usp/versions/2.11.0/documents", json={"document_ids": []}).status_code == 200
    result = client.get(url)
    assert result.status_code == 200
    assert result.json()["version_id"] == "2.11.0"
    assert result.json()["content"] == "兼容旧编号"


def test_release_workbench_requires_usp_access(client):
    from app.models.usp_release_workbench import UspReleaseDocument, UspReleaseSourceItem

    with client.engine.begin() as connection:
        for table in (UspReleaseSourceItem.__table__, UspReleaseDocument.__table__):
            table.create(connection, checkfirst=True)
        connection.execute(text("UPDATE users SET department_id='other', usp_product_visible=0 WHERE id='editor'"))
    assert client.get("/api/admin/usp-release/versions").status_code == 403
    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET usp_product_visible=1 WHERE id='editor'"))
    response = client.get("/api/admin/usp-release/versions")
    assert response.status_code == 200
    assert response.json()["items"] == []
