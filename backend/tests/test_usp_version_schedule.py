from datetime import datetime, timedelta, timezone
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.models.usp_version import UspVersion, UspVersionMember


UTC = timezone.utc
NOW = datetime(2026, 12, 9, 4, tzinfo=UTC)


def service():
    return importlib.import_module("app.modules.admin.services.usp_version_schedule")


def releases():
    return importlib.import_module("app.modules.admin.services.usp_version_releases")


@pytest.fixture
def session():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UspVersion.__table__.create(engine)
    UspVersionMember.__table__.create(engine)
    with Session(engine) as database:
        yield database
    engine.dispose()


def write_release(root, version, date, content="真实版本说明"):
    folder = root / "team" / "USP" / "release_notes" / "版本历史"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{date} v{version} 功能与问题.md"
    path.write_text(f"# {date} v{version} 功能与问题\n\n{content}\n", encoding="utf-8")
    return path.relative_to(root).as_posix()


@pytest.mark.parametrize("instant,expected", [
    ("2026-12-06T12:00:00+00:00", "2026-11-30T09:00:00+08:00"),
    ("2026-12-07T00:59:59+00:00", "2026-11-30T09:00:00+08:00"),
    ("2026-12-07T01:00:00+00:00", "2026-12-07T09:00:00+08:00"),
    ("2026-12-09T04:00:00+00:00", "2026-12-07T09:00:00+08:00"),
    ("2027-01-04T00:59:59+00:00", "2026-12-28T09:00:00+08:00"),
    ("2027-01-04T01:00:00+00:00", "2027-01-04T09:00:00+08:00"),
])
def test_weekly_cutoff_uses_china_weekday_and_monday_nine(instant, expected):
    schedule = service()
    start = schedule.current_slot(datetime.fromisoformat(instant))
    assert start == datetime.fromisoformat(expected)
    assert start.weekday() == 0
    assert schedule.next_refresh(datetime.fromisoformat(instant)) == start + timedelta(days=7)


def test_discovery_uses_dated_versions_not_directory_order_and_skips_indexes(tmp_path):
    old_path = write_release(tmp_path, "1.1.8", "2025-07-25")
    new_path = write_release(tmp_path, "2.11.1", "2026-12-04")
    folder = tmp_path / "team" / "USP" / "release_notes" / "版本历史"
    (folder / "USP版本号速查.md").write_text("# USP版本号速查\n2026-12-04 v2.11.1", encoding="utf-8")
    records = releases().discover_releases(tmp_path)
    assert [(record.version_id, record.path) for record in records] == [("1.1.8", old_path), ("2.11.1", new_path)]


def test_duplicate_release_versions_fail_before_any_database_writes(session, tmp_path):
    write_release(tmp_path, "2.11.1", "2026-12-04")
    write_release(tmp_path, "2.11.1", "2026-12-05", "冲突内容")
    with pytest.raises(ValueError, match="2.11.1"):
        service().sync_versions(session, NOW, tmp_path)
    assert list(session.scalars(select(UspVersion))) == []


def test_sync_persists_history_current_and_one_month_of_planned_versions(session, tmp_path):
    historical = write_release(tmp_path, "1.1.8", "2025-07-25")
    write_release(tmp_path, "2.11.1", "2026-12-04")
    current = write_release(tmp_path, "2.11.2", "2026-12-11")
    write_release(tmp_path, "2.11.3", "2026-12-18")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    rows = {row.version_id: row for row in session.scalars(select(UspVersion))}
    assert rows["1.1.8"].version_meta["release"]["path"] == historical
    assert rows["2.11.2"].version_meta["release"]["path"] == current
    listing = schedule.version_listing(session, NOW)
    assert listing["current_version_id"] == "2.11.2"
    assert listing["next_refresh_at"] == "2026-12-14T09:00:00+08:00"
    statuses = {item["version_id"]: item["status"] for item in listing["items"]}
    assert statuses["2.11.1"] == "历史"
    assert statuses["2.11.2"] == "当前"
    assert statuses["2.11.3"] == "计划中"
    assert statuses["3.0.0"] == "计划中"
    assert max(datetime.fromisoformat(row.version_meta["development_start"]) for row in rows.values()) == datetime(2027, 1, 4, 9, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture
def skip_client(session, monkeypatch):
    from app.modules.admin.api import usp

    actor = {"id": "editor", "username": "editor"}
    monkeypatch.setattr(service(), "utcnow", lambda: NOW)
    monkeypatch.setattr(usp, "can_edit_members", lambda user: user["id"] == "editor")
    app = FastAPI()
    app.include_router(usp.router)
    app.include_router(usp.public_router)
    app.dependency_overrides[usp.get_current_active_user_from_token] = lambda: actor
    app.dependency_overrides[usp.require_usp_access] = lambda: actor
    app.dependency_overrides[usp.get_db] = lambda: session
    with TestClient(app) as client:
        yield client, actor


def test_skip_moves_next_version_into_current_week_without_reassigning_data(session, tmp_path, skip_client):
    client, _ = skip_client
    schedule = service()
    old_release = write_release(tmp_path, "2.11.1", "2026-12-11")
    next_release = write_release(tmp_path, "2.11.2", "2026-12-18")
    schedule.sync_versions(session, NOW, tmp_path)
    old = session.get(UspVersion, "2.11.1")
    old.document_ids = ["old-doc"]
    old.version_meta = {**old.version_meta, "release_task_key": "usp:2.11.1"}
    promoted = session.get(UspVersion, "2.11.2")
    promoted.document_ids = ["next-doc"]
    session.add(UspVersionMember(version_id="2.11.1", role="研发", user_id="old-user", updated_by="editor"))
    session.commit()

    assert client.get("/usp/versions").json().get("next_planned_version_id") == "2.11.2"
    response = client.post("/usp/versions/2.11.1/skip", json={"version_id": "2.11.2"})
    assert response.status_code == 200, response.text
    listing = response.json()
    assert listing["version_id"] == listing["current_version_id"] == "2.11.2"
    assert listing["next_refresh_at"] == "2026-12-14T09:00:00+08:00"
    versions = {version["version_id"]: version for version in listing["items"]}
    assert versions["2.11.2"]["development_start"] == "2026-12-07T09:00:00+08:00"
    assert versions["2.11.2"]["release"]["path"] == next_release
    assert versions["2.11.1"]["status"] == "历史"
    assert versions["2.11.1"]["release"]["path"] == old_release
    assert old.document_ids == ["old-doc"]
    assert old.version_meta["release_task_key"] == "usp:2.11.1"
    assert promoted.document_ids == ["next-doc"]
    assert session.get(UspVersionMember, ("2.11.1", "研发", "old-user")) is not None

    assert client.post("/usp/versions/2.11.1/skip", json={"version_id": "2.11.2"}).status_code == 409
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    assert client.get("/usp/versions").json() == {key: value for key, value in listing.items() if key != "version_id"}
    next_week = NOW + timedelta(days=7)
    schedule.sync_versions(session, next_week, tmp_path)
    assert schedule.version_listing(session, next_week)["current_version_id"] == "2.11.3"


def test_skip_rejects_read_only_user_or_stale_next_version(session, tmp_path, skip_client):
    client, actor = skip_client
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()

    actor["id"] = "viewer"
    assert client.post("/usp/versions/2.11.0/skip", json={"version_id": "2.11.1"}).status_code == 403
    actor["id"] = "editor"
    assert client.post("/usp/versions/2.11.0/skip", json={"version_id": "2.11.2"}).status_code == 409
    assert client.get("/usp/versions").json()["current_version_id"] == "2.11.0"


def test_repeat_sync_does_not_overwrite_people_documents_or_editor(session, tmp_path):
    write_release(tmp_path, "2.11.2", "2026-12-11")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    row = session.get(UspVersion, "2.11.2")
    row.members = [{"role": "研发", "user_id": "u1", "updated_by": "editor"}]
    row.members_configured = True
    row.document_ids = ["req-keep"]
    row.updated_by = "editor"
    session.add(UspVersionMember(version_id=row.version_id, role="研发", user_id="u1", updated_by="editor"))
    session.commit()
    original_ids = set(session.scalars(select(UspVersion.version_id)))
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    session.expire_all()
    assert set(session.scalars(select(UspVersion.version_id))) == original_ids
    row = session.get(UspVersion, "2.11.2")
    assert row.document_ids == ["req-keep"]
    assert row.members == [{"role": "研发", "user_id": "u1", "updated_by": "editor"}]
    assert row.members_configured is True
    assert row.updated_by == "editor"


def test_manual_rename_wins_and_old_number_is_not_recreated(session, tmp_path):
    release_path = write_release(tmp_path, "2.11.1", "2026-12-04")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    assert schedule.version_listing(session, NOW)["current_version_id"] == "2.11.2"
    row = session.get(UspVersion, "2.11.2")
    row.version_id = "2.11.8"
    row.version_meta = {**row.version_meta, "origin": "manual", "previous_ids": ["2.11.2"], "manual_updated_at": NOW.isoformat()}
    session.commit()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    listing = schedule.version_listing(session, NOW)
    assert listing["current_version_id"] == "2.11.8"
    ids = {item["version_id"] for item in listing["items"]}
    assert "2.11.2" not in ids
    assert "2.11.9" in ids
    assert session.get(UspVersion, "2.11.1").version_meta["release"]["path"] == release_path


def test_renamed_knowledge_version_keeps_its_release_binding(session, tmp_path):
    path = write_release(tmp_path, "2.11.2", "2026-12-11")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    row = session.get(UspVersion, "2.11.2")
    row.version_id = "2.11.8"
    row.version_meta = {**row.version_meta, "origin": "manual", "previous_ids": ["2.11.2"]}
    session.commit()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    assert session.get(UspVersion, "2.11.2") is None
    assert session.get(UspVersion, "2.11.8").version_meta["release"]["path"] == path


def test_weekly_run_adds_a_future_row_and_keeps_history(session, tmp_path):
    write_release(tmp_path, "2.11.2", "2026-12-11")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    before = set(session.scalars(select(UspVersion.version_id)))
    monday = datetime(2026, 12, 14, 1, tzinfo=UTC)
    schedule.sync_versions(session, monday, tmp_path)
    session.commit()
    after = set(session.scalars(select(UspVersion.version_id)))
    assert len(after - before) == 1
    assert before <= after
    listing = schedule.version_listing(session, monday)
    assert listing["current_version_id"] == "2.11.3"
    assert next(item for item in listing["items"] if item["version_id"] == "2.11.2")["status"] == "历史"


def test_restart_catches_up_missed_weeks_without_duplicates(session, tmp_path):
    write_release(tmp_path, "2.11.2", "2026-12-11")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    later = datetime(2027, 2, 3, 4, tzinfo=UTC)
    schedule.sync_versions(session, later, tmp_path)
    session.commit()
    listing = schedule.version_listing(session, later)
    assert listing["current_version_id"] == "3.1.0"
    starts = {datetime.fromisoformat(row.version_meta["development_start"]) for row in session.scalars(select(UspVersion))}
    assert datetime(2027, 1, 11, 9, tzinfo=timezone(timedelta(hours=8))) in starts
    assert len({item["version_id"] for item in listing["items"]}) == len(listing["items"])


def test_release_reader_rejects_paths_outside_the_release_directory(tmp_path):
    (tmp_path / "private.md").write_text("不允许读取", encoding="utf-8")
    with pytest.raises(ValueError):
        releases().release_file(tmp_path, "private.md")
    with pytest.raises(ValueError):
        releases().release_file(tmp_path, "../private.md")


def test_automatic_release_import_stops_at_the_future_month_horizon(session, tmp_path):
    write_release(tmp_path, "2.11.2", "2026-12-11")
    write_release(tmp_path, "3.5.0", "2027-06-04")
    service().sync_versions(session, NOW, tmp_path)
    session.commit()
    assert session.get(UspVersion, "3.5.0") is None
    assert session.get(UspVersion, "3.0.0") is not None


def test_repeat_sync_cannot_promote_a_placeholder_to_an_out_of_window_release(session, tmp_path):
    write_release(tmp_path, "3.0.0", "2027-01-15")
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    before = {row.version_id: dict(row.version_meta) for row in session.scalars(select(UspVersion))}
    assert before["3.0.0"]["development_start"] == "2027-01-04T09:00:00+08:00"
    assert "release" not in before["3.0.0"]
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    after = {row.version_id: dict(row.version_meta) for row in session.scalars(select(UspVersion))}
    assert after == before


def test_legacy_alias_schedule_cannot_shadow_the_canonical_development_slot(session, tmp_path):
    write_release(tmp_path, "2.11.1", "2026-12-18")
    legacy_meta = {"origin": "knowledge", "development_start": "2026-12-07T09:00:00+08:00"}
    session.add_all([
        UspVersion(version_id="2.11.1", document_ids=["req-keep"], updated_by="editor"),
        UspVersion(version_id="v2.11.1", document_ids=[], updated_by="legacy", version_meta=legacy_meta),
    ])
    session.commit()
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    listing = schedule.version_listing(session, NOW)
    assert listing["current_version_id"] == "2.11.0"
    assert session.get(UspVersion, "2.11.0") is not None
    planned = next(item for item in listing["items"] if item["version_id"] == "2.11.1")
    assert planned["status"] == "计划中"
    assert planned["development_start"] == "2026-12-14T09:00:00+08:00"
    assert planned["release"]["date"] == "2026-12-18"
    assert session.get(UspVersion, "v2.11.1").version_meta == legacy_meta


def test_listing_keeps_canonical_metadata_when_legacy_alias_has_no_schedule(session):
    reference = {"date": "2026-12-18", "path": "team/USP/release_notes/版本历史/release.md"}
    session.add_all([
        UspVersion(version_id="2.11.1", document_ids=[], updated_by="editor", version_meta={"origin": "knowledge", "development_start": "2026-12-14T09:00:00+08:00", "release": reference}),
        UspVersion(version_id="v2.11.1", document_ids=[], updated_by="legacy"),
    ])
    session.commit()
    planned = service().version_listing(session, NOW)["items"][0]
    assert planned["status"] == "计划中"
    assert planned["development_start"] == "2026-12-14T09:00:00+08:00"
    assert planned["release"] == reference


@pytest.mark.parametrize("outside_folder", ["", "其他升级说明"])
def test_discovery_and_reader_are_limited_to_the_version_history_folder(tmp_path, outside_folder):
    expected = write_release(tmp_path, "2.11.2", "2026-12-11")
    folder = tmp_path / "team" / "USP" / "release_notes" / outside_folder
    folder.mkdir(parents=True, exist_ok=True)
    outside = folder / "2026-12-11 v2.11.2 其他说明.md"
    outside.write_text("不能作为版本历史", encoding="utf-8")
    records = releases().discover_releases(tmp_path)
    assert [record.path for record in records] == [expected]
    with pytest.raises(ValueError):
        releases().release_file(tmp_path, outside.relative_to(tmp_path).as_posix())


def test_previous_number_with_multiple_owners_fails_closed_before_release_binding(session, tmp_path):
    write_release(tmp_path, "2.11.0", "2026-12-11")
    for version_id, start in [("2.11.8", "2026-12-07T09:00:00+08:00"), ("2.11.9", "2026-12-14T09:00:00+08:00")]:
        session.add(UspVersion(version_id=version_id, document_ids=[], updated_by="editor", version_meta={"origin": "manual", "development_start": start, "previous_ids": ["2.11.0"]}))
    session.commit()
    with pytest.raises(ValueError, match="2.11.0"):
        service().sync_versions(session, NOW, tmp_path)
    assert all("release" not in row.version_meta for row in session.scalars(select(UspVersion)))


def test_previous_number_cannot_shadow_another_live_version(session, tmp_path):
    write_release(tmp_path, "2.11.0", "2026-12-11")
    session.add_all([
        UspVersion(version_id="2.11.8", document_ids=[], updated_by="editor", version_meta={"origin": "manual", "previous_ids": ["v2.11.0"]}),
        UspVersion(version_id="2.11.0", document_ids=["req-keep"], updated_by="editor"),
    ])
    session.commit()
    with pytest.raises(ValueError, match="2.11.0"):
        service().sync_versions(session, NOW, tmp_path)
    assert session.get(UspVersion, "2.11.0").document_ids == ["req-keep"]
    assert all("release" not in (row.version_meta or {}) for row in session.scalars(select(UspVersion)))


def test_version_index_prefers_canonical_settings_over_legacy_alias():
    canonical = UspVersion(version_id="2.11.0", document_ids=["req-keep"], updated_by="editor")
    legacy = UspVersion(version_id="v2.11.0", document_ids=[], updated_by="legacy")
    for rows in ([canonical, legacy], [legacy, canonical]):
        by_id, aliases = service().version_indexes(rows)
        assert by_id["2.11.0"] is canonical
        assert aliases == {}


def test_legacy_member_alias_protects_automatic_placeholder_from_cleanup(session, tmp_path):
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    row = session.get(UspVersion, "2.11.1")
    assert schedule.is_placeholder(row, {"v2.11.1"}) is False
    session.add(UspVersionMember(version_id="v2.11.1", role="测试", user_id="legacy-user", updated_by="legacy-editor"))
    current = session.get(UspVersion, "2.11.0")
    current.version_id = "2.11.8"
    current.version_meta = {**current.version_meta, "origin": "manual", "previous_ids": ["2.11.0"]}
    session.commit()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    assert session.get(UspVersion, "2.11.1") is not None
    assert session.get(UspVersionMember, ("v2.11.1", "测试", "legacy-user")) is not None


def test_manual_skip_remains_stable_after_canonical_cleanup_reveals_a_legacy_alias(session, tmp_path):
    schedule = service()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    reference = {"version_id": "2.11.1", "date": "2026-12-18", "path": "team/USP/release_notes/版本历史/legacy.md"}
    session.add(UspVersion(version_id="v2.11.1", document_ids=["req-legacy"], updated_by="legacy-editor", version_meta={"origin": "knowledge", "development_start": "2026-12-14T09:00:00+08:00", "release": reference}))
    current = session.get(UspVersion, "2.11.0")
    current.version_id = "2.11.8"
    current.version_meta = {**current.version_meta, "origin": "manual", "previous_ids": ["2.11.0"]}
    session.commit()
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    before = schedule.version_listing(session, NOW)
    assert before["current_version_id"] == "2.11.8"
    assert {item["version_id"] for item in before["items"] if item["status"] == "计划中"} == {"2.11.9", "2.11.10", "2.11.11", "3.0.0"}
    legacy = next(item for item in before["items"] if item["version_id"] == "2.11.1")
    assert legacy["development_start"] is None
    assert legacy["status"] == "历史"
    assert legacy["release"] == reference
    for attempt in range(3):
        schedule.sync_versions(session, NOW, tmp_path)
        session.commit()
        assert schedule.version_listing(session, NOW) == before
    assert session.get(UspVersion, "2.11.1") is None
    assert session.get(UspVersion, "v2.11.1").document_ids == ["req-legacy"]
    assert session.get(UspVersion, "v2.11.1").updated_by == "legacy-editor"
    write_release(tmp_path, "2.11.1", "2026-12-18")
    schedule.sync_versions(session, NOW, tmp_path)
    session.commit()
    listing = schedule.version_listing(session, NOW)
    assert listing["current_version_id"] == "2.11.8"
    assert {item["version_id"] for item in listing["items"] if item["status"] == "计划中"} == {"2.11.9", "2.11.10", "2.11.11", "3.0.0"}
    legacy_row = session.get(UspVersion, "v2.11.1")
    assert schedule.slot_for_row(legacy_row) is None
    legacy_row.version_meta = schedule.manual_metadata(legacy_row, NOW)
    assert schedule.slot_for_row(legacy_row).isoformat() == "2026-12-14T09:00:00+08:00"
