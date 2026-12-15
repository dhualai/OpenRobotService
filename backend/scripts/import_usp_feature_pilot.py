"""把本地 USP 功能表试点 SQLite 导入正式数据库。

用法：
    ./.venv/Scripts/python.exe backend/scripts/import_usp_feature_pilot.py
    ./.venv/Scripts/python.exe backend/scripts/import_usp_feature_pilot.py --sqlite <path>
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.db import SessionLocal, engine  # noqa: E402
from app.models import Base  # noqa: E402
from app.models.usp_feature import (  # noqa: E402
    UspFeature,
    UspFeatureChange,
    UspFeatureChangeFeature,
    UspFeatureChangeSource,
    UspFeatureReview,
)

TABLES = [
    UspFeature.__table__,
    UspFeatureChange.__table__,
    UspFeatureChangeFeature.__table__,
    UspFeatureChangeSource.__table__,
    UspFeatureReview.__table__,
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _rows(db: sqlite3.Connection, table: str, tables: set[str]) -> list[dict]:
    if table not in tables:
        return []
    db.row_factory = sqlite3.Row
    return [dict(row) for row in db.execute(f"SELECT * FROM {table}")]


def import_data(sqlite_path: Path) -> None:
    if not sqlite_path.exists():
        raise SystemExit(f"feature pilot sqlite not found: {sqlite_path}")
    source = sqlite3.connect(sqlite_path)
    tables = {row[0] for row in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    evidence = {row["feature_id"]: row["evidence"] for row in _rows(source, "feature_implementation", tables)}
    features = _rows(source, "features", tables)
    changes = _rows(source, "feature_changes", tables)
    links = _rows(source, "change_features", tables)
    sources = _rows(source, "change_sources", tables)
    reviews = _rows(source, "feature_reviews", tables)

    Base.metadata.create_all(bind=engine, tables=TABLES)
    now = _now()
    session = SessionLocal()
    try:
        imported = {"features": 0, "changes": 0, "links": 0, "sources": 0, "reviews": 0}
        for row in features:
            feature_id = row["feature_id"]
            existing = session.get(UspFeature, feature_id)
            if existing is not None:
                if not existing.implementation_evidence and evidence.get(feature_id):
                    existing.implementation_evidence = evidence[feature_id]
                continue
            session.add(UspFeature(
                feature_id=feature_id,
                platform=row.get("platform") or "未归类",
                name=row.get("name") or feature_id,
                scope=row.get("scope") or "",
                implementation_evidence=evidence.get(feature_id, ""),
                first_release_version=row.get("first_release_version") or None,
                status="active",
                created_by="pilot-import",
                created_at=now,
                updated_by="pilot-import",
                updated_at=now,
            ))
            imported["features"] += 1
        session.flush()

        for row in changes:
            change_id = row["change_id"]
            if session.get(UspFeatureChange, change_id) is not None:
                continue
            session.add(UspFeatureChange(
                change_id=change_id,
                version_id=row.get("version_id") or "",
                change_type=row.get("change_type") or "增强",
                summary=row.get("summary") or "",
                review_note=row.get("review_note") or "",
                approved_by=row.get("approved_by"),
                approved_at=None,
                created_by="pilot-import",
                created_at=now,
            ))
            imported["changes"] += 1
        session.flush()

        existing_links = {(row.change_id, row.feature_id) for row in session.query(UspFeatureChangeFeature).all()}
        for row in links:
            key = (row["change_id"], row["feature_id"])
            if key in existing_links:
                continue
            session.add(UspFeatureChangeFeature(change_id=key[0], feature_id=key[1], role=row.get("role") or "primary"))
            existing_links.add(key)
            imported["links"] += 1
        existing_sources = {
            (row.change_id, row.source_type, row.source_id) for row in session.query(UspFeatureChangeSource).all()
        }
        for row in sources:
            key = (row["change_id"], row["source_type"], row["source_id"])
            if key in existing_sources:
                continue
            session.add(UspFeatureChangeSource(
                change_id=key[0], source_type=key[1], source_id=key[2],
                original_status=row.get("original_status") or "",
                source_title="", archive_file=row.get("archive_file") or "", task_id=None,
            ))
            existing_sources.add(key)
            imported["sources"] += 1
        for row in reviews:
            if session.get(UspFeatureReview, row["change_id"]) is not None:
                continue
            session.add(UspFeatureReview(
                change_id=row["change_id"], decision=row["decision"], reviewer=row.get("reviewer") or "",
                note=row.get("note") or "", reviewed_at=row.get("reviewed_at") or now,
            ))
            imported["reviews"] += 1
        session.commit()
        print("imported", " ".join(f"{key}={value}" for key, value in imported.items()))
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        source.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", default=str(BACKEND_ROOT.parent / ".local" / "usp-feature-pilot.sqlite"))
    import_data(Path(parser.parse_args().sqlite))
