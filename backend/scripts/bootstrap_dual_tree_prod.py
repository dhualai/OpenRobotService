"""生产空库一键灌责任双树：建表 → 灌快照骨架 → 融合责任模块树。

适用：生产/演练库里 `resp_*` 还是空的，但 `module_tree_nodes` / users / departments 已有数据。
融合逻辑复用 `fuse_engineers_to_resp_trees.TreeFuser`（USP/车端映射进技能叶；摇人吧按界面→功能建子树）。

用法（仓库根，先 dry-run）：
    $env:DATABASE_URL = "mysql+pymysql://user:pass@host:3306/helpdesk"
    .venv\\Scripts\\python.exe backend/scripts/bootstrap_dual_tree_prod.py --dry-run
    .venv\\Scripts\\python.exe backend/scripts/bootstrap_dual_tree_prod.py

可选：
    --snapshot path\\to.json   覆盖默认 scripts/data/dual-tree-trial.snapshot.json
    --force                   快照导入前清空已有双树节点（慎用）
    --report-json out.json    写出融合 stats + 未映射明细
    --skip-schema             跳过建表
    --skip-snapshot           跳过灌快照（库里已有骨架时）
    --skip-fuse               只建表/灌快照
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
SCRIPTS_DIR = Path(__file__).resolve().parent
DEFAULT_SNAPSHOT = SCRIPTS_DIR / "data" / "dual-tree-trial.snapshot.json"

for p in (str(REPO_ROOT), str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _mask_db_url(url: str) -> str:
    """只打印主机/库名，不回显密码。"""
    m = re.match(r"mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)?/([^?]+)", url or "")
    if not m:
        return "(未解析到 DATABASE_URL，将用 app settings 默认库)"
    user, _pwd, host, port, db = m.groups()
    return f"{user}@{host}:{port or '3306'}/{db}"


def _resolve_database_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    if url:
        return url
    try:
        from app.core.config import settings  # noqa: WPS433

        return (settings.DATABASE_URL or "").strip()
    except Exception:
        return ""


def step_schema(*, dry_run: bool) -> int:
    """建 resp_trees / resp_nodes / resp_node_links（幂等）。"""
    import create_resp_trees as crt  # noqa: WPS433

    if dry_run:
        print("[DRY] 将检查/创建责任双树三张表（create_resp_trees）")
        return 0
    return int(crt.main() or 0)


def _read_snapshot(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise SystemExit(f"快照格式不对：{path}")
    return {"nodes": data.get("nodes") or [], "mounts": data.get("mounts") or []}


def _snapshot_counts(snapshot: Dict[str, Any]) -> Dict[str, int]:
    nodes = snapshot.get("nodes") or []
    mounts = snapshot.get("mounts") or []
    return {
        "domains": sum(1 for n in nodes if n.get("kind") == "domain"),
        "skills": sum(1 for n in nodes if n.get("kind") == "skill"),
        "orgs": sum(1 for n in nodes if n.get("kind") == "org"),
        "mounts": len(mounts),
        "nodes": len(nodes),
    }


async def _count_live_nodes(db) -> int:
    from sqlalchemy import func, select  # noqa: WPS433

    from app.models.resp_tree import RespNode  # noqa: WPS433

    return int(
        (
            await db.execute(
                select(func.count()).select_from(RespNode).where(RespNode.is_deleted.is_(False))
            )
        ).scalar()
        or 0
    )


async def step_snapshot(
    snapshot: Dict[str, Any],
    *,
    force: bool,
    dry_run: bool,
    skip_if_exists: bool,
) -> Tuple[int, Dict[str, Any]]:
    from app.core.db import AsyncSessionLocal  # noqa: WPS433
    from app.modules.admin.services import resp_tree_service as svc  # noqa: WPS433

    counts = _snapshot_counts(snapshot)
    if dry_run:
        print(
            f"[DRY] 将导入快照：域 {counts['domains']} / 技能 {counts['skills']} / "
            f"组织 {counts['orgs']} / 挂载 {counts['mounts']}"
        )
        return 0, {"action": "dry-run", **counts}

    async with AsyncSessionLocal() as db:
        existing = await _count_live_nodes(db)
        if existing and not force:
            if skip_if_exists:
                print(f"[SKIP] 双树已有 {existing} 个节点；未传 --force，跳过灌快照")
                return 0, {"action": "skipped_existing", "existing_nodes": existing, **counts}
            print(
                f"[STOP] 双树已有 {existing} 个节点；覆盖请加 --force，"
                "或加 --skip-snapshot 仅融合"
            )
            return 1, {"action": "blocked_existing", "existing_nodes": existing, **counts}
        try:
            result = await svc.import_trial_snapshot(db, snapshot, force=force)
        except ValueError as exc:
            print(f"[STOP] 灌快照失败：{exc}")
            return 1, {"action": "error", "error": str(exc), **counts}
        print(
            f"[OK] 快照已灌：skill 域 {result['domains']} / 技能 {result['skills']}；"
            f"org 组织 {result['orgs']}；挂载 {result['mounts']}"
            f"（跳过 {result.get('skipped_mounts', 0)}）"
        )
        return 0, {"action": "imported", **result}


def step_precheck(*, dry_run: bool) -> Tuple[int, Dict[str, int]]:
    from app.core.db import SessionLocal  # noqa: WPS433
    from app.models.identity import UserDB  # noqa: WPS433
    from app.models.module_tree_node import ModuleTreeNode  # noqa: WPS433

    db = SessionLocal()
    try:
        module_n = db.query(ModuleTreeNode).count()
        user_n = db.query(UserDB).filter(UserDB.status == "active").count()
    finally:
        db.close()

    print(f"[CHECK] module_tree_nodes={module_n} active_users={user_n}")
    if module_n <= 0:
        print("[STOP] module_tree_nodes 为空：请先迁责任模块树再灌双树")
        return 1, {"module_tree_nodes": module_n, "active_users": user_n}
    if user_n <= 0:
        print("[STOP] 没有活跃用户：请先同步/导入 users")
        return 1, {"module_tree_nodes": module_n, "active_users": user_n}
    if dry_run:
        print("[DRY] 前置检查通过")
    return 0, {"module_tree_nodes": module_n, "active_users": user_n}


def step_fuse(*, dry_run: bool) -> Tuple[int, Dict[str, Any], List[Dict[str, Any]]]:
    from app.core.db import SessionLocal  # noqa: WPS433
    from fuse_engineers_to_resp_trees import TreeFuser  # noqa: WPS433

    db = SessionLocal()
    try:
        fuser = TreeFuser(db, dry_run=dry_run)
        stats = fuser.run()
        prefix = "[DRY-RUN]" if dry_run else "[APPLIED]"
        print(f"{prefix} 融合统计: {json.dumps(stats, ensure_ascii=False)}")
        if fuser.unmapped:
            print(f"未映射 module_tree 行: {len(fuser.unmapped)}")
            for item in fuser.unmapped[:40]:
                extra = f" → {item.get('target_name')}" if item.get("target_name") else ""
                print(
                    f"  [{item.get('reason')}] {item.get('product')}/"
                    f"{item.get('iface_name')}/{item.get('func_name')}{extra}"
                )
            if len(fuser.unmapped) > 40:
                print(f"  ... (其余 {len(fuser.unmapped) - 40} 条省略)")
        else:
            print("未映射 module_tree 行: 0")
        return 0, stats, list(fuser.unmapped)
    except RuntimeError as exc:
        # dry-run 且库里还没灌骨架时属预期：正式跑会先建表+灌快照
        msg = str(exc)
        if dry_run and "请先初始化 resp_trees" in msg:
            print(f"[DRY] 跳过融合预览：{msg}（正式跑会先灌快照再融合）")
            return 0, {"skipped_no_trees": True}, []
        print(f"[STOP] 融合失败：{exc}")
        return 1, {}, []
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="生产空库一键灌责任双树")
    parser.add_argument("--snapshot", type=Path, default=DEFAULT_SNAPSHOT, help="双树快照 JSON")
    parser.add_argument("--force", action="store_true", help="灌快照前清空已有节点")
    parser.add_argument("--dry-run", action="store_true", help="只检查/预览，不写库")
    parser.add_argument("--report-json", type=Path, default=None, help="写出 stats+未映射 JSON")
    parser.add_argument("--skip-schema", action="store_true", help="跳过建表")
    parser.add_argument("--skip-snapshot", action="store_true", help="跳过灌快照")
    parser.add_argument("--skip-fuse", action="store_true", help="跳过融合")
    args = parser.parse_args()

    db_url = _resolve_database_url()
    print(f"[ENV] 目标库 {_mask_db_url(db_url)}")
    if not db_url:
        print("[WARN] 未设置 DATABASE_URL，将使用 app 配置默认连接；生产务必显式设置")

    report: Dict[str, Any] = {"database": _mask_db_url(db_url), "dry_run": bool(args.dry_run)}

    code, pre = step_precheck(dry_run=args.dry_run)
    report["precheck"] = pre
    if code != 0:
        return code

    if not args.skip_schema:
        code = step_schema(dry_run=args.dry_run)
        report["schema"] = {"ok": code == 0, "skipped": False}
        if code != 0:
            return code
    else:
        print("[SKIP] 建表")
        report["schema"] = {"skipped": True}

    snap_meta: Dict[str, Any] = {"skipped": True}
    if not args.skip_snapshot:
        if not args.snapshot.exists():
            print(f"[ERR] 找不到快照：{args.snapshot}")
            return 1
        snapshot = _read_snapshot(args.snapshot)
        code, snap_meta = asyncio.run(
            step_snapshot(
                snapshot,
                force=bool(args.force),
                dry_run=bool(args.dry_run),
                skip_if_exists=True,
            )
        )
        report["snapshot"] = snap_meta
        if code != 0:
            return code
    else:
        print("[SKIP] 灌快照")
        report["snapshot"] = snap_meta

    fuse_stats: Dict[str, Any] = {}
    unmapped: List[Dict[str, Any]] = []
    if not args.skip_fuse:
        code, fuse_stats, unmapped = step_fuse(dry_run=bool(args.dry_run))
        report["fuse"] = {"stats": fuse_stats, "unmapped_count": len(unmapped)}
        if code != 0:
            return code
    else:
        print("[SKIP] 融合")
        report["fuse"] = {"skipped": True}

    if args.report_json:
        payload = {**report, "unmapped": unmapped}
        args.report_json.parent.mkdir(parents=True, exist_ok=True)
        args.report_json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[OK] 报告已写：{args.report_json}")

    print("[DONE] 责任双树灌数流程结束" + ("（dry-run）" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
