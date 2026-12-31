"""USP 功能表：版本变化沉淀与待归类候选。

功能目录长期存在，版本变化记录“某个功能在某个版本发生了什么”，
来源工单来自版本单关联的任务（或 Release 工作台已导入的来源数据）。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import inspect, or_, select
from sqlalchemy.exc import IntegrityError

from app.models.task import Task, TaskRelation, TaskType
from app.models.usp_feature import (
    UspFeature,
    UspFeatureCandidate,
    UspFeatureChange,
    UspFeatureChangeFeature,
    UspFeatureChangeSource,
    UspFeatureReview,
)
from app.models.usp_release_workbench import UspReleaseSourceItem
from app.modules.admin.services.usp_version_schedule import canonical_id


COMPLETED_SOURCE_STATUSES = {"已发布", "已修复", "resolved", "closed", "archived"}
CHANGE_TYPES = ("新增", "补全", "增强", "修复", "回归修复", "依赖变化", "功能变更")
MAX_CONTEXT_CHARS = 4000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _actor_name(actor) -> str:
    if not actor:
        return ""
    return str(actor.get("username") or actor.get("name") or actor.get("id") or "")


def _version_key(version_id: str):
    try:
        return tuple(int(part) for part in canonical_id(version_id).split("."))
    except (AttributeError, ValueError):
        return (0,)


def _task_status(task) -> str:
    status = getattr(task, "status", "")
    return status.value if hasattr(status, "value") else str(status or "")


def _task_source_type(task) -> str:
    task_type = getattr(task, "task_type", "")
    value = task_type.value if hasattr(task_type, "value") else str(task_type or "")
    if value == "requirement":
        return "requirement"
    if value in {"bug", "fix"}:
        return "bug"
    return value or "other"


def _has_table(db, name: str) -> bool:
    try:
        return inspect(db.get_bind()).has_table(name)
    except Exception:
        return False


def source_key(row: dict) -> str:
    return f"{row['source_type']}:{row['source_id']}"


def _source_snapshot(row: dict) -> dict:
    return {
        "source_type": row["source_type"],
        "source_id": str(row["source_id"]),
        "original_status": row.get("original_status") or row.get("status") or "",
        "source_title": (row.get("source_title") or row.get("title") or "")[:500],
        "task_id": row.get("task_id"),
        "archive_file": row.get("archive_file") or "",
    }


def version_work_orders(db, version_id: str) -> list[dict]:
    """版本单关联的工单；没有版本单时回退到 Release 工作台已导入的来源数据。"""
    version_id = canonical_id((version_id or "").strip())
    rows: list[dict] = []
    seen: set[str] = set()

    def add(row: dict):
        key = source_key(row)
        if key in seen:
            return
        seen.add(key)
        rows.append(row)

    release_tasks = [
        task for task in db.scalars(select(Task).where(Task.task_type == TaskType.RELEASE))
        if canonical_id(str((task.metadata_info or {}).get("release_version") or "")) == version_id
    ]
    if release_tasks:
        release_ids = [task.id for task in release_tasks]
        release_set = set(release_ids)
        links = db.execute(select(TaskRelation.source_task_id, TaskRelation.target_task_id).where(or_(
            TaskRelation.source_task_id.in_(release_ids),
            TaskRelation.target_task_id.in_(release_ids),
        )).order_by(TaskRelation.id)).all()
        related_ids = list(dict.fromkeys(
            target if source in release_set else source for source, target in links
        ))
        related_ids = [task_id for task_id in related_ids if task_id not in release_set]
        if related_ids:
            for task in db.scalars(select(Task).where(Task.id.in_(related_ids)).order_by(Task.id)):
                if task.task_type == TaskType.RELEASE:
                    continue
                add({
                    "source_type": _task_source_type(task),
                    "source_id": str(task.external_id or task.id),
                    "task_id": task.id,
                    "title": task.title or "",
                    "status": _task_status(task),
                    "platform": str((task.metadata_info or {}).get("platform") or ""),
                })

    if not rows and _has_table(db, "usp_release_source_items"):
        for item in db.scalars(select(UspReleaseSourceItem).where(
            UspReleaseSourceItem.product == "usp",
            UspReleaseSourceItem.version_id == version_id,
        ).order_by(UspReleaseSourceItem.id)):
            add({
                "source_type": item.source_type,
                "source_id": str(item.source_id),
                "task_id": None,
                "title": item.source_title or "",
                "status": item.source_status or "",
                "platform": item.platform_name or "",
                "archive_file": item.source_file or "",
            })
    return rows


def catalog(db) -> list[dict]:
    """已确认功能及其版本变化；仅返回 active 功能。"""
    features = list(db.scalars(
        select(UspFeature).where(UspFeature.status == "active").order_by(UspFeature.platform, UspFeature.name)
    ))
    items = {
        feature.feature_id: {
            "feature_id": feature.feature_id,
            "platform": feature.platform,
            "name": feature.name,
            "scope": feature.scope or "",
            "implementation_evidence": feature.implementation_evidence or "",
            "first_release_version": feature.first_release_version,
            "changes": [],
        }
        for feature in features
    }
    if not items:
        return []

    feature_ids = list(items)
    links = db.execute(select(
        UspFeatureChangeFeature.change_id,
        UspFeatureChangeFeature.feature_id,
        UspFeatureChangeFeature.role,
    ).where(UspFeatureChangeFeature.feature_id.in_(feature_ids))).all()
    change_ids = {change_id for change_id, _, _ in links}
    if not change_ids:
        return list(items.values())

    changes = {change.change_id: change for change in db.scalars(
        select(UspFeatureChange).where(UspFeatureChange.change_id.in_(change_ids))
    )}
    sources: dict[str, list[dict]] = defaultdict(list)
    for source in db.scalars(select(UspFeatureChangeSource).where(UspFeatureChangeSource.change_id.in_(change_ids))):
        sources[source.change_id].append({
            "source_type": source.source_type,
            "source_id": source.source_id,
            "original_status": source.original_status or "",
            "source_title": source.source_title or "",
            "task_id": source.task_id,
        })
    reviews = {review.change_id: review for review in db.scalars(
        select(UspFeatureReview).where(UspFeatureReview.change_id.in_(change_ids))
    )}
    for change_id, feature_id, role in links:
        change = changes.get(change_id)
        if change is None or feature_id not in items:
            continue
        change_sources = sources.get(change_id, [])
        completed = bool(change_sources) and all(
            source["original_status"] in COMPLETED_SOURCE_STATUSES for source in change_sources
        )
        review = reviews.get(change_id)
        items[feature_id]["changes"].append({
            "change_id": change.change_id,
            "version_id": change.version_id,
            "change_type": change.change_type,
            "summary": change.summary,
            "review_note": change.review_note or "",
            "feature_id": feature_id,
            "role": role,
            "sources": change_sources,
            "confirmed": bool(change.approved_by) and completed,
            "can_approve": completed,
            "review": None if review is None else {
                "decision": review.decision,
                "reviewer": review.reviewer,
                "note": review.note,
                "reviewed_at": review.reviewed_at,
            },
        })
    for item in items.values():
        item["changes"].sort(key=lambda entry: (_version_key(entry["version_id"]), entry["change_id"]), reverse=True)
    return list(items.values())


def save_feature(db, feature_id: str, fields: dict, *, create: bool, actor=None):
    now = _now()
    name = _actor_name(actor)
    try:
        if create:
            feature = UspFeature(
                feature_id=feature_id,
                platform=fields["platform"],
                name=fields["name"],
                scope=fields.get("scope") or "",
                implementation_evidence=fields.get("implementation_evidence") or "",
                first_release_version=fields.get("first_release_version") or None,
                status="active",
                created_by=name,
                created_at=now,
                updated_by=name,
                updated_at=now,
            )
            db.add(feature)
        else:
            feature = db.get(UspFeature, feature_id)
            if feature is None:
                raise HTTPException(404, "功能不存在")
            feature.platform = fields["platform"]
            feature.name = fields["name"]
            feature.scope = fields.get("scope") or ""
            if fields.get("implementation_evidence") is not None:
                feature.implementation_evidence = fields["implementation_evidence"]
            if fields.get("first_release_version") is not None:
                feature.first_release_version = fields["first_release_version"] or None
            feature.updated_by = name
            feature.updated_at = now
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "功能编号或同平台功能名称已存在") from None
    except HTTPException:
        db.rollback()
        raise


def _insert_change(db, change: dict, sources: list[dict], actor=None) -> str:
    feature_id = change["feature_id"]
    related = [item for item in change.get("related_feature_ids") or [] if item != feature_id]
    requested = list(dict.fromkeys([feature_id, *related]))
    existing = {item for item in db.scalars(select(UspFeature.feature_id).where(UspFeature.feature_id.in_(requested)))}
    if not set(requested).issubset(existing):
        raise HTTPException(422, "关联的功能不存在")
    if not sources:
        raise HTTPException(422, "至少需要一条来源工单")
    change_id = change.get("change_id") or uuid4().hex
    if db.get(UspFeatureChange, change_id) is not None:
        raise HTTPException(409, "版本变化已存在")
    now = _now()
    name = _actor_name(actor)
    db.add(UspFeatureChange(
        change_id=change_id,
        version_id=change["version_id"],
        change_type=change["change_type"],
        summary=change["summary"],
        review_note=change.get("review_note") or "",
        created_by=name,
        created_at=now,
    ))
    for index, item in enumerate(requested):
        db.add(UspFeatureChangeFeature(
            change_id=change_id, feature_id=item, role="primary" if index == 0 else "related",
        ))
    seen_sources = set()
    for source in sources:
        snapshot = _source_snapshot(source)
        key = (snapshot["source_type"], snapshot["source_id"])
        if key in seen_sources:
            continue
        seen_sources.add(key)
        db.add(UspFeatureChangeSource(
            change_id=change_id,
            source_type=snapshot["source_type"],
            source_id=snapshot["source_id"],
            original_status=snapshot["original_status"],
            source_title=snapshot["source_title"],
            archive_file=snapshot["archive_file"],
            task_id=snapshot["task_id"],
        ))
    db.flush()
    return change_id


def add_change(db, change: dict, sources: list[dict], actor=None) -> str:
    try:
        change_id = _insert_change(db, change, sources, actor)
        db.commit()
        return change_id
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "版本变化已存在或数据冲突") from None
    except HTTPException:
        db.rollback()
        raise


def review_change(db, change_id: str, decision: str, reviewer: str, note: str):
    change = db.get(UspFeatureChange, change_id)
    if change is None:
        raise HTTPException(404, "版本变化不存在")
    if change.approved_by or db.get(UspFeatureReview, change_id) is not None:
        raise HTTPException(409, "这条变化已审核，请刷新目录")
    sources = list(db.scalars(select(UspFeatureChangeSource).where(UspFeatureChangeSource.change_id == change_id)))
    if decision == "approved" and (
        not sources or any(source.original_status not in COMPLETED_SOURCE_STATUSES for source in sources)
    ):
        raise HTTPException(422, "来源工单尚未确认已发布或已修复，只能保留待审或退回")
    now = _now()
    db.add(UspFeatureReview(change_id=change_id, decision=decision, reviewer=reviewer, note=note, reviewed_at=now))
    if decision == "approved":
        change.approved_by = reviewer
        change.approved_at = now
        links = db.execute(select(UspFeatureChangeFeature.feature_id, UspFeatureChangeFeature.role).where(
            UspFeatureChangeFeature.change_id == change_id,
        )).all()
        for feature_id, role in links:
            feature = db.get(UspFeature, feature_id)
            if feature is None:
                continue
            if feature.status == "draft":
                feature.status = "active"
            if role == "primary" and change.change_type == "新增" and (
                not feature.first_release_version or _version_key(change.version_id) < _version_key(feature.first_release_version)
            ):
                feature.first_release_version = change.version_id
            feature.updated_by = reviewer
            feature.updated_at = now
    db.commit()


def _candidate_dict(candidate: UspFeatureCandidate) -> dict:
    return {
        "id": candidate.id,
        "version_id": candidate.version_id,
        "source_type": candidate.source_type,
        "source_id": candidate.source_id,
        "source_title": candidate.source_title or "",
        "source_status": candidate.source_status or "",
        "platform": candidate.platform or "",
        "status": candidate.status,
        "change_id": candidate.change_id,
        "feature_id": candidate.feature_id,
        "reason": candidate.reason or "",
        "created_at": candidate.created_at or "",
        "handled_by": candidate.handled_by or "",
        "handled_at": candidate.handled_at or "",
    }


def sync_candidates(db, version_id: str, actor=None, *, commit: bool = False) -> dict:
    version_id = canonical_id((version_id or "").strip())
    if not version_id:
        raise HTTPException(422, "版本号不能为空")
    existing_pairs = set(db.execute(select(
        UspFeatureCandidate.source_type, UspFeatureCandidate.source_id,
    ).where(UspFeatureCandidate.version_id == version_id)).all())
    covered_pairs = set()
    if _has_table(db, "usp_feature_change_sources"):
        covered_pairs = set(db.execute(
            select(UspFeatureChangeSource.source_type, UspFeatureChangeSource.source_id)
            .join(UspFeatureChange, UspFeatureChange.change_id == UspFeatureChangeSource.change_id)
            .where(UspFeatureChange.version_id == version_id)
        ).all())
    now = _now()
    created = 0
    skipped = 0
    for row in version_work_orders(db, version_id):
        if (row.get("status") or "") not in COMPLETED_SOURCE_STATUSES:
            continue
        pair = (row["source_type"], str(row["source_id"]))
        if pair in existing_pairs or pair in covered_pairs:
            skipped += 1
            continue
        db.add(UspFeatureCandidate(
            version_id=version_id,
            source_type=pair[0],
            source_id=pair[1],
            source_title=(row.get("title") or "")[:500],
            source_status=row.get("status") or "",
            platform=(row.get("platform") or "")[:100],
            status="pending",
            created_at=now,
        ))
        existing_pairs.add(pair)
        created += 1
    db.flush()
    if commit:
        db.commit()
    return {"version_id": version_id, "created": created, "skipped": skipped}


def sync_candidates_for_ticket(db, ticket) -> dict:
    meta = ticket.metadata_info or {}
    raw_version = meta.get("release_version")
    if not isinstance(raw_version, str) or meta.get("release_product", "usp") != "usp":
        return {"version_id": "", "created": 0, "skipped": 0}
    version_id = canonical_id(raw_version.strip())
    if not version_id:
        return {"version_id": "", "created": 0, "skipped": 0}
    return sync_candidates(db, version_id, commit=False)


def list_candidates(db, version_id: str | None = None) -> dict:
    statement = select(UspFeatureCandidate)
    if version_id:
        statement = statement.where(UspFeatureCandidate.version_id == canonical_id(version_id.strip()))
    rows = list(db.scalars(statement))
    rows.sort(key=lambda row: (row.status != "pending", -row.id))
    versions: dict[str, dict] = {}
    for row in db.scalars(select(UspFeatureCandidate)):
        entry = versions.setdefault(row.version_id, {"version_id": row.version_id, "pending": 0, "total": 0})
        entry["total"] += 1
        if row.status == "pending":
            entry["pending"] += 1
    return {
        "items": [_candidate_dict(row) for row in rows],
        "versions": sorted(versions.values(), key=lambda entry: _version_key(entry["version_id"]), reverse=True),
    }


def _pending_candidate(db, candidate_id: int) -> UspFeatureCandidate:
    candidate = db.get(UspFeatureCandidate, candidate_id)
    if candidate is None:
        raise HTTPException(404, "待归类工单不存在")
    if candidate.status != "pending":
        raise HTTPException(409, "这条工单已处理，请刷新后重试")
    return candidate


def assign_candidate(db, candidate_id: int, fields: dict, actor=None) -> dict:
    candidate = _pending_candidate(db, candidate_id)
    actor_name = _actor_name(actor)
    try:
        change_id = _insert_change(db, {
            "version_id": candidate.version_id,
            "change_type": fields["change_type"],
            "summary": fields["summary"],
            "review_note": fields.get("review_note") or "",
            "feature_id": fields["feature_id"],
            "related_feature_ids": fields.get("related_feature_ids") or [],
        }, [{
            "source_type": candidate.source_type,
            "source_id": candidate.source_id,
            "original_status": candidate.source_status,
            "source_title": candidate.source_title,
            "platform": candidate.platform,
        }], actor)
        candidate.status = "linked"
        candidate.change_id = change_id
        candidate.feature_id = fields["feature_id"]
        candidate.handled_by = actor_name
        candidate.handled_at = _now()
        db.commit()
        return {"change_id": change_id, "feature_id": fields["feature_id"], "candidate_id": candidate.id}
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "版本变化已存在或数据冲突") from None
    except HTTPException:
        db.rollback()
        raise


def create_feature_from_candidate(db, candidate_id: int, fields: dict, actor=None) -> dict:
    candidate = _pending_candidate(db, candidate_id)
    feature_id = fields["feature_id"]
    if db.get(UspFeature, feature_id) is not None:
        raise HTTPException(409, "功能编号已存在")
    duplicate = db.scalar(select(UspFeature).where(
        UspFeature.platform == fields["platform"], UspFeature.name == fields["name"],
    ))
    if duplicate is not None:
        raise HTTPException(409, "同平台功能名称已存在")
    now = _now()
    actor_name = _actor_name(actor)
    try:
        db.add(UspFeature(
            feature_id=feature_id,
            platform=fields["platform"],
            name=fields["name"],
            scope=fields.get("scope") or "",
            implementation_evidence=fields["implementation_evidence"],
            first_release_version=candidate.version_id,
            status="draft",
            created_by=actor_name,
            created_at=now,
            updated_by=actor_name,
            updated_at=now,
        ))
        db.flush()
        change_id = _insert_change(db, {
            "version_id": candidate.version_id,
            "change_type": "新增",
            "summary": fields.get("summary") or f"新增功能：{fields['name']}",
            "review_note": fields.get("review_note") or "",
            "feature_id": feature_id,
            "related_feature_ids": fields.get("related_feature_ids") or [],
        }, [{
            "source_type": candidate.source_type,
            "source_id": candidate.source_id,
            "original_status": candidate.source_status,
            "source_title": candidate.source_title,
            "platform": candidate.platform,
        }], actor)
        candidate.status = "created"
        candidate.change_id = change_id
        candidate.feature_id = feature_id
        candidate.handled_by = actor_name
        candidate.handled_at = _now()
        db.commit()
        return {"feature_id": feature_id, "change_id": change_id, "candidate_id": candidate.id}
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "功能编号或同平台功能名称已存在") from None
    except HTTPException:
        db.rollback()
        raise


def ignore_candidate(db, candidate_id: int, reason: str, actor=None) -> dict:
    candidate = _pending_candidate(db, candidate_id)
    candidate.status = "ignored"
    candidate.reason = reason or ""
    candidate.handled_by = _actor_name(actor)
    candidate.handled_at = _now()
    db.commit()
    return _candidate_dict(candidate)


def _pairs(text):
    value = text.casefold().replace(" ", "")
    return set(zip(value, value[1:]))


def _source_candidates(items, scopes, sources, version, links):
    """Rank separately so one long description cannot consume the catalog budget."""
    profiles = {}
    archived = defaultdict(list)
    for feature, _ in items:
        fid = feature.feature_id
        scope = (scopes.get(fid, feature.scope) or "").split("。资料：", 1)[0]
        profiles[fid] = (_pairs(feature.name), _pairs(scope), feature.platform)
        for kind, number, release in re.findall(
            r"(需求|Bug) #([0-9]+)（v?([0-9.]+)）", feature.implementation_evidence or ""
        ):
            if _version_key(release) == _version_key(version):
                archived[("requirement" if kind == "需求" else "bug", number)].append(fid)

    priorities = {}
    for source in sources:
        title = _pairs(source["title"])
        details = _pairs(source.get("description", ""))
        direct = archived.get((source["type"], source.get("_archive_id")), [])
        ranked = []
        for fid, (name, scope, platform) in profiles.items():
            hits = len(title & name)
            matches = len(title & scope)
            if not hits and matches < 2 and len(details & name) < 2:
                continue
            score = (3 * hits + min(3, len(details & name)) * .5) / max(3, len(name)) ** .5
            # Prefer a focused capability over a long issue title sharing generic terms.
            score *= .65 + hits / max(3, len(name))
            score += 2 * matches / max(8, len(scope)) ** .5
            if source.get("platform") == platform:
                score *= 1.45
            ranked.append((score, fid))
        ranked.sort(reverse=True)
        # Include a general owner if a highly specific catalog entry has only a partial match.
        if direct:
            ranked = []
        focused = [fid for _, fid in ranked if len(profiles[fid][0]) <= 9]
        candidates = list(dict.fromkeys([*direct, *(fid for _, fid in ranked[:3]), *focused[:4],
                                         *(fid for _, fid in ranked[3:6])]))
        links[source["id"]] = {"direct": direct, "candidates": candidates}
        for rank, fid in enumerate(candidates):
            priorities[fid] = min(priorities.get(fid, 1000), -1 if fid in direct else rank)
    return priorities


def release_context(db, version_id: str, source_text: str = "", *, budget=MAX_CONTEXT_CHARS, sources=(), links=None, coverage=None) -> list[dict]:
    """给 Release AI 生成用的已确认功能上下文；保持有界长度。

    只投影生成所需列，避免把审计字段带进模型上下文。
    """
    from app.modules.admin.services.usp_release_features import release_scopes

    target_key = _version_key(version_id) if version_id else (0,)
    if not all(inspect(db.connection()).has_table(model.__tablename__) for model in (
        UspFeature, UspFeatureChange, UspFeatureChangeFeature, UspFeatureChangeSource,
    )):
        return []
    if coverage is not None:
        coverage.update(status="complete", total=0)
    try:
        features = db.execute(select(
            UspFeature.feature_id, UspFeature.platform, UspFeature.name,
            UspFeature.scope, UspFeature.first_release_version, UspFeature.implementation_evidence,
        ).where(UspFeature.status == "active").order_by(UspFeature.platform, UspFeature.name)).all()
        if not features:
            return []
        feature_ids = [row.feature_id for row in features]
        change_rows = db.execute(select(
            UspFeatureChangeFeature.change_id, UspFeatureChangeFeature.feature_id,
            UspFeatureChange.version_id, UspFeatureChange.change_type,
            UspFeatureChange.summary, UspFeatureChange.approved_by,
        ).join(UspFeatureChange, UspFeatureChange.change_id == UspFeatureChangeFeature.change_id)
         .where(UspFeatureChangeFeature.feature_id.in_(feature_ids))).all()
        change_ids = {row.change_id for row in change_rows}
        source_rows = db.execute(select(
            UspFeatureChangeSource.change_id, UspFeatureChangeSource.original_status,
        ).where(UspFeatureChangeSource.change_id.in_(change_ids))).all()
    except Exception:
        if coverage is not None:
            raise
        return []
    sources_by_change: dict[str, list] = defaultdict(list)
    for row in source_rows:
        sources_by_change[row.change_id].append(row.original_status)
    changes_by_feature: dict[str, list] = defaultdict(list)
    for row in change_rows:
        statuses = sources_by_change.get(row.change_id, [])
        if not row.approved_by or not statuses or any(status not in COMPLETED_SOURCE_STATUSES for status in statuses):
            continue
        if _version_key(row.version_id) == (0,) or _version_key(row.version_id) >= target_key:
            continue
        changes_by_feature[row.feature_id].append(row)
    scopes = release_scopes(db, target_key)
    items = []
    for feature in features:
        if feature.first_release_version and _version_key(feature.first_release_version) == (0,):
            continue
        if feature.first_release_version and _version_key(feature.first_release_version) >= target_key:
            continue
        changes = sorted(changes_by_feature.get(feature.feature_id, []),
                         key=lambda row: (_version_key(row.version_id), row.change_id), reverse=True)[:3]
        items.append((feature, changes))
    query = source_text.casefold()
    lines = [_pairs(line) for line in query.splitlines()]

    def relevance(item):
        feature, changes = item
        name = _pairs(feature.name)
        scope = _pairs(scopes.get(feature.feature_id, feature.scope) or "")
        score = max(((3 * len(name & line) + len(scope & line)) / (1 + len(line)) ** .5
                     for line in lines), default=0)
        return (feature.name.casefold() in query, score, feature.platform.casefold() in query,
                _version_key(changes[0].version_id) if changes else (0,))

    items.sort(key=relevance, reverse=True)
    if sources and links is not None:
        priorities = _source_candidates(items, scopes, sources, version_id, links)
        items.sort(key=lambda item: priorities.get(item[0].feature_id, 1000))
    entries = []
    used = 2
    for feature, changes in items:
        entry = {
            "feature_id": feature.feature_id,
            "platform": feature.platform,
            "name": feature.name,
            "scope": (scopes.get(feature.feature_id, feature.scope) or "").split("。资料：", 1)[0][:160],
            "changes": [
                {"version_id": row.version_id, "change_type": row.change_type, "summary": row.summary[:120]}
                for row in changes
            ],
        }
        size = len(json.dumps(entry, ensure_ascii=False))
        if links is not None and not any(entry["feature_id"] in m["direct"] for m in links.values()):
            entry["scope"] = entry["scope"][:65]
        if len(entries) >= (125 if links is not None else 80):
            break
        if used + size > budget:
            continue
        entries.append(entry)
        used += size
    if coverage is not None:
        coverage.update(total=len(items), status="complete" if len(entries) == len(items) else "truncated")
    return entries
