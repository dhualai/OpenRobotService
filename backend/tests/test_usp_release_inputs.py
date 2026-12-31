"""Local-only MySQL contract and SQLite regressions. Never use an application schema."""
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from runpy import run_path
from threading import Barrier
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models.task import ArchiveReport
from app.models.usp_feature import UspFeature, UspFeatureChange, UspFeatureChangeFeature, UspFeatureChangeSource
from app.models.usp_release import RELEASE_TABLES, AnalysisItem, DeliveryScope, DeliverySource, ReleaseAnalysis
from app.modules.admin.services import usp_release_inputs as inputs
from backend.tests.test_usp_release_delivery import (
    V, Task, TaskType, TaskStatus, TaskRelation, NotificationOutbox, UspVersion,
    add, ai, generation, lab, link, start,
)

CATALOG = (UspFeature, UspFeatureChange, UspFeatureChangeFeature, UspFeatureChangeSource)


@pytest.fixture
def mysql_sessions():
    value = os.getenv("ORS_TEST_MYSQL_URL")
    if not value:
        pytest.skip("Set ORS_TEST_MYSQL_URL to a loopback test server without a schema")
    url = make_url(value)
    assert url.host == "127.0.0.1" and not url.database and url.drivername == "mysql+pymysql"
    assert set(url.query) <= {"ssl_disabled", "read_timeout"}
    schema = "ors_release_test_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as conn:
        print("MySQL", conn.exec_driver_sql("SELECT VERSION()").scalar())
        conn.exec_driver_sql(f"CREATE DATABASE {schema} CHARACTER SET utf8mb4")
    engine = create_engine(url.set(database=schema))
    try:
        with engine.begin() as conn:
            for model in (Task, TaskRelation, UspVersion, NotificationOutbox, ArchiveReport, *CATALOG):
                model.__table__.create(conn)
            migration = run_path(str(Path(__file__).parents[1] / "alembic/versions/d950e1a301bc_release_inputs.py"))
            with Operations.context(MigrationContext.configure(conn)):
                migration["upgrade"]()
            assert all(inspect(conn).has_table(m.__tablename__) for m in RELEASE_TABLES)
        sessions = sessionmaker(engine, autoflush=False)
        with sessions.begin() as db:
            db.add(Task(id=1590, title="版本单", description="", created_by="pm", task_type=TaskType.RELEASE,
                        status=TaskStatus.IN_PROGRESS, step_phase_round=4, curr_step_name="发布",
                        metadata_info={"release_version": V}))
            db.add(UspVersion(version_id=V, version_meta={}, updated_by="local"))
        yield sessions
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f"DROP DATABASE {schema}")
        admin.dispose()


def test_historical_cutoff_and_coverage(lab):
    sessions, _, _ = lab
    with sessions.begin() as db:
        assert inputs.historical_baseline(db, V, [])["status"] == "unavailable"
        for model in CATALOG:
            model.__table__.create(db.connection())
        assert inputs.historical_baseline(db, V, [])["total"] == 0
        for n in (9, 10, 11):
            db.add(UspFeature(feature_id=str(n), name=f"功能{n}", platform="调度", first_release_version=f"2.11.{n}"))
        db.flush()
        baseline = inputs.historical_baseline(db, "2.11.10", [])
        assert [item["feature_id"] for item in baseline["entries"]] == ["9"]
        assert baseline["status"] == "complete"
        assert inputs.historical_baseline(db, "2.11.10", [], budget=1)["status"] == "truncated"


@pytest.mark.parametrize("engine", ["sqlite", "mysql"])
@pytest.mark.asyncio
async def test_frozen_generation_and_reentry(engine, lab, request, monkeypatch):
    sessions = lab[0] if engine == "sqlite" else request.getfixturevalue("mysql_sessions")
    with sessions.begin() as db:
        if engine == "sqlite":
            ArchiveReport.__table__.create(db.connection())
        for i in range(1, 7):
            add(db, i, f"原始{i}", {"resolution_summary": "已确认", "resolution_gen_state": "confirmed"})
            link(db, 1590 if i < 6 else 5, i)
        link(db, 1590, 6)
        add(db, 7, "其他版本", {"usp_version": "9.0.0"})
        add(db, 8, "其他产品", {"ors_version": V})
        add(db, 9, "待定", {"usp_version_pending": True})
        add(db, 10, "未完成")
        for i in range(7, 11):
            link(db, 1590, i)
        db.flush()
        db.get(Task, 10).status = TaskStatus.IN_PROGRESS
        start(db)
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        first = meta["delivery_scope_id"]
        assert db.query(AnalysisItem).count() == 6
        assert {r.task_id: r.reason for r in db.scalars(select(DeliverySource)) if not r.evidence} == {
            7: "other_version", 8: "other_product", 9: "pending", 10: "not_delivered"}
        _, job = generation.claim_generation(db)
    with sessions.begin() as db:
        db.get(Task, 1).title = "后台更正"
        db.get(Task, 2).status = TaskStatus.IN_PROGRESS
        add(db, 11, "后加", {"usp_version": V})
    generate = AsyncMock(return_value={})
    monkeypatch.setattr(ai, "generate_from_sources", generate)
    with sessions() as db:
        result = await ai.generate_release_draft(db, None, V, ["1590"], job_token=job["token"])
        assert result["task_ids"] == ["1590", "1", "2", "3", "4", "5", "6"]
        assert generate.await_args.args[2][0]["title"] == "原始1"
        assert generate.await_args.args[2][0]["_resolution"] == "已确认"
    with sessions.begin() as db:
        task = db.get(Task, 1590)
        task.curr_step_name = "测试"
        generation.cancel_entry(db, task)
    with sessions.begin() as db:
        db.get(Task, 1590).curr_step_name = "发布"
        start(db)
    with sessions() as db:
        current = db.get(UspVersion, V).version_meta
        assert current["version_key"] == meta["version_key"]
        assert current["delivery_scope_id"] != first
        assert db.get(DeliveryScope, first).invalidated_at
        assert db.query(ReleaseAnalysis).count() == 2
        assert db.get(DeliverySource, (current["delivery_scope_id"], 11)).reason == "included"
        with pytest.raises(ValueError):
            inputs.load_inputs(db, meta, 1590, job["token"])


def test_mysql_rollback_and_concurrent_entry(mysql_sessions):
    sessions = mysql_sessions
    with pytest.raises(RuntimeError):
        with sessions.begin() as db:
            start(db)
            db.flush()
            raise RuntimeError("故障注入")
    with sessions() as db:
        assert not db.scalar(select(DeliveryScope))
        assert not db.scalar(select(NotificationOutbox))
        assert not db.get(UspVersion, V).version_meta
    barrier = Barrier(2)

    def enter(_):
        with sessions.begin() as db:
            barrier.wait(timeout=10)
            start(db)
            return db.get(UspVersion, V, with_for_update=True).version_meta["delivery_scope_id"]

    with ThreadPoolExecutor(2) as pool:
        assert len(set(pool.map(enter, range(2)))) == 1
    with sessions() as db:
        assert db.query(NotificationOutbox).count() == db.query(DeliveryScope).count() == 1
        scope = db.scalar(select(DeliveryScope))
        db.add(DeliveryScope(scope_id=uuid4().hex, version_key=scope.version_key, version_id=V,
                             handoff_id=scope.handoff_id, phase_round=4, task_id=1590, source_digest="x"))
        with pytest.raises(IntegrityError):
            db.flush()


def test_history_audit_does_not_infer_missing_evidence_or_rewrite_publications(lab):
    sessions, _, _ = lab
    state = {"published_at": "2026-12-01", "content": "历史稿",
             "catalog_changes": [{"change_id": "c1", "task_ids": ["1"], "feature_id": "f1",
                                  "base_scope": "原有功能", "scope_additions": ["本版新增"]}]}
    with sessions.begin() as db:
        for model in CATALOG:
            model.__table__.create(db.connection())
        db.get(UspVersion, V).version_meta = {"release_state": state, "manual": "保留"}
        db.add(UspFeature(feature_id="f1", platform="控制", name="停车", scope="原有功能和本版新增",
                          first_release_version="2.10.9"))
        db.flush()
        report = inputs.audit_history(db, V)
        assert report["evidence"] == "insufficient" and report["version_key"] is None
        assert not db.new and not db.dirty and not db.deleted
        assert inputs.historical_baseline(db, V, [])["entries"][0]["scope"] == "原有功能"
        db.add(UspFeatureChange(change_id="c1", version_id=V, change_type="增强", summary="调整", approved_by="pm"))
        db.add(UspFeatureChangeSource(change_id="c1", task_id=1, source_type="bug", source_id="1",
                                      original_status="resolved"))
        db.flush()
        result = inputs.audit_history(db, V, assign_key=True)
        assert result["evidence"] == "verified"
    with sessions.begin() as db:
        assert inputs.audit_history(db, V, assign_key=True) == result
        assert db.get(UspVersion, V).version_meta == {
            "release_state": state, "manual": "保留", "version_key": result["version_key"]}
        assert not db.scalar(select(NotificationOutbox))


def test_partial_migration_keeps_legacy_entry(lab):
    sessions, _, _ = lab
    with sessions.begin() as db:
        AnalysisItem.__table__.drop(db.connection())
        start(db)
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        assert "delivery_scope_id" not in meta
        assert meta["release_generation"]["status"] == "pending"
        assert db.query(NotificationOutbox).count() == 1


def test_frozen_catalog_rejects_later_sources_and_uses_entry_status(lab):
    from app.models.usp_feature import UspFeatureCandidate, UspFeatureReview
    from fastapi import HTTPException
    from app.modules.admin.services.usp_release_features import publish_catalog_changes

    sessions, _, _ = lab
    with sessions.begin() as db:
        for model in (*CATALOG, UspFeatureCandidate, UspFeatureReview):
            model.__table__.create(db.connection())
        db.add(UspFeature(feature_id="f1", platform="调度", name="停车", first_release_version="2.10.1"))
        add(db, 1, "已交付", {"usp_version": V})
        start(db)
        db.get(Task, 1).status = TaskStatus.IN_PROGRESS
        db.flush()
        row = db.get(UspVersion, V)
        suggestion = {"feature_id": "f1", "task_ids": ["1"], "bullet": "修复", "change_type": "修复"}
        result = publish_catalog_changes(db, row, "- 修复", [suggestion], [], {"username": "pm"}, {"1"})
        db.flush()
        assert result[0]["feature_id"] == "f1"
        assert db.scalar(select(UspFeatureChangeSource)).original_status == "resolved"
        with pytest.raises(HTTPException) as err:
            publish_catalog_changes(db, row, "- 修复", [{**suggestion, "task_ids": ["999"]}],
                                    [], {"username": "pm"}, {"999"})
        assert err.value.status_code == 422


@pytest.mark.asyncio
async def test_install_during_old_handoff_does_not_change_event(lab):
    from backend.tests.test_usp_release_handoff import NOW, handoff, ready

    sessions, sent, _ = lab
    with sessions.begin() as db:
        AnalysisItem.__table__.drop(db.connection())
        ready(db)
        start(db)
    with sessions.begin() as db:
        old = db.get(UspVersion, V).version_meta["release_handoff"]["id"]
        AnalysisItem.__table__.create(db.connection())
        add(db, 23, "历史交接补录", {"usp_version": V})
    await handoff.process_due(sessions, NOW)
    sent.assert_not_awaited()
    with sessions() as db:
        meta = db.get(UspVersion, V).version_meta
        assert meta["release_handoff"]["id"] == old
        assert meta["release_generation"]["status"] == "pending"
        assert not db.scalar(select(DeliveryScope))


def test_version_rename_preserves_scope_and_tampering_stops_generation(lab):
    sessions, _, _ = lab
    with sessions.begin() as db:
        add(db, 1, "原始标题", {"usp_version": V})
        start(db)
    with sessions() as db:
        _, job = generation.claim_generation(db)
    with sessions.begin() as db:
        db.get(UspVersion, V).version_id = "2.11.1"
    with sessions.begin() as db:
        meta = db.get(UspVersion, "2.11.1").version_meta
        scope = db.get(DeliveryScope, meta["delivery_scope_id"])
        assert scope.version_id == V and scope.version_key == meta["version_key"]
        sources, _ = inputs.load_inputs(db, meta, 1590, job["token"])
        assert sources[0]["title"] == "原始标题"
        db.get(DeliverySource, (scope.scope_id, 1)).evidence = {}
    with sessions() as db:
        with pytest.raises(ValueError, match="交付证据不完整"):
            inputs.load_inputs(db, meta, 1590, job["token"])
