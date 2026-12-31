"""Freeze the entry evidence once, under the ticket and version locks."""
from datetime import datetime
from hashlib import sha256
import json
import logging
from uuid import uuid4

from sqlalchemy import inspect, or_, select

from app.models.task import ArchiveReport, Task, TaskStatus
from app.models.usp_feature import UspFeatureChange, UspFeatureChangeFeature, UspFeatureChangeSource
from app.models.usp_version import UspVersion
from app.models.usp_release import AnalysisItem, DeliveryScope, DeliverySource, ReleaseAnalysis
from app.modules.admin.services import usp_feature_catalog as catalog
from app.modules.admin.services import usp_release_ai as ai
from app.modules.admin.services.usp_weekly_release import release_scope


def digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def historical_baseline(db, version, sources, budget=11800):
    coverage = {"status": "unavailable", "total": None}
    links = {}
    text = "\n".join(f"{s['title']} {s['description']}" for s in sources)
    entries = catalog.release_context(db, version, text, budget=budget, sources=sources,
                                      links=links, coverage=coverage)
    if sources and coverage["status"] != "unavailable":
        # A prior approved primary binding outranks name or token similarity.
        history = {}
        for sid, fid, version_id, status in db.execute(select(
            UspFeatureChangeSource.task_id, UspFeatureChangeFeature.feature_id,
            UspFeatureChange.version_id, UspFeatureChangeSource.original_status,
        ).join_from(UspFeatureChangeSource, UspFeatureChange,
                    UspFeatureChange.change_id == UspFeatureChangeSource.change_id)
         .join(UspFeatureChangeFeature, UspFeatureChangeFeature.change_id == UspFeatureChange.change_id)
         .where(UspFeatureChangeSource.task_id.in_([int(s["id"]) for s in sources]),
                UspFeatureChangeFeature.role == "primary", UspFeatureChange.approved_by.is_not(None))):
            if (status in catalog.COMPLETED_SOURCE_STATUSES
                    and (0,) < catalog._version_key(version_id) < catalog._version_key(version)):
                history.setdefault(str(sid), set()).add(fid)
        for sid, matches in history.items():
            link = links.setdefault(sid, {"candidates": []})
            link["direct"] = sorted(matches)
            link["candidates"] = list(dict.fromkeys([*sorted(matches), *link["candidates"]]))
    background = ai.changes.background(db, version, entries, [s["title"] for s in sources], ai._redact,
                                       include_current=False)
    # Normalize integer step IDs before hashing so MySQL JSON round trips keep the digest stable.
    background["steps"] = {str(k): v for k, v in background["steps"].items()}
    return {**coverage, "entries": entries, "links": links, "background": background}


def audit_history(db, version_id, *, assign_key=False):
    """Reconcile selected published versions without recreating evidence from live tickets.

    Dry run by default. Only the immutable identity can be added, in the caller's transaction.
    """
    if catalog._version_key(version_id) == (0,):
        raise ValueError("需要明确的 USP 版本号")
    row = db.get(UspVersion, version_id, with_for_update=assign_key, populate_existing=assign_key)
    if row is None:
        raise ValueError("版本不存在")
    meta = dict(row.version_meta or {})
    state = meta.get("release_state") or {}
    if not state.get("published_at") or state.get("sync_pending"):
        raise ValueError("仅可核对已发布的版本")
    if assign_key and not meta.get("version_key"):
        meta["version_key"] = uuid4().hex
        row.version_meta = meta
    baseline = historical_baseline(db, version_id, [])
    entries = state.get("catalog_changes") or []
    expected = {e["change_id"]: set(map(str, e.get("task_ids", []))) for e in entries}
    actual = {}
    if expected and baseline["status"] != "unavailable":
        for cid, sid, status in db.execute(select(
            UspFeatureChangeSource.change_id, UspFeatureChangeSource.task_id, UspFeatureChangeSource.original_status,
        ).join(UspFeatureChange, UspFeatureChange.change_id == UspFeatureChangeSource.change_id).where(
            UspFeatureChange.version_id == version_id, UspFeatureChange.approved_by.is_not(None),
            UspFeatureChange.change_id.in_(expected),
        )):
            if sid is not None and status in catalog.COMPLETED_SOURCE_STATUSES:
                actual.setdefault(cid, set()).add(str(sid))
    unmatched = sorted(cid for cid, ids in expected.items() if not ids or actual.get(cid) != ids)
    return {"version_key": meta.get("version_key"), "baseline_revision": digest(baseline),
            "baseline_status": baseline["status"], "unmatched_changes": unmatched,
            "evidence": "verified" if expected and not unmatched else "insufficient"}


def _reason(row):
    if row.ors is not None:
        return "other_product"
    if row.status == TaskStatus.DRAFT:
        return "draft"
    if row.pending:
        return "pending"
    if not row.can_inherit:
        return "other_version"
    if row.status not in ai.COMPLETED_STATUSES:
        return "not_delivered"
    return "included"


def _records(db, version, ticket_id, scope_id):
    scope = release_scope(version, ticket_id, audit=True)
    meta = Task.metadata_info
    rows = db.execute(select(
        Task.id, Task.status, Task.task_type, Task.title, Task.description, Task.source, Task.external_id,
        meta["ors_version"].as_string().label("ors"), meta["usp_version_pending"].as_boolean().label("pending"),
        meta["resolution_summary"].as_string().label("summary"),
        meta["resolution_gen_state"].as_string().label("state"), scope.c.can_inherit,
    ).join(scope, Task.id == scope.c.id).order_by(Task.id)).all()
    ids = [row.id for row in rows if _reason(row) == "included"]
    approved = {}
    protected = set()
    if ids and inspect(db.connection()).has_table(ArchiveReport.__tablename__):
        protected = set(db.scalars(select(ArchiveReport.task_id).where(
            ArchiveReport.task_id.in_(ids), ArchiveReport.reviewer.is_not(None),
            or_(ArchiveReport.submit_status != "approved", ArchiveReport.submit_status.is_(None)),
        )))
        for sid, point in db.execute(select(ArchiveReport.task_id, ArchiveReport.value_point).where(
            ArchiveReport.task_id.in_(ids), ArchiveReport.submit_status == "approved",
        ).order_by(ArchiveReport.id.desc())):
            if point and point.strip():
                approved.setdefault(sid, ai._source_text(point, 400))
    for row in rows:
        reason = "blind_review" if row.id in protected else _reason(row)
        evidence = {}
        if reason == "included":
            evidence = dict(id=str(row.id), title=ai._source_text(row.title, ai.MAX_TITLE_CHARS),
                            description=ai._source_text(row.description, ai.MAX_DESCRIPTION_CHARS),
                            status=row.status.value, type=row.task_type.value)
            if row.id in approved:
                evidence["_approved"] = approved[row.id]
            if isinstance(row.summary, str) and row.summary.strip() and row.state in (None, "", "confirmed"):
                evidence["_resolution"] = ai._source_text(row.summary, 800)
            if row.external_id and row.source == "zentao":
                evidence["_archive_id"] = str(row.external_id)
        yield DeliverySource(scope_id=scope_id, task_id=row.id, source_type=row.task_type.value,
                             original_status=row.status.value, reason=reason, evidence=evidence)


def invalidate(db, meta):
    if meta.get("delivery_scope_id"):
        scope = db.get(DeliveryScope, meta["delivery_scope_id"])
        if not scope:
            raise ValueError("无法定位原交付清单")
        if not scope.invalidated_at:
            scope.invalidated_at = datetime.utcnow()
        if (meta.get("release_generation") or {}).get("status") in {"running", "pending"}:
            meta["release_generation"] = {"status": "superseded", "task_id": str(scope.task_id)}


def freeze(db, version, ticket, meta):
    invalidate(db, meta)
    # 只在首次交接时选择流程。知识库历史稿、已发布版本和旧交接沿用原路径。
    # 预建版本单、配置锁定或提前保存草稿均不代表已经发布。
    if "evolution_enabled" not in meta and not any(meta.get(key) for key in (
        "release", "release_state", "customer_release_state", "release_publications",
        "release_handoff", "delivery_scope_id", "release_generation", "publication_seq",
    )):
        from app.models.usp_release import RELEASE_TABLES
        schema = inspect(db.connection())
        if all(schema.has_table(model.__tablename__) for model in RELEASE_TABLES):
            meta["evolution_enabled"] = True
    # A new round cannot amend the previous round's publication.
    meta.pop("draft_attributions", None)
    meta.pop("manual_editions", None)
    version_key = meta.setdefault("version_key", uuid4().hex)
    scope_id, analysis_id, event_id = uuid4().hex, uuid4().hex, uuid4().hex
    records = list(_records(db, version, ticket.id, scope_id))
    sources = [r.evidence for r in records if r.reason == "included"]
    fingerprint = digest(sources)
    # Keep the delivery snapshot even when optional historical tables are unavailable.
    try:
        with db.begin_nested():
            baseline = historical_baseline(db, version.version_id, sources)
    except Exception:
        logging.getLogger(__name__).warning("历史基线读取失败，生成时重试 version=%s", version.version_id, exc_info=True)
        baseline = {"status": "unavailable", "total": None, "entries": [], "links": {},
                    "background": {"history": {}, "steps": {}}}
    db.add(DeliveryScope(scope_id=scope_id, version_key=version_key, version_id=version.version_id,
                         handoff_id=event_id, task_id=ticket.id, phase_round=ticket.step_phase_round,
                         source_digest=fingerprint))
    db.add_all(records)
    db.add(ReleaseAnalysis(analysis_id=analysis_id, analysis_revision=1, version_key=version_key,
                           scope_id=scope_id, handoff_id=event_id, source_digest=fingerprint,
                           baseline_revision=digest(baseline), baseline=baseline, prompt_version="usp-input-v1"))
    for source in sources:
        sid = source["id"]
        db.add(AnalysisItem(analysis_id=analysis_id, analysis_revision=1, item_id=sid,
                            classification="pending", source_ids=[sid],
                            attribution=baseline["links"].get(sid, {})))
    meta.update(delivery_scope_id=scope_id, analysis_id=analysis_id, analysis_revision=1,
                release_entry_id=event_id)
    return fingerprint


def load_inputs(db, meta, ticket_id, token):
    job = meta.get("release_generation") or {}
    scope = db.get(DeliveryScope, meta["delivery_scope_id"])
    analysis = db.get(ReleaseAnalysis, (meta["analysis_id"], meta["analysis_revision"]))
    if (not scope or scope.invalidated_at or not analysis or scope.task_id != ticket_id
            or not token or job.get("token") != token or job.get("status") != "running"
            or scope.handoff_id != (meta.get("release_handoff") or {}).get("id")
            or scope.scope_id != analysis.scope_id or scope.version_key != meta["version_key"]
            or analysis.baseline_revision != digest(analysis.baseline)):
        raise ValueError("发布交接或基线失效")
    sources = list(db.scalars(select(DeliverySource.evidence).where(
        DeliverySource.scope_id == scope.scope_id, DeliverySource.reason == "included",
    ).order_by(DeliverySource.task_id)))
    if digest(sources) != scope.source_digest or analysis.source_digest != scope.source_digest:
        raise ValueError("交付证据不完整")
    return sources, analysis.baseline
