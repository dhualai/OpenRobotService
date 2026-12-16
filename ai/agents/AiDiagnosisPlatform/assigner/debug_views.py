"""开发者模式：历史工单/索引概览与转派统计。不参与派单主路径。"""

from __future__ import annotations

from typing import Dict

from ai.core.logging import get_logger

logger = get_logger("ASSIGNER")


def _name_by_id() -> Dict[str, str]:
    try:
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import load_engineers
        return {e.id: e.name for e in (load_engineers() or []) if e.id}
    except Exception as e:
        logger.warning(f"[debug] 读工程师姓名失败: {e}")
        return {}


async def debug_overview() -> dict:
    names = _name_by_id()
    history = await history_overview(names)
    reassign = {}
    try:
        from ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats import (
            summarize_reassign_stats,
        )
        reassign = summarize_reassign_stats()
    except Exception as e:
        logger.warning(f"[debug] 转派统计失败: {e}")
        reassign = {"error": str(e)}
    return {"history": history, "reassign": reassign}


async def history_overview(name_by_id: Dict[str, str] | None = None) -> dict:
    from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import _load_history_tasks
    from ai.core import get_retrieval_service

    names = name_by_id if name_by_id is not None else _name_by_id()
    records = _load_history_tasks() or []
    if not isinstance(records, list):
        records = []
    stats = {"collection": "", "points": 0}
    try:
        retriever = await get_retrieval_service()
        stats = await retriever.dispatch_history_stats()
    except Exception as e:
        logger.warning(f"[debug] Qdrant 统计失败: {e}")

    if not isinstance(stats, dict):
        stats = {"collection": "", "points": 0}
    tickets = []
    for r in records[:80]:
        if not isinstance(r, dict):
            continue
        eid = (r.get("engineer_id") or "").strip()
        tickets.append({
            "ticket_id": r.get("ticket_id") or "",
            "title": r.get("title") or "",
            "engineer_id": eid,
            "engineer_name": names.get(eid) or eid,
            "task_type": r.get("task_type") or "",
            "robot_type": r.get("robot_type") or "",
            "fault_code": r.get("fault_code") or "",
            "closed_at": r.get("closed_at") or "",
        })
    return {
        "mysql_total": len(records),
        "qdrant_collection": stats.get("collection") or "",
        "qdrant_points": int(stats.get("points") or 0),
        "tickets": tickets,
    }


async def debug_reindex() -> dict:
    from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import run_indexer

    index = await run_indexer(dry_run=False)
    history = await history_overview()
    return {"index": index, "history": history}


async def debug_reassign_stats(*, use_llm: bool = False, persist: bool = False, force: bool = False) -> dict:
    from ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats import (
        summarize_reassign_stats,
    )

    return summarize_reassign_stats()


def debug_review_reassign(log_id, kind: str) -> dict:
    from ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats import review_reassign
    try:
        lid = int(log_id)
    except (TypeError, ValueError) as e:
        raise ValueError("缺少转派记录 id") from e
    return review_reassign(lid, kind)


def debug_get_archive_reviewers() -> dict:
    """开发者模式：当前生效的归档审核人配置（领域 → 多人）。"""
    from ai.agents.AiDiagnosisPlatform.assigner.archive_review.store import (
        effective_archive_reviewers,
    )

    data = effective_archive_reviewers()
    names = _name_by_id()
    domains = data.get("domains") or {}
    labeled = {}
    for domain, ids in domains.items():
        labeled[domain] = [
            {"id": uid, "name": names.get(uid) or uid}
            for uid in ids
        ]
    data["reviewers"] = labeled
    return data


def debug_save_archive_reviewers(payload: dict) -> dict:
    """开发者模式：保存归档审核人名单到 runtime_overrides，并尝试热更新。"""
    from ai.agents.AiDiagnosisPlatform.assigner.archive_review.store import (
        save_archive_reviewers_overrides,
    )
    from ai.agents.AiDiagnosisPlatform.assigner import ensure_dispatch_ready

    body = payload or {}
    save_archive_reviewers_overrides(
        domains=body.get("domains"),
        on_empty=body.get("on_empty") or "fail",
    )
    try:
        flow = ensure_dispatch_ready()
        flow.reload_config()
    except Exception as e:
        logger.warning(f"[debug] 保存归档审核人后热更新失败: {e}")
    return debug_get_archive_reviewers()
