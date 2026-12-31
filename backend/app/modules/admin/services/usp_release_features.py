"""Project reviewed Release changes into the USP feature catalog."""

import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, inspect, select, update

from app.models.task import Task, TaskStatus, TaskType
from app.models.usp_release import DeliverySource
from app.models.usp_feature import (
    UspFeature, UspFeatureCandidate, UspFeatureChange, UspFeatureChangeFeature,
    UspFeatureChangeSource, UspFeatureReview,
)
from app.models.usp_version import UspVersionSettings
from app.modules.admin.services import usp_feature_catalog as catalog


MAX_CHANGES = 100


class ReleaseFeatureChange(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    bullet: str = Field(min_length=1, max_length=500)
    task_ids: list[str] = Field(min_length=1, max_length=100)
    feature_id: str | None = Field(default=None, max_length=64)
    related_feature_ids: list[str] = Field(default_factory=list, max_length=20)
    name: str = Field(default="", max_length=120)
    platform: str = Field(default="", max_length=100)
    change_type: str = Field(max_length=32)
    scope_additions: list[str] = Field(default_factory=list, max_length=20)


def release_bullets(content):
    return {line.strip()[2:].strip() for line in content.splitlines() if line.strip().startswith("- ")}


def parse_suggestions(values, content, source_ids, feature_ids, redact):
    if not isinstance(values, list) or len(values) > MAX_CHANGES:
        return []
    bullets = release_bullets(content)
    changes = []
    used_sources = set()
    for value in values:
        try:
            change = ReleaseFeatureChange.model_validate(value)
        except ValidationError:
            continue
        change.bullet = redact(change.bullet)
        ids = set(change.task_ids)
        if (change.bullet not in bullets or change.change_type not in catalog.CHANGE_TYPES
                or not ids <= source_ids or ids & used_sources
                or (change.feature_id and change.feature_id not in feature_ids)
                or not set(change.related_feature_ids) <= feature_ids):
            continue
        change.name = redact(change.name)
        change.platform = redact(change.platform)
        change.scope_additions = [redact(scope) for scope in change.scope_additions]
        if "[REDACTED]" not in " ".join([change.name, change.platform, *change.scope_additions]):
            changes.append(change.model_dump())
        used_sources.update(ids)
    return changes


def _change_key(version_id, feature_id, change_type, task_ids):
    value = json.dumps([version_id, feature_id, change_type, sorted(set(task_ids))], ensure_ascii=False)
    return sha256(value.encode()).hexdigest()


def _publication_history(db, excluding=None):
    snapshots = UspVersionSettings.version_meta["release_state"]["catalog_changes"]
    statement = select(UspVersionSettings.version_id, snapshots)
    if excluding is not None:
        statement = statement.where(UspVersionSettings.version_id != excluding)
    return [(catalog._version_key(version_id), changes) for version_id, changes in db.execute(statement) if changes]


def _scope(entries, base):
    scope = base
    seen = set(base.splitlines())
    for entry in entries:
        for addition in entry["scope_additions"]:
            if addition not in seen:
                scope = "\n".join(filter(None, (scope, addition)))
                seen.add(addition)
    return scope


def release_scopes(db, target_key):
    if not inspect(db.connection()).has_table(UspVersionSettings.__tablename__):
        return {}
    snapshots = sorted(_publication_history(db), key=lambda item: item[0])
    base = {}
    earlier = {}
    for version, entries in snapshots:
        for entry in entries:
            feature_id = entry["feature_id"]
            base.setdefault(feature_id, entry["base_scope"])
            if version < target_key:
                earlier.setdefault(feature_id, []).append(entry)
    return {feature_id: _scope(earlier.get(feature_id, []), scope) for feature_id, scope in base.items()}


def rename_published_changes(db, meta, previous_version, version_id):
    entries = (meta.get("release_state") or {}).get("catalog_changes", [])
    if not entries:
        return
    ids = [entry["change_id"] for entry in entries]
    created_ids = [entry["feature_id"] for entry in entries if entry["change_type"] == "新增"]
    db.execute(update(UspFeatureChange).where(UspFeatureChange.change_id.in_(ids)).values(version_id=version_id))
    db.execute(update(UspFeatureCandidate).where(UspFeatureCandidate.change_id.in_(ids)).values(version_id=version_id))
    db.execute(update(UspFeature).where(UspFeature.feature_id.in_(created_ids),
                                       UspFeature.first_release_version == previous_version)
               .values(first_release_version=version_id))


def _source_candidates(db, version_id, sources):
    existing = {(candidate.source_type, candidate.source_id): candidate for candidate in db.scalars(
        select(UspFeatureCandidate).where(UspFeatureCandidate.version_id == version_id,
                                         UspFeatureCandidate.source_id.in_([source["source_id"] for source in sources]))
    )}
    for source in sources:
        identity = (source["source_type"], source["source_id"])
        candidate = existing.get(identity)
        if candidate is None:
            candidate = UspFeatureCandidate(version_id=version_id, source_type=identity[0], source_id=identity[1],
                                            source_title=source["title"], source_status=source["status"],
                                            status="pending", created_at=catalog._now())
            db.add(candidate)
            existing[identity] = candidate
        if candidate.status == "pending":
            yield candidate


def publish_catalog_changes(db, row, content, suggestions, previous, actor, trusted, *, preserved=(), scope_id=None):
    """Use fixed evidence for scoped releases and live sources for legacy publications."""
    from app.modules.admin.services.usp_release_ai import COMPLETED_STATUSES, _visible_tasks

    if not suggestions and not previous:
        return []
    version_id = catalog.canonical_id(row.version_id)
    base_scopes = {entry["feature_id"]: entry["base_scope"] for entry in [*preserved, *previous]}
    bullets = release_bullets(content)
    reviewer = catalog._actor_name(actor)
    now = catalog._now()
    published = []
    used_sources = set()
    source_targets = {}
    scope_id = scope_id or (row.version_meta or {}).get("delivery_scope_id")
    frozen = {}
    if scope_id:
        for record in db.scalars(select(DeliverySource).where(
            DeliverySource.scope_id == scope_id, DeliverySource.reason == "included",
        )):
            frozen[record.task_id] = SimpleNamespace(
                id=record.task_id, title=record.evidence["title"], external_id=record.evidence.get("_archive_id"),
                task_type=TaskType(record.source_type), status=TaskStatus(record.original_status),
            )
    for suggestion in suggestions:
        change = ReleaseFeatureChange.model_validate(suggestion)
        task_ids = set(change.task_ids)
        if change.bullet not in bullets or task_ids & used_sources or change.change_type not in catalog.CHANGE_TYPES:
            continue
        if any(not value.isascii() or not value.isdigit() or not 0 < int(value) < 2**63 for value in task_ids):
            continue
        expected = {int(value) for value in task_ids}
        columns = (Task.id, Task.external_id, Task.title, Task.task_type, Task.status)
        if scope_id:
            if not expected <= frozen.keys():
                raise HTTPException(422, "来源不属于本轮发布清单")
            if not task_ids <= trusted:
                visible = set(db.scalars(_visible_tasks(actor, Task.id).where(Task.id.in_(expected))))
                if visible != expected:
                    raise HTTPException(403, "无权使用所选来源")
            tasks = [frozen[i] for i in sorted(expected)]
        else:
            statement = select(*columns) if task_ids <= trusted else _visible_tasks(actor, *columns)
            tasks = list(db.execute(statement.where(Task.id.in_(expected)).with_for_update(of=Task)))
        if {task.id for task in tasks} != expected or any(
            task.status not in COMPLETED_STATUSES or task.task_type == TaskType.RELEASE for task in tasks
        ):
            # A previously published source is historical evidence, even if the ticket is later reopened.
            previous_entries = [entry for entry in previous if entry["task_ids"] == sorted(task_ids)
                                and entry["bullet"] == change.bullet]
            if not previous_entries:
                raise HTTPException(422, "功能变化的来源工单未完成或不可访问，请重新生成或移除对应正文条目")
            published.extend(previous_entries)
            used_sources.update(task_ids)
            continue
        feature = db.get(UspFeature, change.feature_id, with_for_update=True) if change.feature_id else None
        sources = [{"source_type": catalog._task_source_type(task), "source_id": str(task.external_id or task.id),
                    "task_id": task.id, "status": catalog._task_status(task), "title": task.title or ""} for task in tasks]
        used_sources.update(task_ids)
        candidates = list(_source_candidates(db, version_id, sources))
        bug_only = all(catalog._task_source_type(task) == "bug" for task in tasks)
        if not change.feature_id and change.change_type == "新增" and change.name and change.platform and not bug_only:
            feature = db.scalar(select(UspFeature).where(UspFeature.platform == change.platform,
                                                         UspFeature.name == change.name).with_for_update())
            if feature is None:
                feature = UspFeature(feature_id=uuid4().hex, platform=change.platform, name=change.name,
                                     scope="", status="active", first_release_version=version_id,
                                     created_by=reviewer, created_at=now)
                db.add(feature)
                db.flush()
            elif feature.first_release_version != version_id:
                change.change_type = "增强"
        if feature and feature.status == "draft" and feature.first_release_version == version_id and change.change_type == "新增":
            feature.status = "active"
        if feature is None or feature.status != "active":
            continue
        if change.change_type == "新增" and feature.first_release_version != version_id:
            change.change_type = "增强"
        change_type = "修复" if bug_only and change.change_type not in {"修复", "回归修复"} else change.change_type
        related = list(db.scalars(select(UspFeature.feature_id).where(
            UspFeature.feature_id.in_(change.related_feature_ids), UspFeature.status == "active",
        )))
        previous_entry = next((entry for entry in previous if entry["feature_id"] == feature.feature_id
                               and entry["task_ids"] == sorted(task_ids) and entry["change_type"] == change_type), None)
        key = previous_entry["change_id"] if previous_entry else _change_key(version_id, feature.feature_id, change_type, task_ids)
        saved = db.get(UspFeatureChange, key)
        if saved is None:
            catalog._insert_change(db, {"change_id": key, "version_id": version_id, "change_type": change_type,
                                       "summary": change.bullet, "feature_id": feature.feature_id,
                                       "related_feature_ids": related}, sources, actor)
            saved = db.get(UspFeatureChange, key)
            db.add(UspFeatureReview(change_id=key, decision="approved", reviewer=reviewer, reviewed_at=now))
        else:
            saved.summary = change.bullet
            db.execute(delete(UspFeatureChangeFeature).where(UspFeatureChangeFeature.change_id == key,
                                                            UspFeatureChangeFeature.role == "related"))
            for feature_id in set(related) - {feature.feature_id}:
                db.add(UspFeatureChangeFeature(change_id=key, feature_id=feature_id, role="related"))
        saved.approved_by = reviewer
        saved.approved_at = now
        scope_additions = [] if change_type in {"修复", "回归修复"} else list(dict.fromkeys(
            scope.strip() for scope in change.scope_additions if scope.strip() and len(scope.strip()) <= 500
        ))
        published.append({**change.model_dump(), "feature_id": feature.feature_id, "change_type": change_type,
                          "related_feature_ids": related, "task_ids": sorted(task_ids), "change_id": key,
                          "base_scope": base_scopes.setdefault(feature.feature_id, feature.scope or ""),
                          "scope_additions": scope_additions})
        source_targets.update({(source["source_type"], source["source_id"]): (key, feature.feature_id) for source in sources})
        for candidate in candidates:
            candidate.status = "linked"
            candidate.feature_id = feature.feature_id
            candidate.change_id = key
            candidate.handled_by = reviewer
            candidate.handled_at = now

    removed = {entry["change_id"] for entry in previous} - {entry["change_id"] for entry in published}
    if removed:
        db.execute(delete(UspFeatureReview).where(UspFeatureReview.change_id.in_(removed)))
        db.execute(delete(UspFeatureChangeSource).where(UspFeatureChangeSource.change_id.in_(removed)))
        db.execute(delete(UspFeatureChangeFeature).where(UspFeatureChangeFeature.change_id.in_(removed)))
        db.execute(delete(UspFeatureChange).where(UspFeatureChange.change_id.in_(removed)))
        for candidate in db.scalars(select(UspFeatureCandidate).where(UspFeatureCandidate.change_id.in_(removed))):
            change_id, feature_id = source_targets.get((candidate.source_type, candidate.source_id), (None, None))
            candidate.status = "linked" if change_id else "pending"
            candidate.change_id = change_id
            candidate.feature_id = feature_id
            candidate.handled_by = reviewer if change_id else ""
            candidate.handled_at = now if change_id else ""
    feature_ids = {entry["feature_id"] for entry in [*published, *previous]}
    locked_features = list(db.scalars(select(UspFeature).where(UspFeature.feature_id.in_(feature_ids))
                                      .order_by(UspFeature.feature_id).with_for_update()))
    history = sorted(_publication_history(db, excluding=version_id), key=lambda item: item[0])
    previous_scopes = {}
    for _, entries in history:
        for entry in entries:
            previous_scopes.setdefault(entry["feature_id"], entry["base_scope"])
    base_scopes.update(previous_scopes)
    for entry in published:
        entry["base_scope"] = base_scopes[entry["feature_id"]]
    old_entries = [entry for _, entries in history for entry in entries] + previous + list(preserved)
    history.append((catalog._version_key(version_id), [*preserved, *published]))
    all_entries = [entry for _, entries in sorted(history, key=lambda item: item[0]) for entry in entries]
    for feature in locked_features:
        feature_id = feature.feature_id
        entries = [entry for entry in all_entries if entry["feature_id"] == feature_id]
        previous_entries = [entry for entry in old_entries if entry["feature_id"] == feature_id]
        base = base_scopes[feature_id]
        previous_scope = set(_scope(previous_entries, base).splitlines())
        next_scope = _scope(entries, base).splitlines()
        # Keep manual catalog edits and only apply the changed Release-owned scope lines.
        removed_scope = previous_scope - set(next_scope)
        current = [line for line in (feature.scope or "").splitlines() if line not in removed_scope]
        feature.scope = "\n".join(dict.fromkeys([*current, *(line for line in next_scope if line not in previous_scope)]))
        feature.updated_by = reviewer
        feature.updated_at = now
        if (not entries and feature.first_release_version == version_id and not feature.implementation_evidence
                and not feature.scope.strip() and not db.scalar(select(UspFeatureChangeFeature.change_id).where(
                    UspFeatureChangeFeature.feature_id == feature_id).limit(1))):
            feature.status = "draft"
    return published
