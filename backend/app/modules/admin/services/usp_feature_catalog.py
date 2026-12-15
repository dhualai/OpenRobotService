"""Read and maintain the local USP feature pilot."""

from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3

from fastapi import HTTPException

from app.core.config import settings


PILOT_PATH = Path(__file__).resolve().parents[5] / ".local" / "usp-feature-pilot.sqlite"
COMPLETED_SOURCE_STATUSES = {"已发布", "已修复"}


def available() -> bool:
    return settings.APP_ENV == "dev" and PILOT_PATH.is_file()


@contextmanager
def connect(*, write: bool = False):
    if not available():
        raise HTTPException(503, "本地功能目录尚未初始化")
    mode = "rw" if write else "ro"
    with closing(sqlite3.connect(f"{PILOT_PATH.as_uri()}?mode={mode}", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if write:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS feature_implementation (
                    feature_id TEXT PRIMARY KEY REFERENCES features(feature_id),
                    evidence TEXT NOT NULL CHECK (length(trim(evidence)) > 0)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS feature_reviews (
                    change_id TEXT PRIMARY KEY REFERENCES feature_changes(change_id),
                    decision TEXT NOT NULL CHECK (decision IN ('approved', 'rejected')),
                    reviewer TEXT NOT NULL,
                    note TEXT NOT NULL,
                    reviewed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
        yield db


def catalog():
    with connect() as db:
        items = {row["feature_id"]: {**dict(row), "changes": []} for row in db.execute("""
            SELECT feature_id, platform, name, scope, first_release_version
             FROM features ORDER BY platform, name
        """)}
        sources = {}
        for row in db.execute("""
            SELECT change_id, source_type, source_id, original_status FROM change_sources
        """):
            item = dict(row)
            sources.setdefault(item.pop("change_id"), []).append(item)
        reviews = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'feature_reviews' AND type = 'table'").fetchone():
            reviews = {row["change_id"]: dict(row) for row in db.execute("SELECT * FROM feature_reviews")}
        visible = {row[0] for row in db.execute("SELECT DISTINCT change_id FROM release_memory")}
        for row in db.execute("""
            SELECT c.change_id, c.version_id, c.change_type, c.summary, c.review_note,
                   f.feature_id, f.role
              FROM feature_changes c JOIN change_features f USING(change_id)
        """):
            item = dict(row)
            feature_id = item.pop("feature_id")
            change_id = item["change_id"]
            item_sources = sources.get(change_id, [])
            review = reviews.get(change_id)
            items[feature_id]["changes"].append({
                **item, "sources": item_sources, "confirmed": change_id in visible,
                "review": review, "can_approve": bool(item_sources) and all(
                    source["original_status"] in COMPLETED_SOURCE_STATUSES for source in item_sources
                ),
            })
        for feature in items.values():
            feature["changes"].sort(key=lambda item: tuple(map(int, item["version_id"].split("."))), reverse=True)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'feature_implementation' AND type = 'table'").fetchone():
            for row in db.execute("SELECT feature_id, evidence FROM feature_implementation"):
                items[row["feature_id"]]["implementation_evidence"] = row["evidence"]
        return list(items.values())


def save_feature(feature_id, fields, *, create):
    try:
        with connect(write=True) as db:
            if create:
                db.execute("INSERT INTO features(feature_id, platform, name, scope) VALUES (?, ?, ?, ?)",
                           (feature_id, fields["platform"], fields["name"], fields["scope"]))
            elif not db.execute("UPDATE features SET platform=?, name=?, scope=? WHERE feature_id=?",
                                (fields["platform"], fields["name"], fields["scope"], feature_id)).rowcount:
                raise HTTPException(404, "功能不存在")
            if "implementation_evidence" in fields and fields["implementation_evidence"] is not None:
                evidence = fields["implementation_evidence"]
                db.execute("""
                    INSERT INTO feature_implementation(feature_id, evidence) VALUES (?, ?)
                    ON CONFLICT(feature_id) DO UPDATE SET evidence=excluded.evidence
                """, (feature_id, evidence))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "功能编号或同平台功能名称已存在") from exc


def add_change(change, sources):
    change_id = change["change_id"]
    with connect(write=True) as db:
        related = change["related_feature_ids"]
        primary = change["feature_id"]
        requested = {primary, *related}
        if not requested.issubset({row[0] for row in db.execute("SELECT feature_id FROM features")}):
            raise HTTPException(422, "关联的功能不存在")
        db.execute("""
            INSERT INTO feature_changes(change_id, version_id, change_type, summary, review_note)
            VALUES (?, ?, ?, ?, ?)
        """, (change_id, change["version_id"], change["change_type"], change["summary"], change["review_note"]))
        db.executemany("INSERT INTO change_features VALUES (?, ?, ?)", [
            (change_id, feature_id, "primary" if feature_id == primary else "related") for feature_id in requested
        ])
        db.executemany("INSERT INTO change_sources VALUES (?, ?, ?, ?, ?)", [
            (change_id, *source) for source in sources
        ])


def review_change(change_id, decision, reviewer, note):
    with connect(write=True) as db:
        change = db.execute("SELECT approved_by FROM feature_changes WHERE change_id=?", (change_id,)).fetchone()
        if change is None:
            raise HTTPException(404, "版本变化不存在")
        if change["approved_by"] or db.execute("SELECT 1 FROM feature_reviews WHERE change_id=?", (change_id,)).fetchone():
            raise HTTPException(409, "这条变化已审核，请刷新目录")
        statuses = {row[0] for row in db.execute(
            "SELECT original_status FROM change_sources WHERE change_id=?", (change_id,)
        )}
        if decision == "approved" and (not statuses or not statuses.issubset(COMPLETED_SOURCE_STATUSES)):
            raise HTTPException(422, "来源工单尚未确认已发布或已修复，只能保留待审或退回")
        db.execute("INSERT INTO feature_reviews(change_id, decision, reviewer, note) VALUES (?, ?, ?, ?)",
                   (change_id, decision, reviewer, note))
        if decision == "approved":
            db.execute("UPDATE feature_changes SET approved_by=? WHERE change_id=?", (reviewer, change_id))
