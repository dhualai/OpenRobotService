"""admin 仪表盘 API —— 后台管理首页看板数据接口。

前端 Dashboard 页面调用的三个核心接口：
- GET /api/admin/dashboard/tickets/summary    → 工单状态汇总（饼图 + 统计卡）
- GET /api/admin/dashboard/tickets?status=xx   → 按状态筛选工单列表（下钻）
- GET /api/admin/dashboard/projects/summary    → 项目阶段汇总（饼图）
- GET /api/admin/dashboard/projects/urgency    → 项目紧急度汇总（四象限）

数据来源：
- 工单统计：系统任务模块 tasks 表（app.models.task.Task）
- 项目统计：admin 模块 projects 表（app.modules.admin.models_das.models.Project）

工单、项目统计接口支持 project_ids 查询参数（逗号分隔），用于按当前用户关联项目过滤：
- 不传 project_ids：不过滤（向后兼容）
- 传 project_ids（即使为空）：仅统计指定项目内的数据

问题模块只读 external_record，当前仅对拥有全部项目查看权限的用户开放。
"""
import asyncio
import logging
import re
import time
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Dict, Any, Optional, List, Tuple

from app.core.database import get_async_db as get_db
from app.core.database import AsyncSessionLocal
from app.models.delivery import UNDERTAKE_PENDING, UNDERTAKE_YES
from app.modules.admin.services.task_dashboard_service import task_dashboard_service
from app.modules.admin.services.ticket_period_stats_service import (
    GRANULARITIES,
    ticket_period_stats_service,
)
from app.modules.admin.services.project_service import project_service, NO_TASK_EXECUTION_STATS
from app.modules.admin.services.risk_service import risk_service
from app.modules.admin.api.auth import require_permission
from app.modules.admin.services.question_dashboard_service import (
    QuestionSourceConfigurationError,
    get_questions,
)

dashboard_router = APIRouter(prefix="/dashboard", tags=["admin-dashboard"])

logger = logging.getLogger(__name__)


@dashboard_router.get("/questions", summary="按上报日期查询问题模块")
async def get_dashboard_questions(
    report_date: date = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission("backend:project:all"),
):
    try:
        data = await get_questions(db, report_date, page, page_size)
    except QuestionSourceConfigurationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"code": 0, "data": data}


PROJECT_STAGE_MAP = {
    "pre_sales": ["售前方案"],
    "bidding": ["投标阶段"],
    "negotiation": ["签单洽谈"],
    "contract_signed": ["已签合同"],
    "factory_test": ["出厂测试"],
    "pending_entry": ["即将进场"],
    "delayed_entry": ["延期进场"],
    "in_implementation": ["正在实施"],
    "implementation_suspended": ["实施暂停"],
    "in_trial_operation": ["试运行中"],
    "acceptance_operation": ["验收运营"],
    "project_suspended": ["项目暂停", "项目中止"],
    "project_terminated": ["项目终止"],
    "project_changed": ["项目变更"],
    "project_ended": ["项目结束"],
}

URGENCY_MAP = {
    "important_urgent": ["重要紧急"],
    "urgent_not_important": ["紧急不重要"],
    "important_not_urgent": ["重要不紧急"],
    "not_important_not_urgent": ["不重要不紧急"],
}


def _parse_project_ids(raw: Optional[str]) -> Optional[List[str]]:
    """解析 project_ids 查询参数。

    返回值约定：
    - None：未传该参数，表示不限制（向后兼容）
    - 空列表：传了参数但为空，表示当前用户无关联项目
    - 非空列表：按这些项目 ID 过滤
    """
    if raw is None:
        return None
    return [p.strip() for p in raw.split(",") if p.strip()]


def _parse_settlement_period(period: Any) -> Optional[Tuple[int, int]]:
    """解析项目业绩核算期 settlement_period，返回 (年, 月)。

    该列为手工填写，常见写法：
    - YYYYMM   → 202608（2026年8月）
    - YYYY-MM  → 2026-08
    兼容分隔符 - / . 及个位月份（如 2026/8）。非法/缺失返回 None。
    """
    if period is None:
        return None
    m = re.fullmatch(r"(\d{4})[-/.]?(\d{1,2})", str(period).strip())
    if not m:
        return None
    year, month = int(m.group(1)), int(m.group(2))
    if not (2000 <= year <= 2100) or not (1 <= month <= 12):
        return None
    return year, month


# summary-all 进程内缓存：TTL 内重复打开仪表盘直接命中，避免每次全量重算。
# 看板数字允许分钟级延迟，30s 是实时性与压力的折中；key 为 project_ids 签名。
_SUMMARY_ALL_TTL_SECONDS = 30
_summary_all_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _summary_all_cache_key(pid_list: Optional[List[str]]) -> str:
    return "*" if pid_list is None else ",".join(pid_list)


def _load_dashboard_projects(pid_list: Optional[list], include_pending: bool = False) -> List[Dict[str, Any]]:
    """仪表盘统计专用项目加载：轻量字段查询（见 project_service light 参数），
    跳过 project_summary / risk_list 等重 JSON 列。"""
    if pid_list is not None:
        return project_service.get_projects_by_ids(pid_list, include_pending=include_pending, light=True)
    return project_service.get_projects(0, 1000, include_pending=include_pending, light=True)


def _enrich_projects_with_analysis(projects: List[Dict]) -> None:
    """为项目列表就地补充分析字段，供下钻列表卡片展示。

    与 /projects/ 接口 include_analysis 逻辑保持一致：
    - risks：未关闭风险数（status != 关闭 计 1）
    - task_execution_stats：任务统计（总数/完成数/完成率 + data_date 数据日期，
      来自 collection_data 该项目已导入的最新一天）
    - latest_manual_switch_count：切手动次数（同一最新一天的
      averageManualCount.averageManualCount，见 get_task_execution_metrics_latest_batch）
    数据均按项目码批量查询（各 1 条 SQL），避免逐项目循环 3N 条查询。
    """
    project_codes = [p["project_code"] for p in projects]
    if not project_codes:
        return

    detailed_risks = risk_service.get_detailed_open_risks_by_project_codes(project_codes)
    metrics_latest = project_service.get_task_execution_metrics_latest_batch(project_codes)

    for project in projects:
        project_code = project["project_code"]
        metric = metrics_latest.get(project_code)
        project["risks"] = sum(1 for risk in detailed_risks.get(project_code, []) if risk.get("status") != "关闭")
        project["task_execution_stats"] = metric["stats"] if metric else NO_TASK_EXECUTION_STATS
        project["latest_manual_switch_count"] = (
            metric["stats"].get("manual_switch_count") if metric else None
        )


@dashboard_router.get("/tickets/source-analysis", response_model=Dict[str, Any])
async def get_ticket_source_analysis(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    db: AsyncSession = Depends(get_db),
):
    """工单数据来源分析 —— 供仪表盘「工单类型分布」看板。

    响应结构：
    {
        "code": 0,
        "data": {
            "by_type": [{"key": "bug", "count": 12}, ...]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    data = await task_dashboard_service.get_source_analysis(db, pid_list)
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/creator-org-analysis", response_model=Dict[str, Any])
async def get_ticket_creator_org_analysis(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    company_id: Optional[str] = Query(None, description="公司ID：不传按公司统计，传入后按该公司下的部门统计"),
    exclude_dept: Optional[str] = Query(None, description="排除部门名称（如「智能规划研究院」）：提单人属于该部门时不计入，仍按公司归组"),
    db: AsyncSession = Depends(get_db),
):
    """提单人公司/部门分布 —— 供工单数据看板「提单人公司/部门分布」卡片（饼图 + 公司下拉筛选）。

    不传 company_id 时 dimension=company，按提单人所属公司归组累加工单数量；
    传入 company_id 时 dimension=department，仅统计该公司提单人的工单并按部门归组
    （见 task_dashboard_service.get_creator_org_analysis）。companies 供公司下拉框选项。
    exclude_dept 传入部门名称（如「智能规划研究院」）时，剔除该部门提单人的工单
    （「除智能规划研究院」筛选项，与 company_id 互斥），仍按公司维度归组。

    响应结构：
    {
        "code": 0,
        "data": {
            "dimension": "company",   # company=按公司 / department=按部门
            "companies": [{"id": "c1", "name": "某某公司"}, ...],
            "by_org": [{"label": "某某公司", "count": 12}, ...]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    # FastAPI 请求解析后 exclude_dept 为 str/None；直接调用（单测）时是未解析的 Query 对象 → 按 None 处理
    exclude = exclude_dept if isinstance(exclude_dept, str) else None
    data = await task_dashboard_service.get_creator_org_analysis(db, pid_list, company_id, exclude)
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/response-time", response_model=Dict[str, Any])
async def get_ticket_response_time(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    db: AsyncSession = Depends(get_db),
):
    """接单人响应时间分析 —— 供仪表盘「接单人响应时间」看板。

    响应时间 = 工单详情页「工单动态」中【处理人】第一次点开工单的时间 - 新建工单时间
    （VIEW 操作日志，处理人口径与动态展示一致，见 task_dashboard_service.get_response_time_analysis），
    按 15分钟内 / 1h内 / 4h内 / 其他 分桶。

    响应结构：
    {
        "code": 0,
        "data": {
            "total": 200,        // 范围内工单总数
            "responded": 120,    // 处理人点开过、有响应时间的工单数（参与分桶）
            "by_bucket": [{"key": "within_15m", "label": "15分钟内", "count": 30}, ...]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    data = await task_dashboard_service.get_response_time_analysis(db, pid_list)
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/avg-close-time", response_model=Dict[str, Any])
async def get_ticket_avg_close_time(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    db: AsyncSession = Depends(get_db),
):
    """各类型工单平均完单耗时 —— 供仪表盘「工单类型分布」右侧图表。

    完单耗时 = 工单关闭时间 closed_at - 新建时间 created_at（仅统计已关闭工单），
    按 task_type 分组取平均，见 task_dashboard_service.get_avg_close_time_analysis。

    响应结构：
    {
        "code": 0,
        "data": {
            "by_type": [{"key": "bug", "count": 5, "avg_seconds": 172800}, ...]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    data = await task_dashboard_service.get_avg_close_time_analysis(db, pid_list)
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/period-stats", response_model=Dict[str, Any])
async def get_ticket_period_stats(
    granularity: str = Query(..., description="统计粒度：day / week / month / quarter / year"),
    anchor: Optional[date] = Query(None, description="锚点日期 YYYY-MM-DD，统计其所在周期；不传为今天"),
    window_size: Optional[int] = Query(None, ge=1, description="时间窗大小（周期数，任意正整数，按粒度上限截断）；默认 1=单周期"),
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    company_id: Optional[str] = Query(None, description="公司ID：提单人分布不传按公司，传入后按该公司下的部门"),
    exclude_dept: Optional[str] = Query(None, description="排除部门名称（如「智能规划研究院」）：提单人属于该部门时不计入"),
    db: AsyncSession = Depends(get_db),
):
    """工单数据看板「限定时间窗 + 同比趋势」—— 以 日/周/月/季/年 为单位，
    返回时间窗（锚点周期往前 window_size 个周期）内四张卡片（工单监测 / 类型分布+平均完单耗时 /
    接单人响应时间 / 提单人公司部门分布）的聚合统计、去年同期同起止同长度对照，以及最近 N 期
    （含窗口内各期）的趋势序列，见 ticket_period_stats_service.get_period_stats。
    工单归属周期按 created_at（东八区）。

    响应结构：
    {
        "code": 0,
        "data": {
            "granularity": "month",
            "window":  {"key": "2026-12", "label": "2026-12", "title": "2026年11月1日 – 12月31日",
                        "start": "2026-11-01", "end": "2027-01-01", "size": 2},
            "compare_window": {...},                      # 去年同期同起止同长度
            "current": {                                  # 窗口内四张卡片（结构同全量接口）
                "tickets": TicketSummary,
                "source": TicketSourceAnalysis,
                "avg_close_time": TicketAvgCloseTime,
                "response_time": TicketResponseTime + avg_seconds,
                "creator_org": TicketCreatorOrgAnalysis
            },
            "compare": {...},                             # 去年同期同一组统计
            "trend": {
                "periods": [{key,label,title,start,end}, ...],   # 最近 N 期，时间正序
                "compare_periods": [...],                        # 对应的去年同期
                "tickets":       {"keys": ["total"], "current": {"total": [...]}, "last_year": {...}},
                "source":        {"keys": [task_type...], "current": {type: [...]}, "last_year": {...}},
                "response_time": {"keys": ["avg_minutes", "responded"], "current": {...}, "last_year": {...}},  # 无响应数据的周期 avg_minutes 为 0
                "creator_org":   {"keys": [org label...], "current": {...}, "last_year": {...}}
            }
        }
    }
    """
    if granularity not in GRANULARITIES:
        raise HTTPException(status_code=400, detail=f"granularity 必须为 {', '.join(GRANULARITIES)} 之一")
    pid_list = _parse_project_ids(project_ids)
    # FastAPI 请求解析后 window_size 为 int/None；直接调用（单测）时是未解析的 Query 对象 → 按默认 1 处理
    data = await ticket_period_stats_service.get_period_stats(
        db, granularity, anchor=anchor,
        window_size=window_size if isinstance(window_size, int) else 1,
        project_ids=pid_list, company_id=company_id,
        exclude_dept_name=exclude_dept if isinstance(exclude_dept, str) else None,
    )
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/aging", response_model=Dict[str, Any])
async def get_ticket_aging(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    db: AsyncSession = Depends(get_db),
):
    """工单账龄积压 —— 流转中（未关闭）工单按存活天数分桶 + >30 天积压 TOP 5。

    响应结构：
    {
        "code": 0,
        "data": {
            "total_open": 30,              # 流转中工单总数
            "max_age_days": 87,            # 最老工单账龄
            "by_bucket": [
                {"key": "within_3d", "label": "≤3天", "count": 12},
                {"key": "within_7d", "label": "4-7天", "count": 8},
                {"key": "within_14d", "label": "8-14天", "count": 5},
                {"key": "within_30d", "label": "15-30天", "count": 3},
                {"key": "over_30d", "label": ">30天", "count": 2}
            ],
            "top_stale": [
                {"id": 123, "title": "...", "age_days": 87,
                 "project_name": "...", "assignee_name": "..."}
            ]
        }
    }
    与「超时工单」互补：超时看 curr_step_endtime，账龄看工单整体存活时长。
    """
    pid_list = _parse_project_ids(project_ids)
    data = await task_dashboard_service.get_ticket_aging_analysis(db, pid_list)
    return {"code": 0, "data": data}


@dashboard_router.get("/tickets/summary", response_model=Dict[str, Any])
async def get_ticket_summary(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目内的工单"),
    db: AsyncSession = Depends(get_db),
):
    """工单状态汇总 —— 供仪表盘「工单状态监测」饼图和统计卡使用。

    响应结构：
    {
        "code": 0,
        "data": {
            "total": 100,
            "pending_count": 50,
            "overdue_count": 5,
            "resolved_rate": 0.82,
            "by_status": { "new": 10, "in_progress": 20, ... }
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    stats = await task_dashboard_service.get_ticket_summary(db, pid_list)
    return {"code": 0, "data": stats}


@dashboard_router.get("/tickets", response_model=Dict[str, Any])
async def get_tickets_by_status(
    status: Optional[str] = Query(None, description="工单状态key"),
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅返回这些项目内的工单"),
    skip: int = Query(0, ge=0, description="分页偏移量"),
    limit: int = Query(20, ge=1, le=100, description="每页工单数"),
    db: AsyncSession = Depends(get_db),
):
    """按状态筛选工单列表 —— 点击状态标签下钻时调用。

    skip 为非负偏移量，limit 为每页条数（1–100，默认20）；total 为筛选后的完整工单数。

    响应结构：
    {
        "code": 0,
        "data": {
            "items": [...],
            "total": 10
        }
    }
    """
    if not status:
        return {"code": 0, "data": {"items": [], "total": 0}}

    pid_list = _parse_project_ids(project_ids)
    result = await task_dashboard_service.get_tickets_by_status(
        db, status, skip=skip, limit=limit, project_ids=pid_list,
    )
    return {"code": 0, "data": result}


@dashboard_router.get("/projects/summary", response_model=Dict[str, Any])
async def get_project_stage_summary(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目"),
):
    """项目阶段汇总 —— 供仪表盘「跨项目看板」阶段饼图使用。

    响应结构：
    {
        "code": 0,
        "data": {
            "total": 50,
            "by_stage": { "pre_sales": 5, "in_implementation": 20, ... }
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    if pid_list is not None:
        projects = project_service.get_projects_by_ids(pid_list)
    else:
        projects = project_service.get_projects(0, 1000)

    by_stage: Dict[str, int] = {key: 0 for key in PROJECT_STAGE_MAP.keys()}
    total = len(projects)

    for project in projects:
        project_status = project.get("status", "")
        for stage_key, status_labels in PROJECT_STAGE_MAP.items():
            if project_status in status_labels:
                by_stage[stage_key] += 1
                break

    return {
        "code": 0,
        "data": {
            "total": total,
            "by_stage": by_stage,
        },
    }


def _compute_monthly_summary(pid_list: Optional[list],
                             projects: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """项目按月统计（承接/待定分开），供仪表盘月柱状图与 summary-all 聚合复用。

    projects 可传入预加载列表（summary-all 聚合时一次查询三处复用）；
    不传时内部自行轻量加载（含待定）。
    """
    if projects is None:
        projects = _load_dashboard_projects(pid_list, include_pending=True)

    monthly_map: Dict[str, int] = {}
    pending_map: Dict[str, int] = {}
    for project in projects:
        parsed = _parse_settlement_period(project.get("settlement_period"))
        if parsed is None:
            continue
        year, month = parsed
        key = f"{year:04d}-{month:02d}"
        target = pending_map if project.get("undertake_status") == UNDERTAKE_PENDING else monthly_map
        target[key] = target.get(key, 0) + 1

    monthly = [
        {
            "key": key,
            "year": int(key[:4]),
            "month": int(key[5:]),
            "value": monthly_map.get(key, 0),
            "pending_value": pending_map.get(key, 0),
        }
        for key in set(monthly_map) | set(pending_map)
    ]
    monthly.sort(key=lambda item: item["key"])
    years = sorted({item["year"] for item in monthly})
    return {"monthly": monthly, "years": years}


@dashboard_router.get("/projects/monthly", response_model=Dict[str, Any])
async def get_project_monthly_summary(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目"),
):
    """项目按月统计 —— 供仪表盘「跨项目看板」月柱状图使用（替换原按阶段统计的展示口径）。

    按月口径 = 项目业绩核算期 settlement_period（手工填写，常见 YYYYMM 如 202608 = 2026年8月，
    也兼容 YYYY-MM；模型字段已建索引），与「本月新增」统计卡口径一致；
    无核算期的项目不落在任何月份，不参与统计。输出统一归一化为 YYYY-MM 的 key。

    已承接（value）与待定（pending_value）分开计数，前端画成同一根柱子的深/浅两段。
    本接口是全站唯一放开 include_pending 的地方：待定项目只影响这张图，
    项目总数/项目列表/紧急度看板等口径均不含待定，见 project_service.get_projects。

    响应结构：
    {
        "code": 0,
        "data": {
            "monthly": [{"key": "2026-08", "year": 2026, "month": 8, "value": 12, "pending_value": 3}, ...],
            "years": [2024, 2025, 2026]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    return {"code": 0, "data": _compute_monthly_summary(pid_list)}


def _compute_urgency_summary(pid_list: Optional[list],
                             projects: Optional[List[Dict[str, Any]]] = None) -> Dict[str, int]:
    """项目紧急度汇总，供紧急度四象限与 summary-all 聚合复用。

    projects 可传入预加载列表（仅已承接，口径同 get_projects 默认过滤）；
    不传时内部自行轻量加载。
    """
    if projects is None:
        projects = _load_dashboard_projects(pid_list)

    by_urgency: Dict[str, int] = {key: 0 for key in URGENCY_MAP.keys()}
    for project in projects:
        category = project.get("category_basis", "")
        for urgency_key, category_labels in URGENCY_MAP.items():
            if category in category_labels:
                by_urgency[urgency_key] += 1
                break
    return by_urgency


@dashboard_router.get("/projects/urgency", response_model=Dict[str, Any])
async def get_project_urgency_summary(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目"),
):
    """项目紧急度汇总 —— 供仪表盘「跨项目看板」紧急度四象限使用。

    响应结构：
    {
        "code": 0,
        "data": {
            "by_urgency": { "important_urgent": 10, ... }
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    return {"code": 0, "data": {"by_urgency": _compute_urgency_summary(pid_list)}}


def _compute_projects_brief(pid_list: Optional[list],
                            projects: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
    """仪表盘首屏轻量项目列表：仅取 4 个统计卡所需字段 + 未关闭风险数。

    替代前端单独请求 /projects?include_analysis=true —— 那个接口会附带
    project_summary 文本、7 天任务 JSON 聚合等重字段；首屏只需要
    risks/contact_person/settlement_period，一条 risks 计数即可，无任何逐项目查询。
    口径与 /projects/include_analysis 一致（status != "关闭" 计未关闭风险）。

    projects 可传入预加载列表（仅已承接，口径同 get_projects 默认过滤）；
    不传时内部自行轻量加载。
    """
    if projects is None:
        projects = _load_dashboard_projects(pid_list)

    codes = [p["project_code"] for p in projects]
    risk_counts: Dict[str, int] = {}
    if codes:
        detailed_risks = risk_service.get_detailed_open_risks_by_project_codes(codes)
        for code in codes:
            risk_counts[code] = sum(
                1 for r in detailed_risks.get(code, []) if r.get("status") != "关闭"
            )

    return [
        {
            "project_code": p["project_code"],
            "name": p.get("name", ""),
            "contact_person": p.get("contact_person") or "",
            "settlement_period": p.get("settlement_period"),
            "risks": risk_counts.get(p["project_code"], 0),
        }
        for p in projects
    ]


def _compute_summary_all_sync_parts(
    pid_list: Optional[list],
) -> Tuple[Dict[str, Any], Dict[str, int], List[Dict[str, Any]]]:
    """summary-all 的同步部分：一次轻量查询加载项目（含待定），月度/紧急度/项目简表三处复用。

    已承接口径 = undertake_status == UNDERTAKE_YES（与 get_projects 默认 SQL 过滤等价，
    在 Python 侧过滤）。整个函数在线程池中执行，避免同步 DB 调用阻塞事件循环。
    """
    all_projects = _load_dashboard_projects(pid_list, include_pending=True)
    undertaken = [p for p in all_projects if p.get("undertake_status") == UNDERTAKE_YES]
    monthly = _compute_monthly_summary(pid_list, projects=all_projects)
    urgency = _compute_urgency_summary(pid_list, projects=undertaken)
    projects_brief = _compute_projects_brief(pid_list, projects=undertaken)
    return monthly, urgency, projects_brief


async def _run_summary_all_query(fn, pid_list):
    """在独立 AsyncSession 中执行仪表盘子查询，供 asyncio.gather 并发。

    SQLAlchemy 的 AsyncSession 不允许并发使用，因此每个子查询各开一个会话。
    同时记录子查询耗时，便于定位首屏慢在哪个统计上（调试日志）。
    """
    start = time.monotonic()
    async with AsyncSessionLocal() as session:
        result = await fn(session, pid_list)
    elapsed_ms = (time.monotonic() - start) * 1000
    logger.info(
        "[dashboard summary-all] 子查询 %s 耗时 %.0fms (scope=%s)",
        getattr(fn, "__name__", str(fn)),
        elapsed_ms,
        "all" if pid_list is None else f"{len(pid_list)}个项目",
    )
    return result


def _run_summary_all_sync_timed(pid_list):
    """线程池执行项目同步统计（月度/紧急度/项目简表），并记录耗时。"""
    start = time.monotonic()
    result = _compute_summary_all_sync_parts(pid_list)
    elapsed_ms = (time.monotonic() - start) * 1000
    logger.info(
        "[dashboard summary-all] 同步部分 _compute_summary_all_sync_parts 耗时 %.0fms (scope=%s)",
        elapsed_ms,
        "all" if pid_list is None else f"{len(pid_list)}个项目",
    )
    return result


@dashboard_router.get("/summary-all", response_model=Dict[str, Any])
async def get_dashboard_summary_all(
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅统计这些项目"),
):
    """仪表盘聚合接口 —— 一次返回工单汇总/来源/响应时间/平均完单耗时/项目月统计/紧急度/轻量项目列表，
    替代前端首屏 7 个并发请求（/dashboard/tickets/summary、source-analysis、
    response-time、avg-close-time、projects/monthly、projects/urgency、
    projects?include_analysis=true），降低首屏接口并发与延迟；项目列表只带首屏
    统计卡所需轻量字段（见 _compute_projects_brief）。

    性能设计：
    - 4 个 async 子查询各用独立会话并发执行；项目相关同步查询合并为一次轻量
      加载（含待定，三处统计复用）并放入线程池，不阻塞事件循环；
    - 结果带 30s 进程内缓存（key 为 project_ids 签名），看板允许分钟级延迟，
      TTL 内重复打开仪表盘直接返回缓存。

    响应结构：
    {
        "code": 0,
        "data": {
            "tickets": {...},         # TicketSummary
            "source": {...},          # TicketSourceAnalysis
            "response_time": {...},   # TicketResponseTime
            "avg_close_time": {...},  # TicketAvgCloseTime
            "aging": {...},           # TicketAgingAnalysis（账龄分桶 + 积压 TOP5）
            "monthly": {...},         # ProjectMonthlySummary
            "urgency": {"by_urgency": {...}},
            "projects_brief": [...]   # [{project_code,name,contact_person,settlement_period,risks}]
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)

    cache_key = _summary_all_cache_key(pid_list)
    now = time.monotonic()
    cached = _summary_all_cache.get(cache_key)
    if cached and now - cached[0] < _SUMMARY_ALL_TTL_SECONDS:
        logger.info(
            "[dashboard summary-all] 命中进程内缓存，直接返回 (耗时 %.0fms)",
            (time.monotonic() - now) * 1000,
        )
        return cached[1]

    overall_start = time.monotonic()
    tickets, source, response_time, avg_close_time, aging, sync_parts = await asyncio.gather(
        _run_summary_all_query(task_dashboard_service.get_ticket_summary, pid_list),
        _run_summary_all_query(task_dashboard_service.get_source_analysis, pid_list),
        _run_summary_all_query(task_dashboard_service.get_response_time_analysis, pid_list),
        _run_summary_all_query(task_dashboard_service.get_avg_close_time_analysis, pid_list),
        _run_summary_all_query(task_dashboard_service.get_ticket_aging_analysis, pid_list),
        run_in_threadpool(_run_summary_all_sync_timed, pid_list),
    )
    monthly, urgency, projects_brief = sync_parts

    data = {
        "tickets": tickets,
        "source": source,
        "response_time": response_time,
        "avg_close_time": avg_close_time,
        "aging": aging,
        "monthly": monthly,
        "urgency": {"by_urgency": urgency},
        "projects_brief": projects_brief,
    }
    resp = {"code": 0, "data": data}
    _summary_all_cache[cache_key] = (time.monotonic(), resp)
    logger.info(
        "[dashboard summary-all] 总耗时 %.0fms (scope=%s)",
        (time.monotonic() - overall_start) * 1000,
        "all" if pid_list is None else f"{len(pid_list)}个项目",
    )
    return resp


@dashboard_router.get("/projects", response_model=Dict[str, Any])
async def get_projects_by_stage_or_urgency(
    stage: Optional[str] = Query(None, description="项目阶段key"),
    urgency: Optional[str] = Query(None, description="紧急度key"),
    project_ids: Optional[str] = Query(None, description="项目ID列表，逗号分隔；传入后仅返回这些项目"),
):
    """按阶段或紧急度筛选项目列表 —— 点击阶段/紧急度标签下钻时调用。

    响应结构：
    {
        "code": 0,
        "data": {
            "items": [...],
            "total": 10
        }
    }
    """
    pid_list = _parse_project_ids(project_ids)
    if pid_list is not None:
        all_projects = project_service.get_projects_by_ids(pid_list)
    else:
        all_projects = project_service.get_projects(0, 1000)

    if stage:
        status_labels = PROJECT_STAGE_MAP.get(stage, [])
        filtered_projects = [
            p for p in all_projects
            if p.get("status", "") in status_labels
        ]
    elif urgency:
        category_labels = URGENCY_MAP.get(urgency, [])
        filtered_projects = [
            p for p in all_projects
            if p.get("category_basis", "") in category_labels
        ]
    else:
        filtered_projects = all_projects

    _enrich_projects_with_analysis(filtered_projects)

    items = [
        {
            "id": str(p["id"]),
            "project_code": p["project_code"],
            "name": p["name"],
            "status": p["status"],
            "contact_person": p.get("contact_person", ""),
            "project_manager": p.get("project_manager", ""),
            "project_contact": p.get("project_contact", ""),
            "risks": p.get("risks", 0),
            "task_execution_stats": p.get("task_execution_stats"),
            "latest_manual_switch_count": p.get("latest_manual_switch_count"),
            "settlement_period": p.get("settlement_period"),
        }
        for p in filtered_projects
    ]

    return {
        "code": 0,
        "data": {
            "items": items,
            "total": len(items),
        },
    }
