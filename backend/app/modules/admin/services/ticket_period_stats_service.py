"""admin 仪表盘 —— 工单数据看板「限定时间窗 + 同比趋势」统计服务。

供 GET /api/admin/dashboard/tickets/period-stats：以 日/周/月/季/年 为粒度，
把工单监测、工单类型分布、接单人响应时间、提单人公司/部门分布四张卡片收窄到
「锚点所在周期」统计（口径与 task_dashboard_service 全量版一致，只是加了
created_at 的时间窗过滤），并一并返回：
- compare：去年同期（同粒度）的同一组统计，前端据此在图例上标同比涨跌；
- trend：最近 N 个周期（含锚点周期）每期的指标序列 + 去年同期对应序列，画趋势图。

时间约定：tasks.created_at 为 naive UTC；周期边界按业务时区（东八区）自然日/周/
月/季/年切分，再转回 naive UTC 做 SQL 过滤。周取 ISO 周（周一起）。

性能设计：只拉一次时间范围内的工单轻量行（当前 N 期 + 去年 N 期两个区间），
全部窗口/周期分组在 Python 侧完成，不按周期逐条发 SQL（N 最大 30，逐条发会
放大 60 倍查询）。响应时间复用 task_dashboard_service 的 VIEW 日志 Python 侧算法。
"""
import calendar
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import or_, select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.task import OperationType, Task, TaskOperationLog, TaskStatus
from app.modules.admin.services.task_dashboard_service import (
    FRONTEND_STATUS_MAP,
    PENDING_STATUSES,
    TaskDashboardService,
)

GRANULARITIES = ("day", "week", "month", "quarter", "year")

# 趋势图默认展示的周期数（含锚点周期）：日看近 30 天、周 12 周、月 12 个月、季 8 季、年 5 年
TREND_PERIODS: Dict[str, int] = {
    "day": 30,
    "week": 12,
    "month": 12,
    "quarter": 8,
    "year": 5,
}

# 时间窗大小上限（周期数）：前端自定义输入任意正整数，按粒度夹到这里（日≈1年，年 10 年）；
# 趋势图横坐标 = 窗口内各期，窗口多大趋势序列就多长（上限即趋势序列最大长度）
MAX_WINDOW_SIZE: Dict[str, int] = {
    "day": 366,
    "week": 104,
    "month": 60,
    "quarter": 40,
    "year": 10,
}

BUSINESS_TZ = timezone(timedelta(hours=8))


# ── 日历纯函数（供单测）─────────────────────────────────────

def business_today() -> date:
    """业务时区（东八区）的今天。"""
    return datetime.now(BUSINESS_TZ).date()


def period_start(granularity: str, day: date) -> date:
    """day 所在周期的起始日。"""
    if granularity == "day":
        return day
    if granularity == "week":
        return day - timedelta(days=day.weekday())
    if granularity == "month":
        return day.replace(day=1)
    if granularity == "quarter":
        return date(day.year, (day.month - 1) // 3 * 3 + 1, 1)
    if granularity == "year":
        return date(day.year, 1, 1)
    raise ValueError(f"unsupported granularity: {granularity}")


def _add_months(start: date, months: int) -> date:
    """月初日期加 months 个月（start.day 固定为 1）。"""
    index = start.year * 12 + (start.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def shift_period(granularity: str, start: date, n: int) -> date:
    """周期起始日向前/后移动 n 个周期（start 必须是周期起始日）。"""
    if granularity == "day":
        return start + timedelta(days=n)
    if granularity == "week":
        return start + timedelta(days=7 * n)
    if granularity == "month":
        return _add_months(start, n)
    if granularity == "quarter":
        return _add_months(start, 3 * n)
    if granularity == "year":
        return date(start.year + n, 1, 1)
    raise ValueError(f"unsupported granularity: {granularity}")


def period_end(granularity: str, start: date) -> date:
    """周期结束日（不含）。"""
    return shift_period(granularity, start, 1)


def period_key(granularity: str, start: date) -> str:
    """周期稳定 key：2026-12-08 / 2026-W50 / 2026-12 / 2026-Q4 / 2026。"""
    if granularity == "day":
        return start.isoformat()
    if granularity == "week":
        iso_year, iso_week, _ = start.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    if granularity == "month":
        return f"{start.year}-{start.month:02d}"
    if granularity == "quarter":
        return f"{start.year}-Q{(start.month - 1) // 3 + 1}"
    if granularity == "year":
        return str(start.year)
    raise ValueError(f"unsupported granularity: {granularity}")


def period_label(granularity: str, start: date) -> str:
    """趋势图横轴 / 周期导航用的短标签。"""
    if granularity == "day":
        return f"{start.month}/{start.day}"
    if granularity == "week":
        _, iso_week, _ = start.isocalendar()
        return f"W{iso_week}({start.month}/{start.day})"
    if granularity == "month":
        return f"{start.year}-{start.month:02d}"
    if granularity == "quarter":
        return f"{start.year}Q{(start.month - 1) // 3 + 1}"
    if granularity == "year":
        return f"{start.year}年"
    raise ValueError(f"unsupported granularity: {granularity}")


def period_title(granularity: str, start: date) -> str:
    """周期导航栏显示的完整标题（含区间）。"""
    end_inclusive = period_end(granularity, start) - timedelta(days=1)
    if granularity == "day":
        return f"{start.year}年{start.month}月{start.day}日"
    if granularity == "week":
        iso_year, iso_week, _ = start.isocalendar()
        return (
            f"{iso_year}年第{iso_week}周"
            f"（{start.month}/{start.day}–{end_inclusive.month}/{end_inclusive.day}）"
        )
    if granularity == "month":
        return f"{start.year}年{start.month}月"
    if granularity == "quarter":
        return f"{start.year}年第{(start.month - 1) // 3 + 1}季度"
    if granularity == "year":
        return f"{start.year}年"
    raise ValueError(f"unsupported granularity: {granularity}")


def window_title(granularity: str, start: date, end_exclusive: date, size: int) -> str:
    """时间窗（可跨多个周期）导航栏完整标题：单周期沿用 period_title，多周期显示「起始日 – 结束日」。"""
    if size == 1:
        return period_title(granularity, start)
    end_inclusive = end_exclusive - timedelta(days=1)
    if start.year == end_inclusive.year:
        return f"{start.year}年{start.month}月{start.day}日 – {end_inclusive.month}月{end_inclusive.day}日"
    return f"{start.year}年{start.month}月{start.day}日 – {end_inclusive.year}年{end_inclusive.month}月{end_inclusive.day}日"


def same_period_last_year(granularity: str, start: date) -> date:
    """去年同期的周期起始日。

    - 日/月/季/年：年份 -1（2 月 29 日回退到 2 月 28 日）；
    - 周：按 ISO 周号取去年同周号（去年没有第 53 周时回退到第 52 周）。
    """
    if granularity == "week":
        iso_year, iso_week, _ = start.isocalendar()
        last_year = iso_year - 1
        weeks_in_year = date(last_year, 12, 28).isocalendar()[1]
        return date.fromisocalendar(last_year, min(iso_week, weeks_in_year), 1)
    year = start.year - 1
    day = min(start.day, calendar.monthrange(year, start.month)[1])
    return start.replace(year=year, day=day)


def to_utc_naive(day: date) -> datetime:
    """业务时区自然日 00:00 → naive UTC（与 tasks.created_at 存储约定一致）。"""
    local = datetime(day.year, day.month, day.day, tzinfo=BUSINESS_TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def local_date_of(moment: datetime) -> date:
    """naive UTC 时间 → 业务时区自然日。"""
    return moment.replace(tzinfo=timezone.utc).astimezone(BUSINESS_TZ).date()


def build_periods(granularity: str, anchor: date, count: Optional[int] = None) -> Tuple[List[date], List[date]]:
    """最近 count 期（时间正序，末尾为锚点周期）与各自的去年同期起始日；默认按粒度取 TREND_PERIODS。"""
    anchor_start = period_start(granularity, anchor)
    count = count or TREND_PERIODS[granularity]
    starts = [shift_period(granularity, anchor_start, -i) for i in range(count - 1, -1, -1)]
    compare_starts = [same_period_last_year(granularity, s) for s in starts]
    return starts, compare_starts


def _period_dict(granularity: str, start: date) -> Dict[str, Any]:
    return {
        "key": period_key(granularity, start),
        "label": period_label(granularity, start),
        "title": period_title(granularity, start),
        "start": start.isoformat(),
        "end": period_end(granularity, start).isoformat(),
    }


# ── 窗口统计（纯 Python，输入为工单轻量行）───────────────────

class _Row:
    """工单轻量行（避免把整张 Task 拉进内存）。"""
    __slots__ = ("id", "created_at", "task_type", "status", "created_by", "closed_at", "curr_step_endtime")

    def __init__(self, id, created_at, task_type, status, created_by, closed_at, curr_step_endtime):
        self.id = id
        self.created_at = created_at
        self.task_type = task_type
        self.status = status
        self.created_by = created_by
        self.closed_at = closed_at
        self.curr_step_endtime = curr_step_endtime


def _ticket_summary(rows: List[_Row], now_utc: datetime) -> Dict[str, Any]:
    """窗口内工单状态汇总，口径同 TaskDashboardService.get_ticket_summary。"""
    status_counts: Counter = Counter(r.status for r in rows)
    by_status = {key: status_counts.get(status, 0) for key, status in FRONTEND_STATUS_MAP.items()}
    total = sum(by_status.values())
    pending_count = sum(status_counts.get(status, 0) for status in PENDING_STATUSES)
    overdue_count = sum(
        1 for r in rows
        if r.status == TaskStatus.IN_PROGRESS
        and r.curr_step_endtime is not None
        and r.curr_step_endtime < now_utc
    )
    resolved_rate = (
        round((by_status["resolved"] + by_status["closed"] + by_status["cancelled"]) / total, 4)
        if total else 0.0
    )
    return {
        "total": total,
        "pending_count": pending_count,
        "overdue_count": overdue_count,
        "resolved_rate": resolved_rate,
        "by_status": by_status,
    }


def _type_counts(rows: Iterable[_Row]) -> Counter:
    return Counter(r.task_type.value for r in rows if r.task_type is not None)


def _source_analysis(rows: List[_Row]) -> Dict[str, Any]:
    return {"by_type": [{"key": k, "count": c} for k, c in _type_counts(rows).items()]}


def _avg_close_time(rows: List[_Row]) -> Dict[str, Any]:
    """各类型平均完单耗时（closed_at - created_at，仅已关闭），口径同 get_avg_close_time_analysis。"""
    total_seconds: Dict[str, float] = defaultdict(float)
    counts: Counter = Counter()
    for r in rows:
        if r.closed_at is None or r.created_at is None or r.task_type is None:
            continue
        key = r.task_type.value
        total_seconds[key] += max((r.closed_at - r.created_at).total_seconds(), 0)
        counts[key] += 1
    by_type = [
        {"key": key, "count": counts[key], "avg_seconds": round(total_seconds[key] / counts[key])}
        for key in counts
    ]
    by_type.sort(key=lambda item: item["avg_seconds"], reverse=True)
    return {"by_type": by_type}


def _response_time(rows: List[_Row], response_seconds: Dict[int, float]) -> Dict[str, Any]:
    """窗口内响应时间分桶 + 平均响应秒数（avg_seconds 为趋势图主指标，无响应时为 None）。"""
    seconds = [response_seconds[r.id] for r in rows if r.id in response_seconds]
    return {
        "total": len(rows),
        "responded": len(seconds),
        "avg_seconds": round(sum(seconds) / len(seconds)) if seconds else None,
        "by_bucket": TaskDashboardService.bucket_response_seconds(seconds),
    }


def _org_counter(rows: Iterable[_Row], creator_labels: Dict[str, Optional[str]]) -> Counter:
    counter: Counter = Counter()
    for r in rows:
        label = creator_labels.get(r.created_by) if r.created_by else None
        if label is not None:
            counter[label] += 1
    return counter


def _series(keys: List[str], per_period: List[Counter]) -> Dict[str, List[int]]:
    return {key: [c.get(key, 0) for c in per_period] for key in keys}


# ── 服务入口 ───────────────────────────────────────────────

class TicketPeriodStatsService:
    @staticmethod
    async def get_period_stats(
        db: AsyncSession,
        granularity: str,
        anchor: Optional[date] = None,
        window_size: int = 1,
        project_ids: Optional[List[str]] = None,
        company_id: Optional[str] = None,
        exclude_dept_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """返回时间窗的四张卡片统计 + 去年同期对照 + 窗口内各期的趋势序列。

        时间窗 = 锚点所在周期往前连续 window_size 个周期（含锚点周期，任意正整数，
        按 MAX_WINDOW_SIZE 夹紧）：
        - window/compare_window 覆盖整个窗口区间，同比 = 去年同期同起止同长度；
        - current/compare = 窗口内各周期桶合并后的聚合统计；
        - trend = 窗口内各期（横坐标随窗口大小/翻页变化，窗口多大就显示多少期），
          前端仅趋势图跟随时间筛选，分布环图等用全量口径渲染。

        响应结构见 api/dashboard.py get_ticket_period_stats 文档。
        """
        if granularity not in GRANULARITIES:
            raise ValueError(f"unsupported granularity: {granularity}")
        # 窗口大小夹到 [1, 粒度上限]（自定义输入可任意大，超上限截断，返回的 window.size 为实际生效值）
        window_size = max(1, min(int(window_size), MAX_WINDOW_SIZE[granularity]))
        anchor = anchor or business_today()
        # 趋势序列 = 窗口内各期：时间窗多大，趋势图横坐标就显示多少期
        starts, compare_starts = build_periods(granularity, anchor, window_size)
        anchor_start, compare_anchor_start = starts[-1], compare_starts[-1]
        window_start = starts[-window_size]
        compare_window_start = compare_starts[-window_size]
        window_end = period_end(granularity, anchor_start)
        compare_window_end = period_end(granularity, compare_anchor_start)
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

        companies, company_names = await TaskDashboardService.load_companies(db)
        dimension = "department" if company_id else "company"

        def _window_dict(key: str, label: str, start: date, end: date) -> Dict[str, Any]:
            return {
                "key": key,
                "label": label,
                "title": window_title(granularity, start, end, window_size),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "size": window_size,
            }

        result: Dict[str, Any] = {
            "granularity": granularity,
            "window": _window_dict(
                period_key(granularity, anchor_start), period_label(granularity, anchor_start),
                window_start, window_end,
            ),
            "compare_window": _window_dict(
                period_key(granularity, compare_anchor_start), period_label(granularity, compare_anchor_start),
                compare_window_start, compare_window_end,
            ),
            "trend": {
                "periods": [_period_dict(granularity, s) for s in starts],
                "compare_periods": [_period_dict(granularity, s) for s in compare_starts],
            },
        }

        # project_ids 为空列表 = 当前用户无关联项目，直接返回空统计
        rows: List[_Row] = []
        response_seconds: Dict[int, float] = {}
        creator_labels: Dict[str, Optional[str]] = {}
        if project_ids is None or len(project_ids) > 0:
            rows, response_seconds, creator_labels = await TicketPeriodStatsService._load_rows(
                db, granularity, starts, compare_starts, project_ids, company_id, company_names,
                exclude_dept_name,
            )

        # 行 → 周期 key（按业务时区自然日归属）
        current_index = {period_key(granularity, s): i for i, s in enumerate(starts)}
        compare_index = {period_key(granularity, s): i for i, s in enumerate(compare_starts)}
        current_buckets: List[List[_Row]] = [[] for _ in starts]
        compare_buckets: List[List[_Row]] = [[] for _ in compare_starts]
        for r in rows:
            if r.created_at is None:
                continue
            key = period_key(granularity, period_start(granularity, local_date_of(r.created_at)))
            if key in current_index:
                current_buckets[current_index[key]].append(r)
            # 年粒度下去年同期本身就是上一期，一行会同时落在两组里，两边都要计
            if key in compare_index:
                compare_buckets[compare_index[key]].append(r)

        def window_stats(window_rows: List[_Row]) -> Dict[str, Any]:
            return {
                "tickets": _ticket_summary(window_rows, now_utc),
                "source": _source_analysis(window_rows),
                "avg_close_time": _avg_close_time(window_rows),
                "response_time": _response_time(window_rows, response_seconds),
                "creator_org": {
                    "dimension": dimension,
                    "companies": companies,
                    "by_org": TaskDashboardService.top_orgs(_org_counter(window_rows, creator_labels)),
                },
            }

        # 时间窗聚合：合并窗口内各周期桶（窗口 = 趋势序列尾部的 window_size 个周期）
        result["current"] = window_stats([r for b in current_buckets[-window_size:] for r in b])
        result["compare"] = window_stats([r for b in compare_buckets[-window_size:] for r in b])

        # 趋势序列：每期一个值；类型/组织按 key 展开成多条序列
        type_keys = sorted(
            {k for b in current_buckets + compare_buckets for k in _type_counts(b)},
        )
        # 组织序列只跟踪当前 N 期合计 Top N-1 的组织，其余并入「其他」（与饼图口径一致）
        org_total = Counter()
        for b in current_buckets:
            org_total.update(_org_counter(b, creator_labels))
        top_org_keys = [name for name, _ in org_total.most_common(TaskDashboardService.ORG_DISPLAY_LIMIT - 1)]

        def org_series(buckets: List[List[_Row]]) -> Dict[str, List[int]]:
            per_period = []
            for b in buckets:
                counter = _org_counter(b, creator_labels)
                folded = Counter({k: counter[k] for k in top_org_keys if k in counter})
                rest = sum(counter.values()) - sum(folded.values())
                if rest > 0:
                    folded["其他"] = rest
                per_period.append(folded)
            return _series(top_org_keys + ["其他"], per_period)

        def response_series(buckets: List[List[_Row]]) -> Dict[str, List[float]]:
            avg_minutes: List[float] = []
            responded: List[int] = []
            for b in buckets:
                stats = _response_time(b, response_seconds)
                # 无响应数据的周期 avg_minutes 记为 0（同比趋势值默认 0，保持折线连续）
                avg_minutes.append(round(stats["avg_seconds"] / 60, 1) if stats["avg_seconds"] is not None else 0)
                responded.append(stats["responded"])
            return {"avg_minutes": avg_minutes, "responded": responded}

        result["trend"].update({
            "tickets": {
                "keys": ["total"],
                "current": {"total": [len(b) for b in current_buckets]},
                "last_year": {"total": [len(b) for b in compare_buckets]},
            },
            "source": {
                "keys": type_keys,
                "current": _series(type_keys, [_type_counts(b) for b in current_buckets]),
                "last_year": _series(type_keys, [_type_counts(b) for b in compare_buckets]),
            },
            "response_time": {
                "keys": ["avg_minutes", "responded"],
                "current": response_series(current_buckets),
                "last_year": response_series(compare_buckets),
            },
            "creator_org": {
                "keys": top_org_keys + ["其他"],
                "current": org_series(current_buckets),
                "last_year": org_series(compare_buckets),
            },
        })
        return result

    @staticmethod
    async def _load_rows(
        db: AsyncSession,
        granularity: str,
        starts: List[date],
        compare_starts: List[date],
        project_ids: Optional[List[str]],
        company_id: Optional[str],
        company_names: Dict[str, str],
        exclude_dept_name: Optional[str] = None,
    ) -> Tuple[List[_Row], Dict[int, float], Dict[str, Optional[str]]]:
        """一次取出「当前 N 期 ∪ 去年 N 期」两个区间内的工单轻量行、响应秒数与提单人组织标签。

        exclude_dept_name：排除提单人所属部门为该名称的工单（只影响组织标签，
        与 company_id 同口径：仅作用于 creator_org，不波及其他卡片）。
        """
        current_range = (to_utc_naive(starts[0]), to_utc_naive(period_end(granularity, starts[-1])))
        compare_range = (
            to_utc_naive(compare_starts[0]),
            to_utc_naive(period_end(granularity, compare_starts[-1])),
        )
        in_ranges = or_(
            and_(Task.created_at >= current_range[0], Task.created_at < current_range[1]),
            and_(Task.created_at >= compare_range[0], Task.created_at < compare_range[1]),
        )

        task_query = select(
            Task.id, Task.created_at, Task.task_type, Task.status,
            Task.created_by, Task.closed_at, Task.curr_step_endtime,
        ).where(in_ranges)
        if project_ids is not None:
            task_query = task_query.where(Task.project_id.in_(project_ids))
        rows = [_Row(*row) for row in (await db.execute(task_query)).all()]
        if not rows:
            return [], {}, {}

        # 响应时间：VIEW 日志 JOIN 工单表（同一时间范围），Python 侧取每单处理人首次查看
        view_query = (
            select(
                TaskOperationLog.task_id,
                TaskOperationLog.operator,
                TaskOperationLog.created_at,
                Task.assigned_to,
                Task.created_at,
            )
            .join(Task, Task.id == TaskOperationLog.task_id)
            .where(TaskOperationLog.operation_type == OperationType.VIEW, in_ranges)
        )
        if project_ids is not None:
            view_query = view_query.where(Task.project_id.in_(project_ids))
        view_rows = (await db.execute(view_query)).all()
        response_seconds = await TaskDashboardService.resolve_response_seconds(db, view_rows)

        creator_ids = sorted({r.created_by for r in rows if r.created_by})
        exclude_dept_ids = await TaskDashboardService.resolve_exclude_dept_ids(db, exclude_dept_name)
        creator_labels = await TaskDashboardService.resolve_creator_org_labels(
            db, creator_ids, company_id, company_names, exclude_dept_ids,
        )
        return rows, response_seconds, creator_labels


ticket_period_stats_service = TicketPeriodStatsService()
