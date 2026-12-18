"""AI 检视台账：数据入库（ledger.py 推送）、按周查询、页面判定回写。

鉴权：
  - 查询 / 判定：require_permission("frontend:admin:ai-review:show")
  - 入库：X-AI-Review-Token 对照 settings.AI_REVIEW_INGEST_TOKEN（脚本推送用）

口径：
  - 自然周 = UTC+8 周一 00:00 起，PR 按 created_at 归周；
  - 快筛触发 = 有 AI Review run 或历史哨兵 run；深度检视 = 存在 report 评论；
  - 采纳率 = 采纳 / 已判定（待判定不计入分子分母）。
"""
import hashlib
import hmac
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_db
from app.models.ai_review_ledger import AiReviewLedgerItem, AiReviewLedgerPR
from app.modules.admin.api.auth import require_permission
from app.modules.admin.services.ai_review_ledger import write_verdict_comment
from app.services.identity_service import IdentityService
from app.services.permission_service import PERM_AI_REVIEW_LEDGER

PERM_CODE = PERM_AI_REVIEW_LEDGER
router = APIRouter(prefix="/ai-review", tags=["admin-ai-review"])
TZ_CN = timezone(timedelta(hours=8))


def ensure_ai_review_ledger_permission() -> None:
    """权限管理里能勾到这一项；已存在则跳过（必须在读权限列表时调用）。"""
    IdentityService.add_permission(
        permission_id="perm_frontend_admin_ai-review_show",
        code=PERM_CODE,
        name="AI 检视台账",
        resource_type="frontend",
        action="show",
        description="后台「系统工具」查看 AI 检视台账与判定回写（✅ 采纳 / ❌ 不予采纳）",
    )


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def week_start_from_created(created_utc: datetime) -> str:
    dt = created_utc.replace(tzinfo=timezone.utc).astimezone(TZ_CN)
    return (dt.date() - timedelta(days=dt.weekday())).isoformat()


def current_week_start() -> str:
    today = datetime.now(TZ_CN).date()
    return (today - timedelta(days=today.weekday())).isoformat()


def _validate_week(week: str) -> date:
    try:
        d = date.fromisoformat(week)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="week 需为 YYYY-MM-DD")
    if d.weekday() != 0:
        raise HTTPException(status_code=422, detail="week 需为周一日期")
    return d


# ---------------------------------------------------------------- 入库

class LedgerItemIn(BaseModel):
    item_index: int = 1
    level: str = "AI"
    path: str = ""
    line: Optional[int] = None
    desc: str = ""
    verdict: Optional[str] = None
    verdict_by: Optional[str] = None
    verdict_reason: Optional[str] = None
    comment_id: Optional[int] = None
    comment_url: Optional[str] = None


class LedgerPRIn(BaseModel):
    pr: int = Field(..., ge=1)
    title: str = ""
    author: str = ""
    url: str = ""
    state: str = "OPEN"
    head_branch: str = ""
    created: str
    merged_at: Optional[str] = None
    week_start: Optional[str] = None
    runs: int = 0
    sentinel: int = 0
    report: bool = False
    quick_triggered: bool = False
    review_layer: Optional[str] = None
    comment_id: Optional[int] = None
    comment_url: Optional[str] = None
    report_sha: Optional[str] = None
    items: List[LedgerItemIn] = Field(default_factory=list)


class IngestPayload(BaseModel):
    repo: str = "dhualai/OpenRobotService"
    generated_at: Optional[str] = None
    since: Optional[str] = None
    until: Optional[str] = None
    prs: List[LedgerPRIn] = Field(default_factory=list)


def _verify_ingest_token(
    x_ai_review_token: str = Header(default="", alias="X-AI-Review-Token"),
) -> None:
    expected = (settings.AI_REVIEW_INGEST_TOKEN or "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="未配置 AI_REVIEW_INGEST_TOKEN，拒绝台账写入")
    given = (x_ai_review_token or "").strip()
    if not given or not hmac.compare_digest(given, expected):
        raise HTTPException(status_code=401, detail="台账推送 token 无效")


def _item_key(level: str, location: str, desc: str) -> str:
    raw = f"{level}|{location}|{desc}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:40]


@router.post("/ingest", summary="台账数据入库（ledger.py 推送）")
async def ingest(
    payload: IngestPayload,
    db: AsyncSession = Depends(get_async_db),
    _auth: None = Depends(_verify_ingest_token),
):
    now = _utcnow()
    total_items = 0
    try:
        for p in payload.prs:
            try:
                created = _parse_iso(p.created)
                merged = _parse_iso(p.merged_at) if p.merged_at else None
            except ValueError:
                raise HTTPException(status_code=422,
                                    detail=f"PR #{p.pr} 时间格式非法")
            week = p.week_start or week_start_from_created(created)
            _validate_week(week)

            row = await db.get(AiReviewLedgerPR, p.pr)
            if row is None:
                row = AiReviewLedgerPR(pr_number=p.pr)
                db.add(row)
            row.repo = (payload.repo or "dhualai/OpenRobotService")[:100]
            row.title = (p.title or "")[:255]
            row.author = (p.author or "")[:64]
            row.url = (p.url or "")[:500]
            row.state = (p.state or "OPEN")[:16]
            row.head_branch = (p.head_branch or "")[:255]
            row.created_at = created
            row.merged_at = merged
            row.week_start = week
            row.runs = max(0, int(p.runs or 0))
            row.sentinel = max(0, int(p.sentinel or 0))
            row.quick_triggered = bool(p.quick_triggered or row.runs or row.sentinel)
            row.deep_review = bool(p.report)
            row.review_layer = (p.review_layer or None)
            row.comment_id = p.comment_id
            row.comment_url = (p.comment_url or "")[:500] or None
            row.report_sha = (p.report_sha or "")[:64] or None
            row.ingested_at = now

            rows = (await db.execute(
                select(AiReviewLedgerItem).where(
                    AiReviewLedgerItem.pr_number == p.pr)
            )).scalars().all()
            existing = {r.item_key: r for r in rows}
            keep = set()
            for it in p.items:
                level = "快筛" if it.level == "快筛" else "AI"
                location = (it.path or "").strip()[:500]
                desc = (it.desc or "").strip()[:1000]
                if not location and not desc:
                    continue
                key = _item_key(level, location, desc)
                keep.add(key)
                obj = existing.get(key)
                if obj is None:
                    obj = AiReviewLedgerItem(pr_number=p.pr, item_key=key)
                    db.add(obj)
                obj.item_index = max(1, int(it.item_index or 1))
                obj.level = level
                obj.location = location
                obj.line = it.line
                obj.desc = desc
                obj.comment_id = it.comment_id or p.comment_id
                obj.comment_url = (
                    (it.comment_url or p.comment_url or "")[:500] or None
                )
                verdict = it.verdict if it.verdict in ("adopt", "reject") else None
                obj.verdict = verdict
                obj.verdict_source = "comment" if verdict else None
                obj.verdict_by = (it.verdict_by or None) if verdict else None
                obj.verdict_reason = (
                    (it.verdict_reason or None) if verdict == "reject" else None
                )
                obj.verdict_at = None
                obj.updated_at = now
                total_items += 1
            for key, old in existing.items():
                if key not in keep:
                    await db.delete(old)
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="台账入库失败")
    return {"code": 0, "data": {"prs": len(payload.prs), "items": total_items}}


# ---------------------------------------------------------------- 查询

def _item_dict(it: AiReviewLedgerItem) -> Dict[str, Any]:
    return {
        "id": it.id,
        "pr_number": it.pr_number,
        "item_index": it.item_index,
        "level": it.level,
        "location": it.location,
        "line": it.line,
        "desc": it.desc,
        "comment_id": it.comment_id,
        "comment_url": it.comment_url,
        "verdict": it.verdict,
        "verdict_source": it.verdict_source,
        "verdict_by": it.verdict_by,
        "verdict_at": _iso_utc(it.verdict_at),
        "verdict_reason": it.verdict_reason,
    }


def _pr_dict(p: AiReviewLedgerPR, items: List[AiReviewLedgerItem]) -> Dict[str, Any]:
    return {
        "pr": p.pr_number,
        "title": p.title,
        "author": p.author,
        "url": p.url,
        "state": p.state,
        "head_branch": p.head_branch,
        "created_at": _iso_utc(p.created_at),
        "merged_at": _iso_utc(p.merged_at),
        "week_start": p.week_start,
        "runs": p.runs,
        "sentinel": p.sentinel,
        "quick_triggered": bool(p.quick_triggered),
        "deep_review": bool(p.deep_review),
        "review_layer": p.review_layer,
        "comment_id": p.comment_id,
        "comment_url": p.comment_url,
        "report_sha": p.report_sha,
        "items": [_item_dict(it) for it in items],
    }


def _metrics(prs: List[Dict[str, Any]]) -> Dict[str, Any]:
    covered = sum(1 for p in prs if p["quick_triggered"])
    deep = sum(1 for p in prs if p["deep_review"])
    items = [it for p in prs for it in p["items"]]
    quick_items = sum(1 for it in items if it["level"] == "快筛")
    ai_items = len(items) - quick_items
    adopt = sum(1 for it in items if it["verdict"] == "adopt")
    reject = sum(1 for it in items if it["verdict"] == "reject")
    judged = adopt + reject
    pending = len(items) - judged
    total = len(prs)
    return {
        "prs": total,
        "covered": covered,
        "coverage_rate": round(100.0 * covered / total, 1) if total else None,
        "deep": deep,
        "items": len(items),
        "quick_items": quick_items,
        "ai_items": ai_items,
        "judged": judged,
        "adopt": adopt,
        "reject": reject,
        "pending": pending,
        "adopt_rate": round(100.0 * adopt / judged, 1) if judged else None,
        "gap_prs": [p["pr"] for p in prs if not p["quick_triggered"]],
    }


@router.get("/ledger", summary="AI 检视台账（按周）")
async def get_ledger(
    week: Optional[str] = Query(None, description="UTC+8 自然周周一 YYYY-MM-DD"),
    scope: Literal["week", "all"] = Query("week"),
    db: AsyncSession = Depends(get_async_db),
    _user: Dict[str, Any] = require_permission(PERM_CODE),
):
    cur_week = current_week_start()
    selected_week = None
    if scope == "week":
        selected_week = week or cur_week
        _validate_week(selected_week)

    prs = (await db.execute(
        select(AiReviewLedgerPR).order_by(
            AiReviewLedgerPR.created_at.desc(), AiReviewLedgerPR.pr_number.desc())
    )).scalars().all()
    pr_numbers = [p.pr_number for p in prs]
    items_by_pr: Dict[int, List[AiReviewLedgerItem]] = {}
    if pr_numbers:
        item_rows = (await db.execute(
            select(AiReviewLedgerItem)
            .where(AiReviewLedgerItem.pr_number.in_(pr_numbers))
            .order_by(AiReviewLedgerItem.pr_number, AiReviewLedgerItem.item_index,
                      AiReviewLedgerItem.id)
        )).scalars().all()
        for it in item_rows:
            items_by_pr.setdefault(it.pr_number, []).append(it)

    all_pr_dicts = [_pr_dict(p, items_by_pr.get(p.pr_number, [])) for p in prs]
    if scope == "week":
        view = [p for p in all_pr_dicts if p["week_start"] == selected_week]
    else:
        view = all_pr_dicts

    weeks = {p["week_start"] for p in all_pr_dicts if p["week_start"]}
    weeks.add(cur_week)
    trend = []
    for ws in sorted(weeks):
        week_prs = [p for p in all_pr_dicts if p["week_start"] == ws]
        m = _metrics(week_prs)
        trend.append({
            "week_start": ws,
            "prs": m["prs"],
            "covered": m["covered"],
            "deep": m["deep"],
            "items": m["items"],
            "judged": m["judged"],
            "adopt": m["adopt"],
            "reject": m["reject"],
            "pending": m["pending"],
            "adopt_rate": m["adopt_rate"],
        })

    ingested = [p.ingested_at for p in prs if p.ingested_at]
    repo = prs[0].repo if prs else (settings.AI_REVIEW_GITHUB_REPO or "dhualai/OpenRobotService")
    return {"code": 0, "data": {
        "scope": scope,
        "week_start": selected_week,
        "current_week_start": cur_week,
        "available_weeks": sorted(weeks, reverse=True),
        "metrics": _metrics(view),
        "trend": trend,
        "prs": view,
        "meta": {
            "repo": repo,
            "updated_at": _iso_utc(max(ingested)) if ingested else None,
            "total_prs": len(all_pr_dicts),
        },
    }}


# ---------------------------------------------------------------- 判定回写

class VerdictIn(BaseModel):
    verdict: Literal["adopt", "reject"]
    reason: str = Field(default="", max_length=300)


@router.put("/ledger/items/{item_id}/verdict", summary="判定意见并回写 PR 评论")
async def set_item_verdict(
    body: VerdictIn,
    item_id: int = Path(ge=1),
    db: AsyncSession = Depends(get_async_db),
    user: Dict[str, Any] = require_permission(PERM_CODE),
):
    reason = body.reason.strip().replace("\r", " ").replace("\n", " ")
    if body.verdict == "reject" and not reason:
        raise HTTPException(status_code=422, detail="不予采纳必须填写原因")
    if len(reason) > 300:
        raise HTTPException(status_code=422, detail="原因不能超过 300 字")
    if not (settings.AI_REVIEW_GITHUB_TOKEN or "").strip():
        raise HTTPException(status_code=503,
                            detail="未配置 AI_REVIEW_GITHUB_TOKEN，无法回写 PR 评论")

    row = (await db.execute(
        select(AiReviewLedgerItem)
        .where(AiReviewLedgerItem.id == item_id)
        .with_for_update()
    )).scalars().first()
    if row is None:
        raise HTTPException(status_code=404, detail="意见条目不存在")
    if not row.comment_id:
        raise HTTPException(status_code=409, detail="该意见未关联 PR 评论，无法回写")

    by = str(user.get("username") or user.get("id") or "unknown")
    ok, status, detail = await write_verdict_comment(
        row.comment_id, row.item_index, row.location, row.desc,
        body.verdict, reason if body.verdict == "reject" else "", by)
    if not ok:
        await db.rollback()
        http_status = status if status in (409, 503) else 502
        raise HTTPException(status_code=http_status, detail=str(detail))

    now = _utcnow()
    row.verdict = body.verdict
    row.verdict_source = "page"
    row.verdict_by = by
    row.verdict_at = now
    row.verdict_reason = reason if body.verdict == "reject" else None
    row.updated_at = now
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=500, detail="判定已回写 PR 评论，但落库失败，请重新同步台账")
    return {"code": 0, "data": _item_dict(row)}
