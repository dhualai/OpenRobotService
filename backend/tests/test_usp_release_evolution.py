"""Synthetic orders, deterministic Agent replies and a loopback-only MySQL schema."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest
from sqlalchemy import select

from app.models.task import SystemConfig, TaskOperationLog
from app.models.usp_feature import UspFeature, UspFeatureCandidate, UspFeatureReview
from app.models.usp_release import ActiveChange, DecisionLog, Publication, ReconcileJob, RELEASE_TABLES
from app.modules.admin.api import usp
from app.modules.admin.services import usp_release_analysis as analysis, usp_release_reconcile as worker
from app.modules.admin.services.usp_release_review import validate
from backend.tests.test_usp_release_inputs import mysql_sessions, CATALOG
from backend.tests.test_usp_release_handoff import lab, EDITOR, start, TaskComment
from backend.tests.test_usp_release_delivery import V, Task, TaskStatus, TaskType, UspVersion, generation


@pytest.fixture
def agent(monkeypatch):
    calls = []

    async def complete(*, prompt, **kwargs):
        request = json.loads(prompt)
        op = request["operation"]
        calls.append(op)
        payload = request.pop("input")
        if op == "analyze":
            items = [dict(id=s["id"], name=s["title"], platform="调度", delta=s["title"],
                          independent=True, evidence_ref="title", reason="已交付且历史无匹配")
                     for s in payload["sources"]]
        elif op == "compose":
            items = [dict(item_id=i["item_id"], development=i["delta"], customer=i["delta"])
                     for i in payload["brief"]]
        else:
            items = [dict(item_id=i["item_id"], decision="review") for i in payload["items"]]
        return json.dumps({**request, "items": items})

    monkeypatch.setattr(analysis.llm_client, "get_llm_client", lambda: SimpleNamespace(complete=complete))
    return calls


def seed(sessions, monkeypatch):
    monkeypatch.setattr(generation, "SessionLocal", sessions)
    with sessions.begin() as db:
        for model in (*RELEASE_TABLES, *CATALOG, UspFeatureCandidate, UspFeatureReview,
                      TaskOperationLog, TaskComment, SystemConfig):
            model.__table__.create(db.connection(), checkfirst=True)
        db.add(UspFeature(feature_id="F08", platform="调度", name="任务列表", scope="保留人工说明",
                          first_release_version="2.10.9"))
        for n, title in enumerate(["库区筛选", "批量导出", "任务分组", "修复状态丢失", "修复排序", "修复超时"], 1):
            db.add(Task(id=n, title=title, created_by="pm", description="",
                        task_type=TaskType.REQUIREMENT if n <= 3 else TaskType.BUG,
                        status=TaskStatus.RESOLVED, metadata_info={"usp_version": V}))
        db.get(Task, 1590).assigned_to = EDITOR["username"]
        start(db)


def test_first_entry_enables_evolution_and_preserves_it_on_reentry(lab):
    sessions = lab[0]
    with sessions.begin() as db:
        for model in RELEASE_TABLES:
            model.__table__.create(db.connection(), checkfirst=True)
        row = db.get(UspVersion, V)
        row.version_meta = {"origin": "calendar", "configuration_locked": True,
                            "release_draft": {"content": "预先保存的草稿"}}
        start(db)
        first = row.version_meta
        assert first["evolution_enabled"] is True
        assert first["release_draft"]["content"] == "预先保存的草稿"
    with sessions.begin() as db:
        generation.cancel_entry(db, db.get(Task, 1590))
        start(db)
        current = db.get(UspVersion, V).version_meta
        assert current["evolution_enabled"] is True
        assert current["version_key"] == first["version_key"]
        assert current["delivery_scope_id"] != first["delivery_scope_id"]


@pytest.mark.parametrize("history", [
    {"release_state": {"published_at": "2026-12-01", "content": "原研发稿"}},
    {"customer_release_state": {"published_at": "2026-12-01", "content": "原客户稿"}},
    {"release_publications": [{"id": "history"}]},
    {"origin": "knowledge", "release": {"path": "team/USP/版本历史/旧版.md"}},
    {"release_handoff": {"id": "legacy", "round": 3, "task_id": 1590}},
])
def test_historical_versions_stay_on_original_path(lab, history):
    sessions = lab[0]
    with sessions.begin() as db:
        for model in RELEASE_TABLES:
            model.__table__.create(db.connection(), checkfirst=True)
        row = db.get(UspVersion, V)
        row.version_meta = dict(history)
        start(db)
        assert not row.version_meta.get("evolution_enabled")
        for key in history.keys() - {"release_handoff"}:
            assert row.version_meta[key] == history[key]
        assert not db.scalar(select(ReconcileJob))


def test_finishing_migration_does_not_switch_an_active_handoff(lab):
    sessions = lab[0]
    with sessions.begin() as db:
        start(db)
        before = db.get(UspVersion, V).version_meta
        assert not before.get("evolution_enabled")
    with sessions.begin() as db:
        for model in RELEASE_TABLES:
            model.__table__.create(db.connection(), checkfirst=True)
        start(db)
        assert db.get(UspVersion, V).version_meta == before


def publish(db, doc, customer=None):
    return usp.put_release(V, usp.ReleaseUpdate(
        revision=doc["revision"], content=doc.get("draft_content") or doc["content"], tip="",
        customer_content=customer or doc.get("customer_draft_content") or doc["customer_content"],
        publish=True, publish_customer=True), db, EDITOR)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["sqlite", "mysql"])
async def test_six_orders_publish_correct_republish(engine, lab, request, monkeypatch, agent):
    sessions = lab[0] if engine == "sqlite" else request.getfixturevalue("mysql_sessions")
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    assert agent == ["analyze", "compose"]
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        review = doc["evolution"]
        assert [i["kind"] for i in review["items"]] == ["新增"] * 3 + ["待核对"] * 3
        assert db.query(UspFeature).count() == 1
        assert "evolution" not in usp.get_release(V, db, {"permissions": []})
        with pytest.raises(HTTPException) as exc:
            publish(db, doc, " ")
        assert exc.value.status_code == 422
        assert not db.scalar(select(Publication))
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        saved = publish(db, doc)
        assert saved["completed_release_task_id"] == "1590"
        assert saved["evolution"]["status"] == "pending"
        assert db.query(UspFeature).count() == 1
    await worker.process_next(sessions)
    with sessions() as db:
        first = usp.get_release(V, db, EDITOR)
        rev = first["evolution"]
        assert rev["status"] == "needs_review"
        assert rev["progress"]["applied"] == 3
        assert db.query(ActiveChange).count() == 3
        body = usp.AttributionUpdate(analysis_id=rev["analysis_id"], analysis_revision=rev["analysis_revision"],
                                     publication_id=rev["publication_id"], item_id="1", decision="assign_existing",
                                     feature_id="F08", reason="任务列表新增筛选条件")
        usp.update_attribution(V, body, db, EDITOR)
        with pytest.raises(HTTPException) as exc:
            usp.update_attribution(V, body, db, EDITOR)
        assert exc.value.status_code == 409
        db.rollback()
    await worker.process_next(sessions)
    with sessions() as db:
        assert "库区筛选" in db.get(UspFeature, "F08").scope
        assert "保留人工说明" in db.get(UspFeature, "F08").scope
        second = publish(db, usp.get_release(V, db, EDITOR), "客户版第二次发布")
        assert "completed_release_task_id" not in second
        assert second["resolved_release_task_id"] == "1590"
        assert db.query(TaskComment).count() == 1
        assert db.query(Publication).count() == 2
        assert db.get(Publication, rev["publication_id"]).editions["customer"] == doc["customer_draft_content"]
        assert db.query(DecisionLog).count() >= 6
        page = usp.get_release_history(V, limit=1, db=db, actor=EDITOR)
        assert page["items"][0]["customer_content"] == "客户版第二次发布"
        assert page["next_before"] == rev["publication_id"]
        prior = usp.get_release_history(V, before=page["next_before"], db=db, actor=EDITOR)
        assert prior["items"][0]["customer_content"] == doc["customer_draft_content"]
        assert not prior["next_before"]
        from app.modules.admin.services.usp_release_inputs import historical_baseline
        baseline = historical_baseline(db, "2.11.1", [{"id": "1", "title": "多库区筛选", "description": "",
                                                        "type": "requirement"}])
        assert baseline["links"]["1"]["direct"] == ["F08"]
        assert any(e["feature_id"] == "F08" and "库区筛选" in e["scope"] for e in baseline["entries"])
        assert not any(e["name"] == "库区筛选" for e in baseline["entries"])
    lab[1].assert_not_awaited()


@pytest.mark.asyncio
async def test_supersession_expired_lease_and_retry(lab, monkeypatch, agent):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    now = datetime.utcnow()
    with sessions() as db:
        first = publish(db, usp.get_release(V, db, EDITOR))
    with sessions.begin() as db:
        pid, token = worker.claim(db, now)
    with sessions.begin() as db:
        _, newer = worker.claim(db, now + timedelta(minutes=6))
        worker.apply(db, pid, token, {}, now)
        assert not db.scalar(select(ActiveChange))
    with sessions() as db:
        second = publish(db, first, "第二版")
    with sessions.begin() as db:
        worker.apply(db, pid, newer, {}, now)
        assert db.get(ReconcileJob, pid).status == "superseded"
        assert not db.scalar(select(ActiveChange))
        latest = second["evolution"]["publication_id"]
        db.get(ReconcileJob, latest).status = "failed"
    with sessions() as db:
        assert usp.retry_publication(V, latest, db, EDITOR)["evolution"]["status"] == "pending"
        with pytest.raises(HTTPException) as exc:
            usp.retry_publication(V, pid, db, EDITOR)
        assert exc.value.status_code == 409


@pytest.mark.parametrize("customer", ["[帮助](http://intranet/abc)", "测试通过", "工单 ORS-81", "电话 13612345678",
                                       "token=internal", "升级说明", "![图片](/admin/usp)"])
def test_ai_writing_checks(customer):
    with pytest.raises(HTTPException):
        validate("研发说明", customer, {} if customer != "升级说明" else {"1": {"_resolution": "必须先备份数据库。"}})


def test_incomplete_search_never_creates():
    answer = dict(name="筛选", platform="调度", delta="增加条件", independent=True, reason="无匹配", evidence_ref="title")
    for status in ("unavailable", "truncated"):
        result = analysis.assess({"id": "1", "title": "筛选", "type": "requirement"},
                                 {"entries": [], "links": {}, "status": status}, answer)
        assert result["kind"] == "待核对"


@pytest.mark.asyncio
async def test_interrupted_writing_keeps_analysis_and_successful_items(lab, agent, monkeypatch):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    original = analysis.ask
    batches = []

    async def incomplete(operation, payload, instruction):
        replies = await original(operation, payload, instruction)
        if operation == "compose":
            batches.append([i["item_id"] for i in payload["brief"]])
            if len(batches) == 1:
                return replies[:-1]
            if len(batches) == 2:
                raise TimeoutError()
        return replies

    monkeypatch.setattr(analysis, "ask", incomplete)
    await generation.process_next_generation()
    with sessions.begin() as db:
        version = db.get(UspVersion, V)
        meta = version.version_meta
        assert meta["analysis_revision"] == 2 and len(meta["release_generation"]["written"]) == 5
        version.version_meta = {**meta, "release_generation": {**meta["release_generation"], "retry_at": 0}}
    await generation.process_next_generation()
    assert agent.count("analyze") == 1 and batches[1:] == [["6"], ["6"]]
    with sessions() as db:
        assert usp.get_release(V, db, EDITOR)["generation_status"] == "completed"


@pytest.mark.asyncio
async def test_mysql_concurrent_publication_and_recovery(mysql_sessions, monkeypatch, agent):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    sessions = mysql_sessions
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
    barrier = Barrier(2)

    def submit(_):
        with sessions() as db:
            usp.release_write_db(db)
            barrier.wait(timeout=8)
            try:
                publish(db, doc)
                return 200
            except HTTPException as exc:
                return exc.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, range(2))) == [200, 409]
    with sessions() as db:
        assert db.query(TaskComment).count() == db.query(ReconcileJob).count() == db.query(Publication).count() == 1
        pid = db.scalar(select(Publication.publication_id))
    original = worker.publish_catalog_changes

    def fail_after_writes(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError("模拟故障")

    monkeypatch.setattr(worker, "publish_catalog_changes", fail_after_writes)
    await worker.process_next(sessions)
    with sessions.begin() as db:
        job = db.get(ReconcileJob, pid)
        assert job.status == "pending" and job.attempts == 1
        assert db.query(UspFeature).count() == 1 and not db.scalar(select(ActiveChange))
        assert db.get(Task, 1590).status == TaskStatus.RESOLVED
        job.retry_at = None
    monkeypatch.setattr(worker, "publish_catalog_changes", original)
    await worker.process_next(sessions)
    with sessions() as db:
        assert db.query(ActiveChange).count() == 3
        assert db.query(TaskComment).count() == 1


@pytest.mark.asyncio
async def test_protocol_mismatch_is_rejected(monkeypatch):
    async def wrong(**kwargs):
        return '{"schema_version":1,"request_id":"stale","items":[]}'
    monkeypatch.setattr(analysis.llm_client, "get_llm_client", lambda: SimpleNamespace(complete=wrong))
    with pytest.raises(ValueError, match="协议"):
        await analysis.ask("analyze", {}, "test")


@pytest.mark.asyncio
async def test_manual_publication_recovers_analysis_without_modifying_editions(lab, monkeypatch, agent):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        doc["draft_content"] = "人工整理的研发说明"
        publish(db, doc, "人工整理的公开说明")
    assert agent == []
    await worker.process_next(sessions)
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        assert doc["content"] == "人工整理的研发说明"
        assert doc["customer_content"] == "人工整理的公开说明"
        assert doc["evolution"]["status"] == "needs_review"
        assert doc["evolution"]["analysis_revision"] == 2
        assert not db.scalar(select(ActiveChange))
        assert db.query(TaskComment).count() == 1
    assert agent == ["analyze"]


@pytest.mark.asyncio
async def test_edited_text_and_conflict_keep_previous_binding(lab, monkeypatch, agent):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions() as db:
        first = publish(db, usp.get_release(V, db, EDITOR))
    await worker.process_next(sessions)
    with sessions() as db:
        key = db.get(UspVersion, V).version_meta["version_key"]
        prior = db.get(ActiveChange, (key, "1")).change_id
        first["draft_content"] = "自由编辑后重新整理的说明"
        publish(db, first, "客户版也已修改")
    await worker.process_next(sessions)
    assert agent[-1] == "reconcile"
    with sessions() as db:
        assert db.get(ActiveChange, (key, "1")).change_id == prior
        assert db.query(UspFeature).count() == 4
        assert usp.get_release(V, db, EDITOR)["evolution"]["status"] == "needs_review"


@pytest.mark.asyncio
async def test_mysql_completion_failure_rolls_back_both_editions_and_queue(mysql_sessions, monkeypatch, agent):
    from sqlalchemy import text
    sessions = mysql_sessions
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions.begin() as db:
        db.execute(text("CREATE TRIGGER deny_completion BEFORE INSERT ON task_comments "
                        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='injected failure'"))
    from sqlalchemy.exc import DBAPIError
    with sessions() as db:
        with pytest.raises((DBAPIError, HTTPException)):
            publish(db, usp.get_release(V, db, EDITOR))
    with sessions() as db:
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        assert not db.scalar(select(ReconcileJob)) and not db.scalar(select(Publication))
        doc = usp.get_release(V, db, EDITOR)
        assert not doc["content"] and not doc["customer_content"] and doc["draft_content"]
        assert not db.scalar(select(TaskOperationLog))


def save_pair(db, doc):
    return usp.put_release(V, usp.ReleaseUpdate(
        revision=doc["revision"], content="仅保存研发草稿", customer_content="仅保存客户草稿", tip=""), db, EDITOR)


def reassign(db, doc, target, key="1"):
    info = doc["evolution"]
    return usp.update_attribution(V, usp.AttributionUpdate(
        analysis_id=info["analysis_id"], analysis_revision=info["analysis_revision"],
        draft_revision=info["draft_revision"], publication_id=info["publication_id"],
        target=target, item_id=key, decision="assign_existing", feature_id="F08", reason="人工确认"), db, EDITOR)


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["sqlite", "mysql"])
async def test_draft_during_calibration_only_takes_effect_on_republish(engine, lab, request, monkeypatch, agent):
    sessions = lab[0] if engine == "sqlite" else request.getfixturevalue("mysql_sessions")
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    now = datetime.utcnow()
    with sessions() as db:
        first = publish(db, usp.get_release(V, db, EDITOR))
    with sessions.begin() as db:
        pid, token = worker.claim(db, now)
    with sessions() as db:
        saved = save_pair(db, first)
        draft = reassign(db, saved, "draft")
        assert draft["evolution"]["analysis_revision"] == first["evolution"]["analysis_revision"]
        assert draft["revision"] != saved["revision"]
        assert db.get(ReconcileJob, pid).lease_token == token
        assert db.query(Publication).count() == 1
        assert not db.scalar(select(ActiveChange))
        with pytest.raises(HTTPException) as stale:
            reassign(db, saved, "draft")
        assert stale.value.status_code == 409
    with sessions.begin() as db:
        worker.apply(db, pid, token, {}, now)
        db.flush()
        assert db.get(ReconcileJob, pid).status == "needs_review"
        assert db.query(ActiveChange).count() == 3
        assert db.get(UspFeature, "F08").scope == "保留人工说明"
    with sessions() as db:
        reassign(db, usp.get_release(V, db, EDITOR), "published", "4")
    await worker.process_next(sessions)
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        assert doc["draft_content"] == "仅保存研发草稿"
        assert doc["evolution"]["items"][0]["draft"]["feature_id"] == "F08"
        scope = db.get(UspFeature, "F08").scope
        # Bug fixes are linked but do not expand the feature's capability description.
        assert scope == "保留人工说明"
        changes = db.get(UspVersion, V).version_meta["release_state"]["catalog_changes"]
        assert any(c["bullet"] == "修复状态丢失" and c["feature_id"] == "F08" for c in changes)
        second = publish(db, doc, "工单 ORS-123，验证通过，详见 /admin/usp")
        assert second["evolution"]["publication_id"] != pid
        assert second["customer_content"].startswith("工单 ORS-123")
        assert db.query(TaskComment).count() == 1
    await worker.process_next(sessions)
    with sessions() as db:
        assert "库区筛选" in db.get(UspFeature, "F08").scope
        assert db.query(Publication).count() == 2
        assert db.query(ReconcileJob).count() == 2
    lab[1].assert_not_awaited()


@pytest.mark.asyncio
async def test_draft_does_not_cancel_generation(lab, monkeypatch, agent):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    with sessions() as db:
        save_pair(db, usp.get_release(V, db, EDITOR))
        assert db.get(UspVersion, V).version_meta["release_generation"]["status"] == "pending"
        assert not db.scalar(select(ReconcileJob))
    await generation.process_next_generation()
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        assert doc["draft_content"] == "仅保存研发草稿"
        assert doc["customer_draft_content"] == "仅保存客户草稿"
        assert db.get(UspVersion, V).version_meta["release_generation"]["status"] == "completed"
        assert not db.scalar(select(Publication))
    assert agent == ["analyze", "compose"]


@pytest.mark.asyncio
async def test_fabricated_capability_never_reaches_writing_or_catalog(lab, monkeypatch, agent):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    original = analysis.ask

    async def fabricate(operation, payload, instruction):
        assert "跨国自动报税" not in str(payload)
        answers = await original(operation, payload, instruction)
        if operation == "analyze":
            answers[0].update(name="跨国自动报税", delta="跨国自动报税", evidence_ref="title")
        return answers

    monkeypatch.setattr(analysis, "ask", fabricate)
    await generation.process_next_generation()
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        assert doc["evolution"]["items"][0]["kind"] == "待核对"
        assert "跨国自动报税" not in str(doc)
        publish(db, doc)
    await worker.process_next(sessions)
    with sessions() as db:
        assert db.query(ActiveChange).count() == 2
        assert not db.scalar(select(UspFeature).where(UspFeature.name == "跨国自动报税"))


@pytest.mark.asyncio
@pytest.mark.parametrize("recover", [False, True])
async def test_mysql_history_failure_preserves_delivery(mysql_sessions, monkeypatch, agent, recover):
    from app.modules.admin.services import usp_release_inputs as inputs
    original = inputs.historical_baseline

    def failed(db, *args):
        db.connection().exec_driver_sql("SELECT * FROM missing_history_for_test")

    monkeypatch.setattr(inputs, "historical_baseline", failed)
    seed(mysql_sessions, monkeypatch)
    with mysql_sessions.begin() as db:
        db.get(Task, 1).title = "交接后修改"
    if recover:
        monkeypatch.setattr(inputs, "historical_baseline", original)
    await generation.process_next_generation()
    with mysql_sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        assert doc["evolution"]["sources"]["1"] == "库区筛选"
        assert doc["evolution"]["coverage"] == ("complete" if recover else "unavailable")
        publish(db, doc)
    await worker.process_next(mysql_sessions)
    with mysql_sessions() as db:
        assert db.query(ActiveChange).count() == (3 if recover else 0)
        assert db.get(Task, 1590).status != TaskStatus.IN_PROGRESS


@pytest.mark.asyncio
async def test_new_delivery_round_is_not_a_new_publication(lab, agent, monkeypatch):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions() as db:
        first = publish(db, usp.get_release(V, db, EDITOR))
        pid = first["evolution"]["publication_id"]
    with sessions.begin() as db:
        task = db.get(Task, 1590)
        generation.cancel_entry(db, task)
        task.status, task.curr_step_name = TaskStatus.IN_PROGRESS, "发布"
        db.get(Task, 1).title = "新一轮交付"
        start(db)
        current = db.get(UspVersion, V).version_meta
        assert current["publication_id"] == pid
        assert current["analysis_id"] != first["evolution"]["analysis_id"]
    await worker.process_next(sessions)
    with sessions() as db:
        assert db.get(ReconcileJob, pid).status == "needs_review"
        assert db.query(ActiveChange).count() == 3
        assert db.get(UspVersion, V).version_meta["analysis_id"] == current["analysis_id"]
        assert db.scalar(select(UspFeature).where(UspFeature.name == "库区筛选"))


@pytest.mark.asyncio
async def test_prepublication_review_is_staged_until_human_publish(lab, agent, monkeypatch):
    sessions = lab[0]
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions() as db:
        doc = usp.get_release(V, db, EDITOR)
        staged = reassign(db, doc, "draft")
        assert not db.scalar(select(ReconcileJob))
        assert not db.scalar(select(DecisionLog))
        assert db.get(UspFeature, "F08").scope == "保留人工说明"
        assert db.get(Task, 1590).status == TaskStatus.IN_PROGRESS
        with pytest.raises(HTTPException) as stale:
            publish(db, doc)
        assert stale.value.status_code == 409
        published = publish(db, staged)
        assert not published["evolution"]["items"][0]["draft"]
        assert published["evolution"]["items"][0]["feature_id"] == "F08"
    await worker.process_next(sessions)
    with sessions() as db:
        assert "库区筛选" in db.get(UspFeature, "F08").scope


@pytest.mark.parametrize("field", ["delta", "name", "related_feature_ids"])
def test_field_reference_does_not_prove_unrelated_claims(field):
    answer = dict(name="库区筛选", platform="调度", delta="库区筛选", independent=True,
                  reason="已交付", evidence_ref="title")
    answer[field] = ["F08"] if field == "related_feature_ids" else "跨国自动报税"
    baseline = {"status": "complete", "entries": [{"feature_id": "F08", "name": "开票管理"}],
                "links": {"1": {"candidates": ["F08"]}}}
    item = analysis.assess({"id": "1", "title": "库区筛选", "type": "requirement"}, baseline, answer)
    assert item["kind"] == "待核对" and "evidence_ref" not in item
    assert not item.get("related_feature_ids")


@pytest.mark.asyncio
@pytest.mark.parametrize("engine", ["sqlite", "mysql"])
async def test_update_only_changed_editions_with_full_history(engine, lab, request, monkeypatch, agent):
    sessions = lab[0] if engine == "sqlite" else request.getfixturevalue("mysql_sessions")
    seed(sessions, monkeypatch)
    await generation.process_next_generation()
    with sessions() as db:
        first = publish(db, usp.get_release(V, db, EDITOR))
        assert first["completed_release_task_id"] == "1590"
    await worker.process_next(sessions)
    for seq, (edit_dev, edit_customer, edit_tip) in enumerate([
        (False, True, False), (True, False, False), (False, False, True), (True, True, False),
    ], start=2):
        with sessions() as db:
            doc = usp.get_release(V, db, EDITOR)
            before = db.get(UspVersion, V).version_meta
            dev = doc["content"] + (" 新研发" if edit_dev else "")
            customer = doc["customer_content"] + (" 新客户" if edit_customer else "")
            tip = "新版提示" if edit_tip else doc["tip"]
            editor = {**EDITOR, "name": f"编辑{seq}"}
            draft = usp.put_release(V, usp.ReleaseUpdate(content=dev, tip=tip, customer_content=customer,
                                                        revision=doc["revision"]), db, editor)
            assert draft["published_at"] == doc["published_at"]
            assert draft["customer_published_at"] == doc["customer_published_at"]
            assert db.query(ReconcileJob).count() == seq - 1
            body = usp.ReleaseUpdate(content=dev, tip=tip, customer_content=customer, publish=True,
                                     publish_customer=True, revision=draft["revision"])
            result = usp.put_release(V, body, db, editor)
            after = db.get(UspVersion, V).version_meta
            assert result.get("completed_release_task_id") is None
            assert result["resolved_release_task_id"] == "1590"
            assert result["draft_content"] is None and result["customer_draft_content"] is None
            for field in ("head", "published_at", "updated_at", "updated_by_name"):
                assert (before["release_state"][field] != after["release_state"][field]) == (edit_dev or edit_tip)
            if not edit_dev and not edit_tip:
                assert before["release_state"] == after["release_state"]
            if edit_customer:
                for field in ("head", "published_at"):
                    assert before["customer_release_state"][field] != after["customer_release_state"][field]
            else:
                assert before["customer_release_state"] == after["customer_release_state"]
            latest = db.get(Publication, result["evolution"]["publication_id"])
            assert latest.seq == seq
            assert latest.editions == {"development": dev, "customer": customer, "tip": tip}
            assert db.query(Publication).count() == db.query(ReconcileJob).count() == seq
            assert db.query(TaskComment).count() == db.query(TaskOperationLog).count() == 1
            with pytest.raises(HTTPException) as exc:
                usp.put_release(V, body.model_copy(update={"revision": result["revision"]}), db, editor)
            assert exc.value.status_code == 409 and "最新版本" in exc.value.detail
            assert db.get(UspVersion, V).version_meta == after
            assert db.query(Publication).count() == db.query(ReconcileJob).count() == seq
        await worker.process_next(sessions)
        with sessions() as db:
            assert db.get(ReconcileJob, result["evolution"]["publication_id"]).status in ("applied", "needs_review")
    lab[1].assert_not_awaited()
