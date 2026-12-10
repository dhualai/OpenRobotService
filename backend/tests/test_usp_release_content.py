from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_content as content_service
from app.modules.admin.services.usp_version_schedule import is_placeholder


@pytest.fixture
def store(tmp_path):
    engine = create_engine("sqlite://")
    UspVersion.__table__.create(engine)
    root = tmp_path / "kb"
    folder = root / "team/USP/release_notes/版本历史"
    folder.mkdir(parents=True)
    with Session(engine) as db:
        row = UspVersion(version_id="2.11.1", members=[], document_ids=[], updated_by="system", version_meta={"origin": "calendar", "development_start": "2026-12-07T09:00:00+08:00"})
        db.add(row)
        db.commit()
        yield db, row, root
    engine.dispose()


ACTOR = {"id": "editor-1", "username": "editor", "name": "张工"}


def snapshot(store):
    db, row, root = store
    return content_service.read_release(db, row, root)


def save(store, content="新增调度能力", tip="升级前备份", revision=None, source="usp"):
    db, row, root = store
    return content_service.save_release(db, row, root, ACTOR, content, tip, revision or snapshot(store)["revision"], source=source)


def test_new_release_and_tip_are_shared_with_markdown_and_audited(store):
    initial = snapshot(store)
    assert initial["content"] is None
    saved = save(store)
    assert saved["tip"] == "升级前备份"
    assert saved["updated_by"] == "editor-1"
    assert saved["updated_by_name"] == "张工"
    assert datetime.fromisoformat(saved["updated_at"]).tzinfo is not None
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == saved["content"]
    assert not is_placeholder(store[1])
    history = content_service.release_history(store[0], store[1], store[2])
    assert history["items"][0]["source"] == "usp"
    assert history["items"][0]["content"] == saved["content"]
    assert "公开" in saved["public_notice"]


def test_stale_revision_cannot_overwrite_tip_or_release(store):
    revision = snapshot(store)["revision"]
    saved = save(store)
    with pytest.raises(HTTPException) as error:
        save(store, content="stale", revision=revision)
    assert error.value.status_code == 409
    assert snapshot(store)["revision"] == saved["revision"]


def test_external_markdown_edits_are_imported_with_unknown_author_and_conflict(store):
    saved = save(store)
    (store[2] / saved["path"]).write_text("知识库侧修改", encoding="utf-8")
    with pytest.raises(HTTPException) as error:
        save(store, content="过时覆盖", revision=saved["revision"])
    assert error.value.status_code == 409
    current = snapshot(store)
    assert current["content"] == "知识库侧修改"
    assert current["tip"] == saved["tip"]
    assert current["updated_by_name"] == "外部修改（人员未知）"
    history = content_service.release_history(store[0], store[1], store[2])["items"]
    assert [item["source"] for item in history[:2]] == ["knowledge_base_external", "usp"]


def test_kb_writer_preserves_tip_and_records_its_actual_operator(store):
    saved = save(store)
    changed = save(store, content="KB 编辑器", tip=saved["tip"], source="knowledge_base")
    assert changed["tip"] == "升级前备份"
    assert content_service.release_history(store[0], store[1], store[2])["items"][0]["source"] == "knowledge_base"


def test_noop_does_not_duplicate_history_and_cursor_is_parent_linked(store):
    save(store)
    save(store)
    save(store, content="第二版")
    first = content_service.release_history(store[0], store[1], store[2], limit=1)
    second = content_service.release_history(store[0], store[1], store[2], before=first["next_before"], limit=1)
    assert len(first["items"]) == len(second["items"]) == 1
    assert second["items"][0]["content"] == "新增调度能力"


def test_failed_database_commit_does_not_publish_or_attach_orphan_history(store):
    saved = save(store)
    with patch.object(store[0], "commit", side_effect=RuntimeError("DB failed")):
        with pytest.raises(RuntimeError):
            save(store, content="不要发布")
    store[0].rollback()
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == saved["content"]
    assert len(content_service.release_history(store[0], store[1], store[2])["items"]) == 1


def test_interrupted_publish_is_retried_from_durable_intent(store):
    saved = save(store)
    with patch.object(content_service, "publish_markdown", side_effect=OSError("disk full")):
        with pytest.raises(HTTPException) as error:
            save(store, content="已保存待同步")
    assert error.value.status_code == 503
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == saved["content"]
    assert snapshot(store)["content"] == "已保存待同步"
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == "已保存待同步"


def test_pending_publish_never_silently_overwrites_unexpected_external_changes(store):
    saved = save(store)
    with patch.object(content_service, "publish_markdown", side_effect=OSError("disk full")):
        with pytest.raises(HTTPException):
            save(store, content="待同步内容")
    path = store[2] / saved["path"]
    path.write_text("意外外部内容", encoding="utf-8")
    current = snapshot(store)
    assert current["sync_warning"]
    assert path.read_text(encoding="utf-8") == "意外外部内容"
    assert current["pending_content"] == "待同步内容"
    assert current["content"] == "意外外部内容"


@pytest.mark.parametrize("path", ["../outside.md", "team/else.md", "team/USP/release_notes/版本历史/../../bad.md"])
def test_invalid_release_path_is_rejected_without_read_or_write(store, path):
    store[1].version_meta = {"release": {"path": path}}
    store[0].commit()
    with pytest.raises(HTTPException) as error:
        snapshot(store)
    assert error.value.status_code == 400


def test_manual_rename_retains_release_and_history_identity(store):
    saved = save(store)
    row = store[1]
    row.version_id = "2.11.7"
    store[0].commit()
    assert snapshot(store)["path"] == saved["path"]
    assert content_service.release_history(store[0], row, store[2])["items"][0]["content"] == saved["content"]


def test_unknown_history_cursor_is_not_a_filesystem_oracle(store):
    save(store)
    with pytest.raises(HTTPException) as error:
        content_service.release_history(store[0], store[1], store[2], before="../secret")
    assert error.value.status_code == 400


def test_tip_and_audit_survive_repeated_weekly_sync_without_extra_revisions(store):
    from app.models.usp_version import UspVersionMember
    from app.modules.admin.services.usp_version_schedule import sync_versions

    UspVersionMember.__table__.create(store[0].get_bind())
    saved = save(store)
    for instant in ("2026-12-10T01:00:00+00:00", "2026-12-14T01:00:00+00:00"):
        sync_versions(store[0], datetime.fromisoformat(instant), store[2])
        store[0].commit()
    current = snapshot(store)
    assert current["tip"] == saved["tip"]
    assert current["content"] == saved["content"]
    assert current["revision"] == saved["revision"]
    assert len(content_service.release_history(store[0], store[1], store[2])["items"]) == 1


def test_history_cursor_from_another_version_is_rejected(store):
    save(store)
    other = UspVersion(version_id="2.11.2", document_ids=[], updated_by="seed")
    store[0].add(other)
    store[0].commit()
    other_saved = content_service.save_release(store[0], other, store[2], ACTOR, "其他版本", "", content_service.read_release(store[0], other, store[2])["revision"])
    with pytest.raises(HTTPException) as error:
        content_service.release_history(store[0], store[1], store[2], before=content_service.release_history(store[0], other, store[2])["items"][0]["id"])
    assert error.value.status_code == 400
    assert other_saved["version_id"] == "2.11.2"


def test_reassociating_the_same_text_to_a_different_file_invalidates_old_drafts(store):
    saved = save(store)
    reference = dict(store[1].version_meta["release"])
    reference["path"] = "team/USP/release_notes/版本历史/another.md"
    (store[2] / reference["path"]).write_text(saved["content"], encoding="utf-8")
    store[1].version_meta = {**store[1].version_meta, "release": reference}
    store[0].commit()
    with pytest.raises(HTTPException) as error:
        save(store, content="不应写入新的关联文件", revision=saved["revision"])
    assert error.value.status_code == 409


def test_completed_external_edit_between_baseline_read_and_publish_is_preserved(store, monkeypatch):
    saved = save(store)
    original_read = content_service.disk_content
    original_publish = content_service.publish_markdown
    armed = False
    injected = False

    def read_and_change(root, reference):
        nonlocal injected
        value = original_read(root, reference)
        if armed and not injected:
            (root / reference["path"]).write_text("并发外部修改", encoding="utf-8")
            injected = True
        return value

    def publish(*arguments):
        nonlocal armed
        armed = True
        return original_publish(*arguments)

    monkeypatch.setattr(content_service, "disk_content", read_and_change)
    monkeypatch.setattr(content_service, "publish_markdown", publish)
    with pytest.raises(HTTPException) as error:
        save(store, content="应用内编辑", revision=saved["revision"])
    assert error.value.status_code == 503
    assert injected
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == "并发外部修改"


def test_unsupported_link_filesystem_fails_before_moving_the_original(store, monkeypatch):
    saved = save(store)
    with monkeypatch.context() as changes:
        changes.setattr(content_service.os, "link", lambda *arguments: (_ for _ in ()).throw(OSError("links unsupported")))
        with pytest.raises(HTTPException) as error:
            save(store, content="待恢复")
    assert error.value.status_code == 503
    assert (store[2] / saved["path"]).read_text(encoding="utf-8") == saved["content"]
    assert snapshot(store)["content"] == "待恢复"


def test_concurrent_file_recreation_keeps_both_external_file_and_preimage(store, monkeypatch):
    saved = save(store)
    path = store[2] / saved["path"]
    original_link = content_service.os.link

    def recreate_then_link(source, destination):
        if str(source.name).startswith(".usp-candidate-") and destination == path:
            path.write_text("外部新建正文", encoding="utf-8")
        return original_link(source, destination)

    with monkeypatch.context() as changes:
        changes.setattr(content_service.os, "link", recreate_then_link)
        with pytest.raises(HTTPException):
            save(store, content="未发布草稿")
    assert path.read_text(encoding="utf-8") == "外部新建正文"
    retained = list(path.parent.glob(".usp-preimage-*"))
    assert len(retained) == 1
    assert retained[0].read_text(encoding="utf-8") == saved["content"]
    assert snapshot(store)["sync_warning"]


def test_worker_exit_after_moving_original_is_recoverable_from_persisted_intent(store, monkeypatch):
    saved = save(store)
    path = store[2] / saved["path"]
    original_link = content_service.os.link

    def exit_before_publish(source, destination):
        if str(source.name).startswith(".usp-candidate-") and destination == path:
            raise SystemExit("worker terminated")
        return original_link(source, destination)

    with monkeypatch.context() as changes:
        changes.setattr(content_service.os, "link", exit_before_publish)
        with pytest.raises(SystemExit):
            save(store, content="重启后恢复")
    store[0].rollback()
    assert not path.exists()
    current = snapshot(store)
    assert current["content"] == "重启后恢复"
    assert not current.get("sync_warning")
    assert path.read_text(encoding="utf-8") == "重启后恢复"
    assert not list(path.parent.glob(".usp-preimage-*"))
