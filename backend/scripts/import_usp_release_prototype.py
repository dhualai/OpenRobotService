"""把本地 USP Release 原型 SQLite 导入到后端数据库，供后台 USP Release 页面使用。

用法：
    python scripts/import_usp_release_prototype.py
    python scripts/import_usp_release_prototype.py --sqlite <path> --generated-dir <dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.db import SessionLocal, engine  # noqa: E402
from app.models import Base  # noqa: E402
from app.models.usp_release_workbench import (  # noqa: E402
    UspReleaseDocument,
    UspReleaseItem,
    UspReleaseItemSource,
    UspReleasePlatform,
    UspReleaseSourceItem,
)

TABLES = [
    UspReleasePlatform.__table__,
    UspReleaseSourceItem.__table__,
    UspReleaseItem.__table__,
    UspReleaseItemSource.__table__,
    UspReleaseDocument.__table__,
]
REPO_ROOT = BACKEND_ROOT.parent


def _rows(con: sqlite3.Connection, table: str) -> list[dict]:
    con.row_factory = sqlite3.Row
    return [dict(r) for r in con.execute(f"SELECT * FROM {table} ORDER BY rowid")]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def import_data(sqlite_path: Path, generated_dir: Path) -> None:
    if not sqlite_path.exists():
        raise SystemExit(f"prototype sqlite not found: {sqlite_path}")
    con = sqlite3.connect(sqlite_path)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    Base.metadata.create_all(bind=engine, tables=TABLES)

    platforms = _rows(con, "release_platforms") if "release_platforms" in tables else []
    source_rows = _rows(con, "release_source_items")
    item_rows = _rows(con, "release_items")
    link_rows = _rows(con, "release_item_sources")

    builtin_platforms = [
        ("map", "地图平台"), ("simulator", "仿真平台"), ("algorithm", "算法服务"),
        ("peripheral", "外设平台"), ("device", "设备平台"), ("task_flow", "流程编排"),
        ("monitor", "监控运维"), ("robot_adapter", "机器人适配"), ("storage", "库位仓储平台"),
        ("data", "数据分析平台"), ("base", "调度基础"), ("common", "通用前端"),
        ("platform_support", "通用/平台支持"), ("scenario", "场景支持"),
        ("self_test", "自测试"), ("language", "语言支持"), ("unknown", "未归类"),
    ]
    platform_names = {row["code"]: row["name"] for row in platforms} if platforms else {}
    for code, name in builtin_platforms:
        platform_names.setdefault(code, name)

    session = SessionLocal()
    try:
        # 只重建来源/条目/关联/文档；维护记录保留，避免重复导入误删人工补充。
        session.query(UspReleaseItemSource).delete()
        session.query(UspReleaseItem).delete()
        session.query(UspReleaseSourceItem).delete()
        session.query(UspReleasePlatform).delete()
        session.commit()

        for order, (code, name) in enumerate(platform_names.items()):
            session.add(UspReleasePlatform(code=code, name=name, sort_order=order))
        session.flush()

        source_map: dict[int, int] = {}
        for row in source_rows:
            obj = UspReleaseSourceItem(
                product=row.get("product") or "usp",
                source_system=row.get("source_system") or "zentao",
                version_id=str(row.get("version_id") or ""),
                release_date=row.get("release_date") or "",
                source_type=row.get("source_type") or "",
                source_id=str(row.get("source_id") or ""),
                source_title=row.get("source_title") or "",
                source_status=row.get("source_status") or "",
                severity=row.get("severity") or "",
                raw_module_label=row.get("raw_module_label") or "",
                module=row.get("module") or "",
                platform_code=row.get("platform_code") or "unknown",
                platform_name=row.get("platform_name") or "未归类",
                modifiers=row.get("modifiers") if isinstance(row.get("modifiers"), str) else json.dumps(row.get("modifiers") or [], ensure_ascii=False),
                db_adapter=row.get("db_adapter") or "",
                deploy_env=row.get("deploy_env") or "",
                fixed_version=row.get("fixed_version") or "",
                found_version=row.get("found_version") or "",
                introduced_version=row.get("introduced_version") or "",
                affected_versions=row.get("affected_versions") or "",
                introduced_confidence=row.get("introduced_confidence") or "unknown",
                introduced_evidence=row.get("introduced_evidence") or "",
                raw_line=row.get("raw_line") or "",
                source_section=row.get("source_section") or "",
                source_file=row.get("source_file") or "",
            )
            session.add(obj)
            session.flush()
            source_map[int(row["id"])] = obj.id

        item_map: dict[int, int] = {}
        for row in item_rows:
            obj = UspReleaseItem(
                product=row.get("product") or "usp",
                version_id=str(row.get("version_id") or ""),
                release_date=row.get("release_date") or "",
                section=row.get("section") or "",
                title=row.get("title") or "",
                summary=row.get("summary") or "",
                platform_code=row.get("platform_code") or "unknown",
                platform_name=row.get("platform_name") or "未归类",
                module=row.get("module") or "",
                source_type=row.get("source_type") or "",
                source_id=str(row.get("source_id") or ""),
                change_type=row.get("change_type") or "",
                review_status=row.get("review_status") or "imported",
            )
            session.add(obj)
            session.flush()
            item_map[int(row["id"])] = obj.id

        for link in link_rows:
            if link.get("release_item_id") in item_map and link.get("source_item_id") in source_map:
                session.add(UspReleaseItemSource(
                    release_item_id=item_map[int(link["release_item_id"])],
                    source_item_id=source_map[int(link["source_item_id"])],
                    relation=link.get("relation") or "primary",
                ))

        now = _now()
        if generated_dir.exists():
            for path in sorted(generated_dir.glob("v*.md")):
                version_id = path.stem[1:]
                content = path.read_text(encoding="utf-8").strip()
                if not content:
                    continue
                if session.get(UspReleaseDocument, version_id) is None:
                    session.add(UspReleaseDocument(
                        version_id=version_id,
                        content=content,
                        revision=hashlib.sha256(content.encode("utf-8")).hexdigest(),
                        source="ai_import",
                        updated_by="import",
                        updated_at=now,
                    ))
        session.commit()
        print(f"imported platforms={len(platform_names)} sources={len(source_rows)} items={len(item_rows)} docs={len(list(generated_dir.glob('v*.md'))) if generated_dir.exists() else 0}")
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        con.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite", default=str(REPO_ROOT / ".tmp_release_prototype" / "release_prototype.sqlite"))
    parser.add_argument("--generated-dir", default=str(REPO_ROOT / ".tmp_release_prototype" / "generated"))
    args = parser.parse_args()
    import_data(Path(args.sqlite), Path(args.generated_dir))
