"""One-time import of historical KB Markdown into USP version records."""

from datetime import datetime, time, timedelta

from sqlalchemy import select

from app.models.usp_version import UspVersion
from app.modules.admin.services.product_versions import version_product
from app.modules.admin.services.usp_release_content import disk_content
from app.modules.admin.services.usp_release_store import draft_record, published_release
from app.modules.admin.services.usp_version_releases import discover_releases, release_directory
from app.modules.admin.services.usp_version_schedule import CHINA, version_indexes


def import_history(db, root, *, apply=False, today=None):
    if release_directory(root) is None:
        raise ValueError("找不到 USP 版本历史目录")
    today = today or datetime.now(CHINA).date()
    result = {"imported": [], "retained": [], "conflicts": []}
    statement = select(UspVersion)
    rows = [row for row in db.scalars(statement.with_for_update() if apply else statement)
            if version_product(row.version_id) == "usp"]
    versions, aliases = version_indexes(rows)
    targets = set()
    for entry in discover_releases(root):
        if entry.date > today:
            continue
        row = aliases.get(entry.version_id) or versions.get(entry.version_id)
        reference = entry.reference()
        content = disk_content(root, reference)
        if content is None or not content.strip():
            raise ValueError(f"历史 Release {entry.version_id} 正文为空")
        if row is not None and row.version_id in targets:
            result["conflicts"].append(entry.version_id)
            continue
        if row is not None:
            targets.add(row.version_id)
        meta = dict(row.version_meta or {}) if row is not None else {}
        previous_reference = meta.get("release") or {}
        if previous_reference.get("version_id", entry.version_id) != entry.version_id:
            result["conflicts"].append(entry.version_id)
            continue
        existing = published_release(meta)
        if existing.get("content") is not None and existing["content"] != content:
            result["conflicts"].append(entry.version_id)
            continue
        if existing.get("published_at"):
            result["retained"].append(entry.version_id)
            continue
        result["imported"].append(entry.version_id)
        if not apply:
            continue
        legacy = meta.get("release_state") or {}
        if legacy.get("sync_pending") and not meta.get("release_draft"):
            meta["release_draft"] = legacy
        released_at = datetime.combine(entry.date, time.min, CHINA).isoformat()
        record = existing or draft_record(content, "", {}, source="knowledge_base_import")
        meta["release_state"] = {**record, "published_at": released_at, "history_head": legacy.get("head")}
        meta["release"] = reference
        meta["configuration_locked"] = True
        meta.setdefault("origin", "knowledge")
        start = entry.date - timedelta(days=entry.date.weekday())
        meta.setdefault("development_start", datetime.combine(start, time(9), CHINA).isoformat())
        if row is None:
            row = UspVersion(version_id=entry.version_id, document_ids=[], updated_by="release-history-import")
            db.add(row)
        row.version_meta = meta
    if apply and result["conflicts"]:
        db.rollback()
    return result
