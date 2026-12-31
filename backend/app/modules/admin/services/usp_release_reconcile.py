"""Leased publication reconciliation. No notification or ticket writes."""
import asyncio
from datetime import datetime, timedelta
import logging
from uuid import uuid4

from httpx import TransportError
from sqlalchemy import and_, inspect, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError

from app.core.db import SessionLocal
from app.models.usp_feature import UspFeature
from app.models.usp_release import ActiveChange, DecisionLog, ItemResult, Publication, ReconcileJob, ReleaseAnalysis
from app.models.usp_version import UspVersion
from app.modules.admin.services import usp_release_analysis as analysis
from app.modules.admin.services.usp_release_features import publish_catalog_changes
from app.modules.admin.services.usp_feature_catalog import _version_key

log = logging.getLogger(__name__)


def claim(db, now):
    if not inspect(db.connection()).has_table(ReconcileJob.__tablename__):
        return None
    job = db.scalar(select(ReconcileJob).where(or_(
        and_(ReconcileJob.status == "pending", or_(ReconcileJob.retry_at.is_(None), ReconcileJob.retry_at <= now)),
        and_(ReconcileJob.status == "running", ReconcileJob.lease_until <= now),
    )).order_by(ReconcileJob.retry_at, ReconcileJob.publication_id).limit(1).with_for_update(skip_locked=True))
    if not job:
        return None
    if job.attempts >= 3:
        job.status, job.error_kind = "failed", "LeaseExpired"
        return None
    job.status = "running"
    job.attempts += 1
    job.lease_token = uuid4().hex
    job.lease_until = now + timedelta(minutes=5)
    return job.publication_id, job.lease_token


def _version(db, pub, lock=False):
    stmt = select(UspVersion).where(UspVersion.version_meta["version_key"].as_string() == pub.version_key)
    return db.scalar(stmt.with_for_update() if lock else stmt)


def _valid(job, token, now):
    return job.status == "running" and job.lease_token == token and job.lease_until > now


def publication_inputs(row, pub, job):
    return {**row.version_meta, "analysis_id": pub.analysis_id,
            "analysis_revision": job.progress["revision"], "delivery_scope_id": pub.scope_id}


async def differences(sessions, pid):
    with sessions() as db:
        pub = db.get(Publication, pid)
        row = _version(db, pub)
        if not row or row.version_meta.get("publication_id") != pid:
            return {}
        meta = publication_inputs(row, pub, db.get(ReconcileJob, pid))
        original = pub.validation.get("item_text", {})
        changed = []
        work = analysis.items(db, meta)
        missing = [i.item_id for i in work if i.classification == "pending" and not i.manual_revision]
        if missing:
            sources = analysis.sources_for(db, meta)
            baseline = db.get(ReleaseAnalysis, (meta["analysis_id"], meta["analysis_revision"])).baseline
        for item in work:
            old = original.get(item.item_id)
            if not old or item.manual_revision:
                continue
            if any(old[k] and old[k] not in pub.editions[k] for k in ("development", "customer")):
                changed.append({"item_id": item.item_id, "original": old, "assignment": {k: v for k, v in item.attribution.items() if k != "reviewer"}})
        editions = pub.editions
    if missing:
        # Manual publication may have completed before analysis. Recover suggestions only.
        proposals = await analysis.analyze([sources[k] for k in missing], baseline)
        return {"_proposals": proposals, **{i["item_id"]: "终稿变化，需核对归属" for i in changed}}
    if not changed:
        return {}
    if sum(len(str(v)) for v in editions.values()) > 18000:
        return {i["item_id"]: "长文映射需人工核对" for i in changed}
    from app.modules.admin.services.usp_release_ai import _redact
    answers = await analysis.ask("reconcile", {"items": changed, "editions": {k: _redact(v) for k, v in editions.items()}},
        "仅判断原条目在终稿中的含义。逐项返回 item_id、decision（keep 或 review）、quote（终稿原句）。"
        "纯润色可保留，删除、无法定位、条件或能力改变均需核对。")
    result = {}
    for item in changed:
        matches = [a for a in answers if a.get("item_id") == item["item_id"]]
        answer = matches[0] if len(matches) == 1 else {}
        quote = answer.get("quote")
        if (answer.get("decision") != "keep" or not isinstance(quote, str) or not quote.strip()
                or quote not in editions["development"]):
            result[item["item_id"]] = "终稿变化，需核对归属"
    return result


def apply(db, pid, token, conflicts, now):
    pub = db.get(Publication, pid)
    row = _version(db, pub, lock=True)
    job = db.get(ReconcileJob, pid, with_for_update=True)
    if not _valid(job, token, now):
        return
    if row and row.version_meta.get("publication_seq", 0) > pub.seq:
        job.status = "superseded"
        return
    if not row or row.version_meta.get("publication_id") != pid or row.version_meta.get("publication_seq") != pub.seq:
        raise ValueError("正式发布指针不一致")
    meta = publication_inputs(row, pub, job)
    proposals = conflicts.pop("_proposals", {})
    if proposals:
        meta["analysis_revision"] = analysis.append_revision(db, row, proposals, base=meta)
        conflicts.update({k: "人工补稿，需核对建议" for k in proposals})
    state = dict(meta["release_state"])
    previous = state.get("catalog_changes", [])
    old = {tuple(sorted(e["task_ids"])): e for e in previous}
    suggestions, accepted, unresolved, unchanged = [], {}, {}, {}
    sources = analysis.sources_for(db, meta)
    from app.modules.admin.services.usp_release_review import changed_history
    affected = changed_history(db, meta)
    baseline = db.get(ReleaseAnalysis, (meta["analysis_id"], meta["analysis_revision"])).baseline
    work = analysis.items(db, meta)
    for item in work:
        key, data = item.item_id, item.attribution
        if key in conflicts or item.classification not in ("新增", "增强", "修复"):
            unresolved[key] = conflicts.get(key) or data.get("reason") or "等待人工归属"
            continue
        if not item.manual_revision and not analysis.grounded(sources[item.source_ids[0]], baseline, data):
            unresolved[key] = "缺少对应交付证据"
            continue
        if not item.manual_revision and key not in pub.validation.get("item_text", {}):
            unresolved[key] = "人工补稿缺少对应条目"
            continue
        target = data.get("feature_id")
        if not item.manual_revision and affected and (not target or target in affected):
            unresolved[key] = "历史依据已更新，请核对"
            continue
        prior = old.get(tuple(sorted(item.source_ids)))
        if target:
            feature = db.get(UspFeature, target, with_for_update=True)
            if (not feature or feature.status != "active" or
                    (feature.first_release_version and _version_key(feature.first_release_version) > _version_key(row.version_id))):
                unresolved[key] = "历史依据已更新"
                continue
        else:
            existing = db.scalar(select(UspFeature).where(
                UspFeature.platform == data["platform"], UspFeature.name == data["name"]).with_for_update())
            if existing:
                if not prior or prior["feature_id"] != existing.feature_id:
                    unresolved[key] = "同名功能已存在，请核对能力范围"
                    continue
                target = existing.feature_id
            if any(not s["feature_id"] and (s["name"], s["platform"]) == (data["name"], data["platform"])
                   for s in suggestions):
                unresolved[key] = "同名能力需要核对"
                continue
        bullet = data["delta"].strip()[:500]
        if (prior and target == prior["feature_id"] and prior["bullet"] == bullet
                and set(prior.get("related_feature_ids", [])) == set(data.get("related_feature_ids", []))):
            unchanged[tuple(sorted(item.source_ids))] = prior
            continue
        suggestions.append(dict(bullet=bullet, name=data["name"], platform=data["platform"],
                                change_type=item.classification, task_ids=item.source_ids, feature_id=target,
                                related_feature_ids=data.get("related_feature_ids", []), scope_additions=[bullet]))
        accepted[tuple(sorted(item.source_ids))] = item
    # Preserve unrelated historical contributions and pending assignments verbatim.
    replace = [e for k, e in old.items() if k in accepted]
    preserved = [e for e in previous if e not in replace]
    applied = []
    if suggestions:
        applied = publish_catalog_changes(
            db, row, "\n".join("- " + s["bullet"] for s in suggestions), suggestions, replace,
            {"username": pub.published_by}, set(sources), preserved=preserved, scope_id=pub.scope_id)
        if len(applied) != len(suggestions):
            raise ValueError("功能变更未完整写入")
    projected = {**unchanged, **{tuple(sorted(e["task_ids"])): e for e in applied}}
    for item in work:
        key = item.item_id
        outcome = "needs_review" if key in unresolved else "applied"
        result = db.get(ItemResult, (pid, key))
        if not result:
            result = ItemResult(publication_id=pid, item_id=key)
            db.add(result)
        result.status, result.attempts = outcome, job.attempts
        result.error_kind = "conflict" if key in unresolved else None
        revision = meta["analysis_revision"]
        if result.decision_rev == revision:
            continue
        result.decision_rev = revision
        ids = tuple(sorted(item.source_ids))
        target = projected.get(ids)
        if target:
            db.merge(ActiveChange(version_key=pub.version_key, item_id=key, change_id=target["change_id"],
                                  publication_id=pid, decision_rev=revision))
        db.add(DecisionLog(publication_id=pid, item_id=key, decision_rev=revision,
                           prior_assignment=old.get(ids, {}), target_assignment=target or {},
                           evidence={"scope": pub.scope_id, "source_ids": item.source_ids},
                           reason=unresolved.get(key) or item.attribution.get("reason", ""),
                           operator=item.attribution.get("reviewer") or pub.published_by,
                           result=outcome, decided_at=now))
    state["catalog_changes"] = preserved + applied
    row.version_meta = {**row.version_meta, "release_state": state}
    job.status = "needs_review" if unresolved else "applied"
    job.progress = {"revision": meta["analysis_revision"], "applied": len(projected), "conflicts": unresolved}
    job.error_kind = job.lease_token = None


async def process_next(sessions=SessionLocal):
    with sessions.begin() as db:
        claimed = claim(db, datetime.utcnow())
    if not claimed:
        return
    pid, token = claimed
    try:
        conflicts = await asyncio.wait_for(differences(sessions, pid), timeout=180)
        with sessions.begin() as db:
            apply(db, pid, token, conflicts, datetime.utcnow())
    except Exception as error:
        with sessions.begin() as db:
            job = db.get(ReconcileJob, pid, with_for_update=True)
            if not _valid(job, token, datetime.utcnow()):
                return
            retryable = isinstance(error, (TimeoutError, ConnectionError, TransportError, OperationalError, IntegrityError))
            job.error_kind = type(error).__name__
            job.status = "failed"
            if retryable and job.attempts < 3:
                job.status = "pending"
                job.retry_at = datetime.utcnow() + timedelta(seconds=60 if job.attempts == 1 else 300)
            log.warning("Release 校准失败 publication=%s kind=%s", pid, job.error_kind)


async def loop():
    while True:
        try:
            await process_next()
        except Exception:
            log.exception("Release 校准队列读取失败")
        await asyncio.sleep(10)
