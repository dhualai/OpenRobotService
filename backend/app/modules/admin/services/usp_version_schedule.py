from calendar import monthrange
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
import re

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.usp_version import UspVersion, UspVersionMember
from app.modules.admin.services.usp_version_releases import discover_releases
from app.modules.admin.services.product_versions import version_product


CHINA = timezone(timedelta(hours=8), "Asia/Shanghai")
BASE_YEAR = 2024
SYSTEM_EDITOR = "system:usp-weekly"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def local_time(now: datetime) -> datetime:
    return (now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now).astimezone(CHINA)


def current_slot(now: datetime) -> datetime:
    local = local_time(now)
    start = datetime.combine(local.date() - timedelta(days=local.weekday()), time(9), CHINA)
    return start if local >= start else start - timedelta(days=7)


def next_refresh(now: datetime) -> datetime:
    return current_slot(now) + timedelta(days=7)


def version_parts(version_id: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"[vV]?([0-9]+)\.([0-9]+)\.([0-9]+)", version_id)
    if match and int(match.group(2)) < 12:
        return tuple(int(part) for part in match.groups())
    return None


def canonical_id(version_id: str) -> str:
    parts = version_parts(version_id)
    return ".".join(map(str, parts)) if parts else version_id


def canonical_rows(rows: list[UspVersion]) -> dict[str, UspVersion]:
    return {canonical_id(row.version_id): row for row in sorted(rows, key=lambda item: item.version_id == canonical_id(item.version_id)) if version_product(row.version_id) == "usp"}


def lock_version_rows(db: Session) -> list[UspVersion]:
    return list(db.scalars(select(UspVersion).where(~UspVersion.version_id.startswith("ors:")).order_by(UspVersion.version_id).with_for_update().execution_options(populate_existing=True)))


def version_indexes(rows: list[UspVersion]) -> tuple[dict[str, UspVersion], dict[str, UspVersion]]:
    by_id = canonical_rows(rows)
    aliases = {}
    for row in rows:
        if version_product(row.version_id) != "usp":
            continue
        owner_id = canonical_id(row.version_id)
        for previous_id in (row.version_meta or {}).get("previous_ids", []):
            alias = canonical_id(previous_id)
            owner = aliases.get(alias) or by_id.get(alias)
            if owner is not None and canonical_id(owner.version_id) != owner_id:
                raise ValueError(f"USP 历史版本号 {alias} 存在多个归属，请先核对")
            if alias != owner_id:
                aliases[alias] = by_id[owner_id]
    return by_id, aliases


def slot_for_row(row: UspVersion) -> datetime | None:
    meta = row.version_meta or {}
    if meta.get("schedule_superseded"):
        return None
    value = meta.get("development_start")
    try:
        return local_time(datetime.fromisoformat(value)) if value else None
    except (TypeError, ValueError):
        return None


def row_priority(row: UspVersion) -> tuple:
    meta = row.version_meta or {}
    return (meta.get("origin") == "manual", meta.get("manual_updated_at", ""), meta.get("release", {}).get("date", ""), version_parts(row.version_id) or (), row.version_id)


def is_placeholder(row: UspVersion, member_ids: set[str] | None = None) -> bool:
    meta = row.version_meta or {}
    has_legacy_members = canonical_id(row.version_id) in {canonical_id(member_id) for member_id in (member_ids or set())}
    inherited = bool(meta.get("members_inherited_from"))
    return bool(meta.get("origin") == "calendar" and not meta.get("release") and not meta.get("configuration_locked") and not meta.get("release_task_key") and not row.document_ids and (inherited or (not row.members and not row.members_configured and not has_legacy_members)))


def manual_metadata(row: UspVersion | None, now: datetime, previous_ids: list[str] | None = None) -> dict:
    meta = dict(row.version_meta or {}) if row else {}
    meta.pop("schedule_superseded", None)
    meta.update(origin="manual", manual_updated_at=local_time(now).isoformat())
    meta.setdefault("development_start", current_slot(now).isoformat())
    if previous_ids:
        meta["previous_ids"] = sorted(set(meta.get("previous_ids", [])) | set(previous_ids))
    return meta


def _new_row(version_id: str, meta: dict) -> UspVersion:
    return UspVersion(version_id=version_id, members=[], document_ids=[], members_configured=False, updated_by=SYSTEM_EDITOR, version_meta=meta)


def _month_horizon(start: datetime) -> datetime:
    year = start.year + (start.month == 12)
    month = start.month % 12 + 1
    return start.replace(year=year, month=month, day=min(start.day, monthrange(year, month)[1]))


def _proposed_version(start: datetime, previous: UspVersion | None) -> str:
    previous_start = slot_for_row(previous) if previous else None
    parts = version_parts(previous.version_id) if previous else None
    same_month = previous_start and (previous_start.year, previous_start.month) == (start.year, start.month)
    numbered_month = parts and parts[:2] == (start.year - BASE_YEAR, start.month - 1)
    if parts and (same_month or numbered_month):
        return f"{parts[0]}.{parts[1]}.{parts[2] + 1}"
    return f"{max(start.year - BASE_YEAR, 0)}.{start.month - 1}.{(start.day - 1) // 7}"


def sync_versions(db: Session, now: datetime, kb_root: Path, *, scan_history: bool = True) -> None:
    records = discover_releases(kb_root) if scan_history else []
    rows = [row for row in lock_version_rows(db) if version_product(row.version_id) == "usp"]
    by_id, aliases = version_indexes(rows)
    start = current_slot(now)
    horizon = _month_horizon(start)
    for record in records:
        release_start = datetime.combine(record.date - timedelta(days=record.date.weekday()), time(9), CHINA)
        if release_start > horizon:
            continue
        row = aliases.get(record.version_id) or by_id.get(record.version_id)
        if row is None:
            row = _new_row(record.version_id, {"origin": "knowledge"})
            db.add(row)
            rows.append(row)
            by_id[record.version_id] = row
        meta = dict(row.version_meta or {})
        existing_release = meta.get("release")
        if meta.get("origin") == "manual" and existing_release and existing_release.get("version_id") != record.version_id:
            continue
        meta["release"] = record.reference()
        if meta.get("origin") != "manual":
            meta.update(origin="knowledge", development_start=release_start.isoformat())
        else:
            meta.setdefault("development_start", release_start.isoformat())
        row.version_meta = meta

    member_ids = set(db.scalars(select(UspVersionMember.version_id)))
    anchors = [row for row in by_id.values() if slot_for_row(row) and (slot_for_row(row) < start or not is_placeholder(row, member_ids))]
    by_slot = {}
    for row in sorted(anchors, key=row_priority):
        by_slot[slot_for_row(row)] = row
    past = [row for row in anchors if slot_for_row(row) < start]
    previous = max(past, key=lambda row: (slot_for_row(row), row_priority(row))) if past else None
    cursor = min(start, slot_for_row(previous) + timedelta(days=7)) if previous else start
    reserved = {canonical_id(row.version_id) for row in anchors} | set(aliases) | {version_id for version_id, row in by_id.items() if (row.version_meta or {}).get("schedule_superseded")}
    desired = set()
    while cursor <= horizon:
        row = by_slot.get(cursor)
        if row is None:
            proposed = _proposed_version(cursor, previous)
            while proposed in reserved:
                parts = version_parts(proposed)
                proposed = f"{parts[0]}.{parts[1]}.{parts[2] + 1}"
            row = by_id.get(proposed)
            if row is None:
                row = _new_row(proposed, {})
                db.add(row)
                rows.append(row)
                by_id[proposed] = row
            row.version_meta = {**(row.version_meta or {}), "origin": "calendar", "development_start": cursor.isoformat()}
        desired.add(row.version_id)
        reserved.add(canonical_id(row.version_id))
        previous = row
        cursor += timedelta(days=7)
    for row in rows:
        if by_id.get(canonical_id(row.version_id)) is not row:
            continue
        row_start = slot_for_row(row)
        if row_start and row_start >= start and row.version_id not in desired and is_placeholder(row, member_ids):
            for alias in rows:
                if alias is not row and canonical_id(alias.version_id) == canonical_id(row.version_id):
                    alias.version_meta = {**(alias.version_meta or {}), "schedule_superseded": True}
            if (row.version_meta or {}).get("members_inherited_from"):
                db.execute(delete(UspVersionMember).where(UspVersionMember.version_id == row.version_id))
            db.delete(row)
    db.flush()
    inherit_members(db, now)


def inherit_members(db: Session, now: datetime) -> None:
    from app.modules.admin.api.usp import member_settings, replace_compatibility_members

    db.flush()
    rows = canonical_rows(lock_version_rows(db)).values()
    ordered = sorted(rows, key=lambda row: (slot_for_row(row) or datetime.min.replace(tzinfo=CHINA), row_priority(row)))
    source = None
    bindings = []
    start = current_slot(now)
    for row in ordered:
        meta = dict(row.version_meta or {})
        if meta.get("schedule_superseded"):
            continue
        settings = member_settings(db, row.version_id, lock=True)
        if not meta.get("members_inherited_from") and settings and (settings.members_configured or settings.members):
            source = row
            bindings = [dict(member) for member in settings.members]
            continue
        row_start = slot_for_row(row)
        if source is None or row_start is None or row_start < start:
            continue
        if row.members == bindings and row.members_configured and meta.get("members_inherited_from") == canonical_id(source.version_id) and settings and settings.members == bindings:
            continue
        row.members = [dict(member) for member in bindings]
        row.members_configured = True
        row.updated_by = source.updated_by
        row.version_meta = {**meta, "members_inherited_from": canonical_id(source.version_id)}
        replace_compatibility_members(db, row.version_id, bindings)
    db.flush()


def development_versions(rows: list[UspVersion], start: datetime) -> tuple[UspVersion | None, UspVersion | None]:
    current = None
    upcoming = None
    upcoming_start = None
    for row in rows:
        row_start = slot_for_row(row)
        if row_start == start and (current is None or row_priority(row) > row_priority(current)):
            current = row
        if not row_start or row_start <= start or not version_parts(row.version_id):
            continue
        if upcoming is None or row_start < upcoming_start or (row_start == upcoming_start and row_priority(row) > row_priority(upcoming)):
            upcoming = row
            upcoming_start = row_start
    return current, upcoming


def skip_current_version(db: Session, now: datetime, kb_root: Path, current_id: str, target_id: str, actor_id: str) -> None:
    rows = list(canonical_rows(lock_version_rows(db)).values())
    start = current_slot(now)
    current, upcoming = development_versions(rows, start)
    if not current or not upcoming or canonical_id(current.version_id) != current_id or canonical_id(upcoming.version_id) != target_id:
        raise ValueError("当前版本或下一排期版本已变化，请刷新后重试")
    current.version_meta = {**(current.version_meta or {}), "schedule_superseded": True, "schedule_skipped_by": actor_id}
    upcoming.version_meta = {**manual_metadata(upcoming, now), "development_start": start.isoformat()}
    db.flush()
    sync_versions(db, now, kb_root, scan_history=False)


def version_listing(db: Session, now: datetime) -> dict:
    rows = list(canonical_rows(list(db.scalars(select(UspVersion)))).values())
    start = current_slot(now)
    active, upcoming = development_versions(rows, start)
    current = active.version_id if active else None
    by_id = {canonical_id(row.version_id): row for row in rows if version_parts(row.version_id) or (row.version_meta or {}).get("release")}
    for version_id in db.scalars(select(UspVersionMember.version_id)):
        if version_parts(version_id):
            by_id.setdefault(canonical_id(version_id), None)
    if current is None:
        calendar_parts = version_parts(_proposed_version(start, None))
        legacy_ids = [version_id for version_id, row in by_id.items() if (row is None or (slot_for_row(row) is None and not (row.version_meta or {}).get("schedule_superseded"))) and version_parts(version_id) and version_parts(version_id) <= calendar_parts]
        current = max(legacy_ids, key=version_parts) if legacy_ids else None
    items = []
    for version_id, row in by_id.items():
        row_start = slot_for_row(row) if row else None
        status = "当前" if version_id == canonical_id(current or "") else "计划中" if row_start and row_start > start else "历史"
        items.append({"version_id": version_id, "status": status, "development_start": row_start.isoformat() if row_start else None, "release": (row.version_meta or {}).get("release") if row else None})
    items.sort(key=lambda item: (item["development_start"] or "", version_parts(item["version_id"]) or (), item["version_id"]), reverse=True)
    return {
        "items": items,
        "current_version_id": canonical_id(current) if current else None,
        "next_planned_version_id": canonical_id(upcoming.version_id) if active and upcoming else None,
        "next_refresh_at": next_refresh(now).isoformat(),
    }
