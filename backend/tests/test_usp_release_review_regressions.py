from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.usp_version import UspVersion
from app.modules.admin.api import kb_browse
from app.modules.admin.api.auth import get_current_active_user_from_token
from app.modules.admin.services import usp_release_content as content_service
from backend.tests.test_usp_version_members import client, create_test_version


def prepare_release(client, monkeypatch, tmp_path):
    (tmp_path / "team/USP/release_notes/版本历史").mkdir(parents=True)
    monkeypatch.setattr(kb_browse, "KB_ROOT", tmp_path)
    create_test_version(client)
    return "/api/admin/usp/versions/2.11.0/release"


def test_recovery_reader_preserves_concurrent_committed_author_and_history(client, monkeypatch, tmp_path):
    prepare_release(client, monkeypatch, tmp_path)
    first_actor = {"id": "review-first-editor", "name": "First editor"}
    second_actor = {"id": "review-second-editor", "name": "Second editor"}
    concurrent = {}

    with Session(client.engine) as reader:
        row = reader.get(UspVersion, "2.11.0")
        initial = content_service.read_release(reader, row, tmp_path)
        saved = content_service.save_release(reader, row, tmp_path, first_actor, "baseline", "tip", initial["revision"])
        with patch.object(content_service, "publish_markdown", side_effect=OSError("interrupted publication")):
            with pytest.raises(HTTPException) as interrupted:
                content_service.save_release(reader, row, tmp_path, first_actor, "pending-A", "tip", saved["revision"])
        assert interrupted.value.status_code == 503

        original_flush = content_service.flush_pending

        def flush_then_run_concurrent_writer(session, current_row, root):
            was_pending = content_service.state_of(current_row).get("sync_pending")
            warning = original_flush(session, current_row, root)
            if session is reader and was_pending and warning is None and not concurrent:
                concurrent["recovered_head"] = content_service.state_of(current_row)["head"]
                with Session(client.engine) as writer:
                    writer_row = writer.get(UspVersion, "2.11.0")
                    current = content_service.read_release(writer, writer_row, root)
                    content_service.save_release(writer, writer_row, root, second_actor, "writer-B", "tip", current["revision"])
                    concurrent["writer_head"] = content_service.state_of(writer_row)["head"]
            return warning

        monkeypatch.setattr(content_service, "flush_pending", flush_then_run_concurrent_writer)
        current = content_service.read_release(reader, row, tmp_path)
        history = content_service.release_history(reader, row, tmp_path)["items"]

        assert current["content"] == "writer-B"
        assert current["updated_by"] == second_actor["id"]
        assert current["updated_by_name"] == second_actor["name"]
        assert history[0]["id"] == concurrent["writer_head"]
        assert history[0]["source"] == "usp"
        assert history[0]["parent_id"] == concurrent["recovered_head"]
        assert [event["content"] for event in history] == ["writer-B", "pending-A", "baseline"]


def test_usp_only_reader_cannot_download_unrelated_kb_via_release_signature(client, monkeypatch, tmp_path):
    monkeypatch.setenv("KB_PERMISSION_MODE", "dept")
    monkeypatch.setattr(kb_browse, "_KB_MEDIA_SECRET", b"review-regression-secret")
    url = prepare_release(client, monkeypatch, tmp_path)
    secret_path = "restricted/secret.md"
    secret = tmp_path / secret_path
    secret.parent.mkdir()
    secret.write_text("unrelated confidential KB document", encoding="utf-8")

    initial = client.get(url)
    assert initial.status_code == 200
    saved = client.put(url, json={
        "content": "[private](../../../../restricted/secret.md)",
        "tip": "",
        "revision": initial.json()["revision"],
    })
    assert saved.status_code == 200

    with client.engine.begin() as connection:
        connection.execute(text("UPDATE users SET department_id='other', usp_product_visible=1 WHERE id='editor'"))
    client.actor.update(department_id="other", permissions=[])
    assert client.get("/api/admin/kb/file", params={"path": secret_path}).status_code == 403

    release = client.get(url)
    assert release.status_code == 200
    signatures = release.json()["media_sigs"]
    signed_query = signatures.get(secret_path)
    if signed_query:
        client.app.dependency_overrides.pop(get_current_active_user_from_token)
        download = client.get(f"/api/admin/kb/media?path={secret_path}&{signed_query}")
        assert download.status_code in {401, 403}, "USP Release exposed an anonymously usable signature for unrelated KB content"
    assert secret_path not in signatures
