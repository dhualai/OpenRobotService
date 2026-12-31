"""Editor-only attribution changes and immutable publication inputs."""
from datetime import datetime
from html import unescape
import re
from urllib.parse import unquote
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from app.models.usp_feature import UspFeature
from app.models.usp_release import DecisionLog, DeliverySource, Publication, ReconcileJob, ReleaseAnalysis, DeliveryScope
from app.modules.admin.services import usp_release_analysis as analysis
from app.modules.admin.services.usp_feature_catalog import _version_key
from app.modules.admin.services.usp_release_ai import REDACTIONS, _redact
from app.modules.admin.services.usp_release_inputs import digest

CUSTOMER_ONLY = re.compile(
    r"(?i)(?:\b(?:ORS|USP|BUG|TASK)[-#]+\d+|(?:工单|需求单|缺陷单)\s*#?\d+|"
    r"联系人|联系电话|客户名称|负责人[:：]|内网|\]\(\s*(?!#)|(?:href|src)\s*=|"
    r"(?:^|\s)#[0-9]{3,}|(?:^|\s)//[\w.-]+|/tasks/\d+|/admin/|\[REDACTED\])")
TESTED = re.compile(r"测试通过|验证通过|全量验证|无风险|零故障|全部通过")
ACTION = re.compile(r"(?:升级前必须|升级后必须|必须先|需先)[^。；\n]{1,120}")


def actions(sources):
    return sorted({a for source in sources.values() for k in ("_resolution", "_approved")
                   for a in ACTION.findall(source.get(k, ""))})


def validate(dev, customer, sources):
    for label, text in (("研发版", dev), ("客户版", customer)):
        value = unescape(unquote(text))
        if any(rule.search(value) for rule in REDACTIONS[:5]):
            raise HTTPException(422, f"{label}含凭据或密钥")
        if label == "客户版" and (CUSTOMER_ONLY.search(value) or _redact(value) != value):
            raise HTTPException(422, "客户版含链接、内部编号或联系方式")
        confirmed = " ".join(s.get(k, "") for s in sources.values() for k in ("_resolution", "_approved"))
        if any(term not in confirmed for term in TESTED.findall(value)):
            raise HTTPException(422, f"{label}存在无依据的测试结论")
    if any(step not in customer for step in actions(sources)):
        raise HTTPException(422, "客户版缺少必要升级操作，请核对功能简报")
    for a, b in (("仅支持单选", "支持多选"), ("无需重启", "必须重启")):
        if (a in dev and b in customer) or (b in dev and a in customer):
            raise HTTPException(422, "两版适用条件矛盾")


def changed_history(db, meta):
    """Only approved changes to earlier releases can invalidate later decisions."""
    scope = db.get(DeliveryScope, meta["delivery_scope_id"])
    rows = db.execute(select(Publication.version_id, DecisionLog.prior_assignment,
                             DecisionLog.target_assignment).join(
        DecisionLog, Publication.publication_id == DecisionLog.publication_id).where(
            DecisionLog.result == "applied", DecisionLog.decided_at >= scope.frozen_at,
            Publication.version_key != scope.version_key))
    affected = set()
    for version, before, after in rows:
        if (0,) < _version_key(version) < _version_key(scope.version_id) and before != after:
            affected.update(entry["feature_id"] for entry in (before, after) if entry.get("feature_id"))
    return affected


def view(db, meta):
    revision = db.get(ReleaseAnalysis, (meta["analysis_id"], meta["analysis_revision"]))
    sources = analysis.sources_for(db, meta)
    job = db.get(ReconcileJob, meta["publication_id"]) if meta.get("publication_id") else None
    exclusions = [{"id": str(sid), "reason": reason} for sid, reason in db.execute(
        select(DeliverySource.task_id, DeliverySource.reason).where(
            DeliverySource.scope_id == meta["delivery_scope_id"], DeliverySource.reason != "included",
            DeliverySource.reason.not_in(("blind_review", "other_product"))))]
    changed = changed_history(db, meta)
    overlay = meta.get("draft_attributions", {})
    pub = db.get(Publication, meta["publication_id"]) if job else None
    return {"draft_revision": digest(overlay), "has_draft": bool(overlay or meta.get("release_draft") or meta.get("customer_release_draft")),
            "can_review_published": bool(pub and pub.analysis_id == meta["analysis_id"]),
            "history_changed": bool(changed), "exclusions": exclusions, "analysis_id": meta["analysis_id"], "analysis_revision": meta["analysis_revision"],
            "publication_id": meta.get("publication_id"), "progress": job.progress if job else {},
            "status": job.status if job else "draft", "coverage": revision.baseline["status"],
            "items": [{**item, "draft": overlay.get(item["item_id"]), "can_create": sources[item["sources"][0]]["type"] == "requirement"}
                      for item in analysis.brief(db, meta)], "required_actions": actions(sources),
            "sources": {k: v["title"] for k, v in sources.items()},
            "evidence": {k: v.get("_resolution") or v.get("_approved") or v["title"] for k, v in sources.items()},
            "original": (meta.get("release_draft") or meta.get("release_state") or {}).get("item_text", {}),
            "features": [{k: f[k] for k in ("feature_id", "platform", "name", "scope")}
                         for f in revision.baseline["entries"]]}


def revise(db, row, body, actor):
    meta = row.version_meta
    if (not meta.get("evolution_enabled") or body.analysis_id != meta["analysis_id"]
            or body.analysis_revision != meta["analysis_revision"]
            or body.publication_id != meta.get("publication_id")
            or db.get(DeliveryScope, meta["delivery_scope_id"]).invalidated_at):
        raise HTTPException(409, "归属或发布版本已变化，请刷新后核对")
    item = next((i for i in analysis.items(db, meta) if i.item_id == body.item_id), None)
    if not item or not body.reason.strip():
        raise HTTPException(422, "请选择交付项并填写核对依据")
    if _redact(body.reason + " " + body.name + " " + body.platform) != body.reason + " " + body.name + " " + body.platform:
        raise HTTPException(422, "核对依据或功能名称含敏感信息")
    overlay = meta.get("draft_attributions", {})
    published = body.target == "published" or (
        body.target is None and body.publication_id and not overlay
        and not meta.get("release_draft") and not meta.get("customer_release_draft"))
    if published:
        pub = db.get(Publication, body.publication_id) if body.publication_id else None
        if not pub or pub.analysis_id != meta["analysis_id"]:
            raise HTTPException(409, "当前交付尚未发布")
    elif body.draft_revision != digest(overlay) and (overlay or body.draft_revision):
        raise HTTPException(409, "草稿归属已更新，请刷新")
    data = dict(item.attribution if published else overlay.get(item.item_id, item.attribution))
    source = analysis.sources_for(db, meta)[item.source_ids[0]]
    if body.decision == "assign_existing":
        feature = db.get(UspFeature, body.feature_id) if body.feature_id else None
        if (not feature or feature.status != "active" or
                (feature.first_release_version and _version_key(feature.first_release_version) > _version_key(row.version_id))):
            raise HTTPException(422, "目标功能不可用")
        data.update(feature_id=feature.feature_id, name=feature.name, platform=feature.platform,
                    kind="增强" if source["type"] == "requirement" else "修复")
        data.pop("provisional_id", None)
    elif body.decision == "create":
        if source["type"] != "requirement" or not body.name.strip() or not body.platform.strip():
            raise HTTPException(422, "只有需求可确认新建，须填写平台与功能名")
        data.update(name=body.name.strip(), platform=body.platform.strip(), kind="新增",
                    feature_id=None, provisional_id="N" + item.item_id)
    elif body.decision != "keep" or data.get("kind", item.classification) in ("pending", "待核对"):
        raise HTTPException(422, "请明确选择功能归属")
    data.update(reason=body.reason.strip(), reviewer=actor.get("username") or str(actor["id"]),
                delta=source.get("_resolution") or source.get("_approved") or source["title"])
    if not published:
        row.version_meta = {**meta, "draft_attributions": {**overlay, item.item_id: data}}
        return

    analysis.append_revision(db, row, {item.item_id: data}, manual=True)
    job = db.get(ReconcileJob, body.publication_id, with_for_update=True)
    job.status, job.lease_token, job.retry_at, job.attempts = "pending", None, None, 0
    job.progress = {**job.progress, "revision": row.version_meta["analysis_revision"]}


def publish(db, row, meta, record, customer, actor, request_id):
    scope = db.get(DeliveryScope, meta["delivery_scope_id"])
    if scope.invalidated_at or scope.version_key != meta["version_key"]:
        raise HTTPException(409, "交付清单已失效")
    sources = analysis.sources_for(db, meta)
    # AI writing rules apply only during generation. The editor owns the final text.
    overlay = meta.pop("draft_attributions", {})
    if overlay:
        analysis.append_revision(db, row, overlay, manual=True)
        meta["analysis_revision"] = row.version_meta["analysis_revision"]
    seq = meta.get("publication_seq", 0) + 1
    pid = uuid4().hex
    editions = {"development": record["content"], "customer": customer, "tip": record["tip"]}
    checks = {"scope_id": scope.scope_id, "revision": meta["analysis_revision"],
              "digest": digest(editions), "item_text": record.get("item_text", {}), "actions": actions(sources), "rules": 1}
    db.add(Publication(publication_id=pid, version_key=meta["version_key"], version_id=row.version_id,
                       seq=seq, request_id=request_id, scope_id=scope.scope_id, analysis_id=meta["analysis_id"],
                       analysis_revision=meta["analysis_revision"], editions=editions, validation=checks,
                       published_by=actor.get("username") or str(actor["id"]), published_at=datetime.utcnow()))
    db.add(ReconcileJob(publication_id=pid, status="pending", progress={"revision": meta["analysis_revision"]}))
    meta.update(publication_seq=seq, publication_id=pid)
    previous = (meta.get("release_state") or {}).get("catalog_changes", [])
    if previous:
        record["catalog_changes"] = previous
    record["publication_id"] = pid


def retry(db, row, publication_id):
    if not row.version_meta.get("evolution_enabled") or publication_id != row.version_meta.get("publication_id"):
        raise HTTPException(409, "发布已被新版替代")
    job = db.get(ReconcileJob, publication_id, with_for_update=True)
    if job.status == "failed":
        job.status, job.retry_at, job.attempts = "pending", None, 0
        job.error_kind = None
