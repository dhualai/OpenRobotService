"""admin 仪表盘 —— 系统任务模块 Task 状态统计服务。

直接查询 app.models.task.Task（系统任务表 tasks），与 AI 服务 tickets 表统计
（见 app/modules/admin/api/tickets.py）是不同数据源，不可混用。
"""
import logging
import time
from typing import Dict, Any, List, Optional, Set
from datetime import datetime, timedelta, timezone
from collections import Counter

from sqlalchemy import select, func, or_, text, case
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models.task import Task, TaskStatus, TaskOperationLog, OperationType
from app.models.organization import Company, Department
from app.models.identity import UserDB
from app.services.user_service import user_service

logger = logging.getLogger(__name__)

# 前端仪表盘状态 key -> 后端 TaskStatus 枚举值。
# "paused"/"cancelled" 复用 PENDING/CANCELED（对齐 zentao/mapper.py 的 pause/cancel 映射）。
FRONTEND_STATUS_MAP: Dict[str, TaskStatus] = {
    "new": TaskStatus.NEW,
    "in_progress": TaskStatus.IN_PROGRESS,
    "pending_requested": TaskStatus.PENDING_REQUESTED,
    "paused": TaskStatus.PENDING,
    "unsolvable_requested": TaskStatus.UNSOLVABLE_REQUESTED,
    "unsolvable": TaskStatus.UNSOLVABLE,
    "resolved": TaskStatus.RESOLVED,
    "closed": TaskStatus.CLOSED,
    "cancelled": TaskStatus.CANCELED,
    "archiving": TaskStatus.ARCHIVING,
    "archived": TaskStatus.ARCHIVED,
}

# 仪表盘「工单状态监测」监控的状态（含 new：待处理工单计入工单总数与解决率分母，
# 与前端 TICKET_STATUS_LIST 保持一致；超时/待处理口径不含 new）
MONITORED_STATUS_KEYS = list(FRONTEND_STATUS_MAP)
MONITORED_STATUSES = [FRONTEND_STATUS_MAP[key] for key in MONITORED_STATUS_KEYS]
PENDING_STATUSES = [TaskStatus.IN_PROGRESS, TaskStatus.PENDING]
# 账龄统计的「流转中」状态：未关闭、仍在处理流程里的工单（不含 resolved/closed/cancelled/archived/draft）
OPEN_AGING_STATUSES = [
    TaskStatus.NEW,
    TaskStatus.IN_PROGRESS,
    TaskStatus.PENDING_REQUESTED,
    TaskStatus.PENDING,
    TaskStatus.UNSOLVABLE_REQUESTED,
    TaskStatus.UNSOLVABLE,
]
# 账龄分桶（天，含边界）：(bucket key, 天数上界, 展示名)；over_30d 上界为 None 表示 >30 天
AGING_BUCKETS = (
    ("within_3d", 3, "≤3天"),
    ("within_7d", 7, "4-7天"),
    ("within_14d", 14, "8-14天"),
    ("within_30d", 30, "15-30天"),
    ("over_30d", None, ">30天"),
)
AGING_SCOPE_MAX_DAYS = {key: upper for key, upper, _label in AGING_BUCKETS}
# 账龄下钻列表接口 scope key 集合（图例点击跳转用）
AGING_SCOPE_KEYS = set(AGING_SCOPE_MAX_DAYS)
GROUPED_STATUS_MAP = {
    "unsolvable": [TaskStatus.UNSOLVABLE_REQUESTED, TaskStatus.UNSOLVABLE],
    "archive": [TaskStatus.ARCHIVING, TaskStatus.ARCHIVED],
}


def _overdue_filters() -> List[Any]:
    return [
        Task.status == TaskStatus.IN_PROGRESS,
        Task.curr_step_endtime.isnot(None),
        Task.curr_step_endtime < datetime.now(timezone.utc).replace(tzinfo=None),
    ]


class TaskDashboardService:
    @staticmethod
    async def get_ticket_summary(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        # project_ids 为 None 表示不过滤；为空列表表示当前用户无关联项目，直接返回空统计
        if project_ids is not None and len(project_ids) == 0:
            return {
                "total": 0,
                "pending_count": 0,
                "overdue_count": 0,
                "resolved_rate": 0.0,
                "by_status": {key: 0 for key in MONITORED_STATUS_KEYS},
            }

        # 状态分布：一条 GROUP BY 取全部状态计数（原先按 6 个状态各发一条 COUNT）
        status_query = select(Task.status, func.count(Task.id)).group_by(Task.status)
        if project_ids is not None:
            status_query = status_query.where(Task.project_id.in_(project_ids))
        status_rows = (await db.execute(status_query)).all()
        status_counts = {status: count for status, count in status_rows}

        by_status: Dict[str, int] = {
            key: status_counts.get(status_enum, 0)
            for key, status_enum in FRONTEND_STATUS_MAP.items()
        }

        # 总数与状态分布同口径：监控中的状态之和（含 new）
        total = sum(by_status.values())

        pending_count = sum(status_counts.get(status, 0) for status in PENDING_STATUSES)

        overdue_query = select(func.count(Task.id)).where(*_overdue_filters())
        if project_ids is not None:
            overdue_query = overdue_query.where(Task.project_id.in_(project_ids))
        overdue_result = await db.execute(overdue_query)
        overdue_count = overdue_result.scalar() or 0

        # 解决率 =（已解决 + 已关闭 + 已取消）/ 总工单数（分母含 new，与上方 total 同口径）
        resolved_rate = (
            round(
                (by_status["resolved"] + by_status["closed"] + by_status["cancelled"]) / total,
                4,
            )
            if total
            else 0.0
        )

        return {
            "total": total,
            "pending_count": pending_count,
            "overdue_count": overdue_count,
            "resolved_rate": resolved_rate,
            "by_status": by_status,
        }

    @staticmethod
    async def get_ticket_counts_by_project(
        db: AsyncSession,
        project_ids: List[str],
    ) -> Dict[str, int]:
        """按项目批量统计工单数（项目进度管理页项目卡右上角展示用）。

        口径与 get_ticket_summary 的 total 一致：监控中的全部状态之和。
        一条 GROUP BY 取全部项目，返回 {project_id: 工单数}；
        没有工单的项目不出现在结果里（调用方按 0 兜底）。
        """
        if not project_ids:
            return {}

        query = (
            select(Task.project_id, func.count(Task.id))
            .where(
                Task.project_id.in_(project_ids),
                Task.status.in_([FRONTEND_STATUS_MAP[key] for key in MONITORED_STATUS_KEYS]),
            )
            .group_by(Task.project_id)
        )
        rows = (await db.execute(query)).all()
        return {project_id: count for project_id, count in rows}

    @staticmethod
    async def get_tickets_by_status(
        db: AsyncSession,
        status_key: str,
        skip: int = 0,
        limit: int = 20,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        if project_ids is not None and len(project_ids) == 0:
            return {"items": [], "total": 0}

        # 组合 scope key（对应仪表盘统计卡下钻，与 get_ticket_summary 同口径）：
        #   all     总工单数 = 监控中的状态（含 new）
        #   pending 待处理   = 处理中 + 暂停/挂起
        #   overdue 超时工单 = 当前阶段截止时间已过且状态为处理中（超时最久在前）
        #   within_3d/within_7d/within_14d/within_30d/over_30d
        #           账龄积压 = 流转中状态按账龄天数分桶（最老在前）
        if status_key == "all":
            filters = [Task.status.in_(MONITORED_STATUSES)]
        elif status_key == "pending":
            filters = [Task.status.in_(PENDING_STATUSES)]
        elif status_key == "overdue":
            filters = _overdue_filters()
        elif status_key in AGING_SCOPE_KEYS:
            filters = TaskDashboardService.aging_scope_filters(status_key)
        elif status_key in GROUPED_STATUS_MAP:
            filters = [Task.status.in_(GROUPED_STATUS_MAP[status_key])]
        else:
            status_enum = FRONTEND_STATUS_MAP.get(status_key)
            if status_enum is None:
                return {"items": [], "total": 0}
            filters = [Task.status == status_enum]

        count_query = select(func.count(Task.id)).where(*filters)
        if project_ids is not None:
            count_query = count_query.where(Task.project_id.in_(project_ids))
        count_result = await db.execute(count_query)
        total = count_result.scalar() or 0

        list_query = select(Task).where(*filters)
        if project_ids is not None:
            list_query = list_query.where(Task.project_id.in_(project_ids))
        # 超时工单按当前阶段截止时间升序，即超时最久在前；账龄积压 scope 按创建时间
        # 升序（最老在前）。本 scope 的过滤条件已保证 curr_step_endtime 非空，无 NULL 排序歧义。
        # 其余 scope 维持创建时间倒序。
        order_by = (
            (Task.curr_step_endtime.asc(), Task.id.desc())
            if status_key == "overdue"
            else (Task.created_at.asc(), Task.id.desc())
            if status_key in AGING_SCOPE_KEYS
            else (Task.created_at.desc(), Task.id.desc())
        )
        result = await db.execute(
            list_query.order_by(*order_by).offset(skip).limit(limit)
        )
        tasks = result.scalars().all()

        # 同步 pymysql 加载，线程池执行避免阻塞事件循环（缓存未命中时才真正查库）
        user_map = await run_in_threadpool(user_service.get_user_map)
        items = [
            {
                "id": t.id,
                "title": t.title,
                "status": t.status.value,
                "priority": t.priority.value if t.priority else "",
                "assignee_name": user_map.get(t.assigned_to, t.assigned_to) if t.assigned_to else None,
                "created_at": t.created_at.isoformat() if t.created_at else None,
                "deadline_at": t.deadline_at.isoformat() if t.deadline_at else None,
                "curr_step_endtime": t.curr_step_endtime.isoformat() if t.curr_step_endtime else None,
                # 账龄天数：账龄下钻 scope 展示「已挂 N 天」用，其余 scope 不关注
                "age_days": (
                    (datetime.now(timezone.utc).replace(tzinfo=None) - t.created_at).days
                    if status_key in AGING_SCOPE_KEYS and t.created_at else None
                ),
            }
            for t in tasks
        ]
        return {"items": items, "total": total}

    # 组织分布饼图最多展示的组织数；超出部分并入「其他」
    ORG_DISPLAY_LIMIT = 8

    @staticmethod
    async def get_source_analysis(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """工单数据来源分析 —— 工单类型分布，供「工单类型分布」看板。

        类型分布：按 task_type（problem/feature/bug/support/other）分组计数，
        统计全部工单（含 new，不做状态过滤：来源分析不关心状态）。
        提单人组织（公司/部门）分布另见 get_creator_org_analysis。
        """
        if project_ids is not None and len(project_ids) == 0:
            return {"by_type": []}

        type_query = select(Task.task_type, func.count(Task.id)).group_by(Task.task_type)
        if project_ids is not None:
            type_query = type_query.where(Task.project_id.in_(project_ids))
        type_rows = (await db.execute(type_query)).all()
        by_type = [{"key": k.value, "count": c} for k, c in type_rows]

        return {"by_type": by_type}

    @staticmethod
    async def get_creator_org_analysis(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
        company_id: Optional[str] = None,
        exclude_dept_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        """提单人组织分布 —— 按提单人公司/部门归组累加工单数量，供工单数据看板
        「提单人公司/部门分布」卡片（饼图 + 公司下拉筛选）。

        - 不传 company_id：dimension=company，按提单人所属公司（companies.name）分组；
        - 传 company_id：dimension=department，仅统计该公司提单人的工单，
          按其所属部门（departments.name）分组；
        - 传 exclude_dept_name：排除提单人所属部门为该名称的工单（如
          「除智能规划研究院」筛选），仍按公司归组，与 company_id 互斥使用；
        - 关联关系：companies.id ↔ departments.company_id，users 表以
          company_id / department_id 挂接公司/部门（工单 created_by = users.id）；
        - 提单人无公司/部门归入「未分配公司」/「未分配部门」，每个提单人的工单
          只归入一个组织；只展示 Top N，其余并入「其他」。
        companies 字段供公司下拉框选项（全部公司，按名称排序）。
        """
        # 公司下拉选项 + 公司名映射（一条轻量查询）
        companies, company_names = await TaskDashboardService.load_companies(db)
        dimension = "department" if company_id else "company"

        if project_ids is not None and len(project_ids) == 0:
            return {"dimension": dimension, "companies": companies, "by_org": []}

        # 1) 一条 GROUP BY 取「提单人 → 其提单工单数」
        creator_query = select(Task.created_by, func.count(Task.id)).group_by(Task.created_by)
        if project_ids is not None:
            creator_query = creator_query.where(Task.project_id.in_(project_ids))
        creator_rows = (await db.execute(creator_query)).all()
        tickets_by_creator = {uid: cnt for uid, cnt in creator_rows if uid}

        # 2) 提单人 → 组织标签（None = 不在所选公司内/被排除部门，不计）
        exclude_dept_ids = await TaskDashboardService.resolve_exclude_dept_ids(db, exclude_dept_name)
        creator_labels = await TaskDashboardService.resolve_creator_org_labels(
            db, list(tickets_by_creator), company_id, company_names, exclude_dept_ids,
        )

        org_counter: Counter = Counter()
        for uid, ticket_count in tickets_by_creator.items():
            label = creator_labels.get(uid)
            if label is None:
                continue
            org_counter[label] += ticket_count

        return {
            "dimension": dimension,
            "companies": companies,
            "by_org": TaskDashboardService.top_orgs(org_counter),
        }

    @staticmethod
    async def load_companies(db: AsyncSession):
        """公司下拉选项 + 公司 id→名称 映射（一条轻量查询，组织分布/周期统计共用）。"""
        company_rows = (await db.execute(select(Company.id, Company.name).order_by(Company.name))).all()
        companies = [{"id": cid, "name": name} for cid, name in company_rows]
        company_names = {cid: name for cid, name in company_rows}
        return companies, company_names

    @staticmethod
    async def resolve_exclude_dept_ids(db: AsyncSession, exclude_dept_name: Optional[str]) -> List[str]:
        """把「除某部门」筛选的部门名称解析为部门 id 列表（同名部门全部排除）。"""
        if not exclude_dept_name:
            return []
        rows = (await db.execute(
            select(Department.id).where(Department.name == exclude_dept_name)
        )).all()
        return [row[0] for row in rows]

    @staticmethod
    async def resolve_creator_org_labels(
        db: AsyncSession,
        creator_ids: List[str],
        company_id: Optional[str],
        company_names: Dict[str, str],
        exclude_dept_ids: Optional[List[str]] = None,
    ) -> Dict[str, Optional[str]]:
        """批量把提单人 id 映射为组织标签（与 get_creator_org_analysis 同口径）。

        - 不传 company_id：标签 = 公司名，无公司归「未分配公司」；
        - 传 company_id：仅该公司提单人有标签（部门名 / 「未分配部门」），
          其余返回 None 表示不计入；
        - 传 exclude_dept_ids：提单人属于这些部门之一时返回 None（「除某部门」
          筛选，优先于公司/部门归组）。
        两条 SQL（users 归属 + 该公司部门名），避免循环内逐行查库。
        """
        if not creator_ids:
            return {}
        org_rows = (await db.execute(
            select(UserDB.id, UserDB.company_id, UserDB.department_id)
            .where(UserDB.id.in_(creator_ids))
        )).all()
        user_org = {uid: (cid, did) for uid, cid, did in org_rows}

        dept_names: Dict[str, str] = {}
        if company_id:
            dept_rows = (await db.execute(
                select(Department.id, Department.name).where(Department.company_id == company_id)
            )).all()
            dept_names = {did: name for did, name in dept_rows}

        labels: Dict[str, Optional[str]] = {}
        for uid in creator_ids:
            cid, did = user_org.get(uid, (None, None))
            if exclude_dept_ids and did in exclude_dept_ids:
                # 「除某部门」：该部门提单人的工单不计入任何组织
                labels[uid] = None
            elif company_id:
                # 选择公司后仅统计该公司提单人的工单
                labels[uid] = dept_names.get(did or "", "未分配部门") if cid == company_id else None
            else:
                labels[uid] = company_names.get(cid or "", "未分配公司")
        return labels

    @staticmethod
    def top_orgs(org_counter: Counter) -> List[Dict[str, Any]]:
        """只展示 Top N 组织，其余并入「其他」，避免饼图图例过长。"""
        top = org_counter.most_common(TaskDashboardService.ORG_DISPLAY_LIMIT - 1)
        rest_count = sum(org_counter.values()) - sum(c for _, c in top)
        by_org = [{"label": name, "count": c} for name, c in top]
        if rest_count > 0:
            by_org.append({"label": "其他", "count": rest_count})
        return by_org

    # 接单人响应时间分桶（秒）：≤15分钟 / ≤1小时 / ≤4小时 / 其他（>4小时）
    RESPONSE_BUCKETS = {
        "within_15m": (0, 15 * 60, "15分钟内"),
        "within_1h": (15 * 60, 60 * 60, "1h内"),
        "within_4h": (60 * 60, 4 * 60 * 60, "4h内"),
        "other": (4 * 60 * 60, None, "其他"),
    }

    @staticmethod
    async def get_response_time_analysis(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """接单人响应时间分析 —— 处理人第一次点开工单时间 与 新建工单时间的差值。

        响应时间口径（对应工单详情页「工单动态」中的查看记录）：
        - 处理人 = 工单 assigned_to（与 operation_log_service.get_role_prefix 同用
          same_identity 判断，保证与动态里【处理人】前缀的展示口径一致）；
        - 第一次点开 = 该处理人在本工单上的最早一条 VIEW 操作日志
          （log_view 自带 5 分钟去重，同一查看会话不会重复计数）；
        - 差值 = VIEW 时间 - 工单 created_at，按 RESPONSE_BUCKETS 分桶。

        未指派处理人 / 处理人从未点开过的工单不参与分桶（不计入 responded），
        只计入 total，避免「没点开」被误读为「响应极慢」。

        性能设计：SQL 只负责取数——VIEW 日志 JOIN 工单表一次带出
        assigned_to / created_at，不做 MIN/GROUP BY 聚合、不用巨型 task_id IN
        列表；每单最早一次查看、处理人匹配、耗时计算与分桶全部在 Python 侧
        完成，避免 MySQL 对大 IN + GROUP BY 走临时表/filesort。
        """
        if project_ids is not None and len(project_ids) == 0:
            return {"total": 0, "responded": 0, "by_bucket": []}

        # 1) 范围内工单总数（仅 COUNT，不拉全量工单行）
        t0 = time.monotonic()
        total_query = select(func.count(Task.id))
        if project_ids is not None:
            total_query = total_query.where(Task.project_id.in_(project_ids))
        total = (await db.execute(total_query)).scalar() or 0
        logger.info(
            "[dashboard response-time] COUNT 工单总数=%s 耗时 %.0fms (scope=%s)",
            total,
            (time.monotonic() - t0) * 1000,
            "all" if project_ids is None else f"{len(project_ids)}个项目",
        )
        if total == 0:
            return {"total": 0, "responded": 0, "by_bucket": []}

        # 2) VIEW 日志原始行：JOIN 工单表补齐处理人与创建时间，纯取数不聚合
        t1 = time.monotonic()
        view_query = (
            select(
                TaskOperationLog.task_id,
                TaskOperationLog.operator,
                TaskOperationLog.created_at,
                Task.assigned_to,
                Task.created_at,
            )
            .join(Task, Task.id == TaskOperationLog.task_id)
            .where(TaskOperationLog.operation_type == OperationType.VIEW)
        )
        if project_ids is not None:
            view_query = view_query.where(Task.project_id.in_(project_ids))
        view_rows = (await db.execute(view_query)).all()
        logger.info(
            "[dashboard response-time] JOIN 取 VIEW 日志 %d 行 耗时 %.0fms",
            len(view_rows),
            (time.monotonic() - t1) * 1000,
        )

        # 2b) 预建操作人/处理人身份映射 + 3) Python 侧取每单处理人最早一次查看
        t2 = time.monotonic()
        response_seconds = await TaskDashboardService.resolve_response_seconds(db, view_rows)
        by_bucket = TaskDashboardService.bucket_response_seconds(response_seconds.values())
        logger.info(
            "[dashboard response-time] Python 计算/分桶耗时 %.0fms, responded=%d",
            (time.monotonic() - t2) * 1000,
            len(response_seconds),
        )

        return {
            "total": total,
            "responded": len(response_seconds),
            "by_bucket": by_bucket,
        }

    @staticmethod
    async def resolve_response_seconds(db: AsyncSession, view_rows) -> Dict[int, float]:
        """由 VIEW 日志原始行算出每单「处理人首次点开 - 创建」的响应秒数。

        view_rows 每行为 (task_id, operator, viewed_at, assigned_to, task_created_at)。
        仅处理人本人的查看参与；未指派 / 处理人从未点开的工单不出现在结果中。
        """
        # 预建操作人/处理人身份映射：一次批量查 users 表拿 id/username，
        # 热循环不再逐行调 same_identity（该函数字符串不等时会同步查库 2 次，
        # 曾导致 5870 行日志 Python 计算耗时 35s+）
        t1b = time.monotonic()
        operators = {row[1] for row in view_rows if row[1]}
        assignees = {row[3] for row in view_rows if row[3]}
        identity_values = operators | assignees
        identity_map: Dict[str, Set[str]] = {}
        if identity_values:
            values = list(identity_values)
            user_rows = (
                await db.execute(
                    select(UserDB.id, UserDB.username).where(
                        or_(UserDB.username.in_(values), UserDB.id.in_(values))
                    )
                )
            ).all()
            key_sets: Dict[str, Set[str]] = {}
            for uid, uname in user_rows:
                keys = {uid, uname}
                key_sets[uid] = keys
                key_sets[uname] = keys
            for v in values:
                identity_map[v] = key_sets.get(v, {v})
        logger.info(
            "[dashboard response-time] 批量取用户身份 %d 个值耗时 %.0fms",
            len(identity_values),
            (time.monotonic() - t1b) * 1000,
        )

        # 只保留处理人本人的查看，取每单最早一条
        first_view: Dict[int, datetime] = {}
        created_map: Dict[int, datetime] = {}
        for task_id, operator, viewed_at, assignee, task_created in view_rows:
            if viewed_at is None:
                continue
            if not assignee:
                continue
            # 身份互认（id/username 均认），与 same_identity 同语义但纯内存比较
            if not (identity_map.get(operator, {operator}) & identity_map.get(assignee, {assignee})):
                continue  # 创建人/他人查看不算接单人响应
            cur = first_view.get(task_id)
            if cur is None or viewed_at < cur:
                first_view[task_id] = viewed_at
                created_map[task_id] = task_created

        return {
            task_id: max((viewed_at - created_map[task_id]).total_seconds(), 0)
            for task_id, viewed_at in first_view.items()
            if created_map.get(task_id) is not None
        }

    @staticmethod
    def bucket_response_seconds(seconds_iter) -> List[Dict[str, Any]]:
        """响应秒数按 RESPONSE_BUCKETS 分桶，返回前端环图用的 by_bucket 列表。"""
        bucket_counts: Dict[str, int] = {key: 0 for key in TaskDashboardService.RESPONSE_BUCKETS}
        for elapsed in seconds_iter:
            for key, (_lo, hi, _label) in TaskDashboardService.RESPONSE_BUCKETS.items():
                if hi is None or elapsed <= hi:
                    bucket_counts[key] += 1
                    break
        return [
            {"key": key, "label": label, "count": bucket_counts[key]}
            for key, (_lo, _hi, label) in TaskDashboardService.RESPONSE_BUCKETS.items()
        ]

    @staticmethod
    async def get_avg_close_time_analysis(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """各类型工单平均完单耗时 —— 按 task_type 分组统计「关闭时间 - 创建时间」的平均值。

        完单耗时口径 = closed_at - created_at，仅统计已关闭工单（closed_at 非空，
        与类型分布一致不按状态过滤：未关闭的工单没有完单时间，不计入即不会被误算为 0 耗时）。
        结果按平均耗时降序排列，方便前端横向条形图「最长的在最上面」。

        SQL 端聚合：AVG(GREATEST(0, TIMESTAMPDIFF(SECOND, created_at, closed_at)))，
        避免把全部已关闭工单行拉回 Python 逐行计算；TIMESTAMPDIFF 按整秒截断，
        与原先逐行 total_seconds() 的差异在亚秒级，可忽略。GREATEST(0, ...) 对应
        原来的 max(elapsed, 0) 负值钳制。
        """
        if project_ids is not None and len(project_ids) == 0:
            return {"by_type": []}

        elapsed_seconds = func.greatest(
            0,
            func.timestampdiff(text("SECOND"), Task.created_at, Task.closed_at),
        )
        query = (
            select(Task.task_type, func.count(Task.id), func.avg(elapsed_seconds))
            .where(Task.closed_at.isnot(None))
            .group_by(Task.task_type)
        )
        if project_ids is not None:
            query = query.where(Task.project_id.in_(project_ids))
        rows = (await db.execute(query)).all()

        by_type = [
            {
                "key": task_type.value,
                "count": count,
                "avg_seconds": round(float(avg_seconds)) if avg_seconds is not None else 0,
            }
            for task_type, count, avg_seconds in rows
        ]
        by_type.sort(key=lambda item: item["avg_seconds"], reverse=True)

        return {"by_type": by_type}

    @staticmethod
    def _aging_expr():
        """账龄天数表达式 = DATEDIFF(NOW(), created_at)，供分桶/筛选共用。

        用 DATEDIFF 而非 TIMESTAMPDIFF(DAY, ...)：前者在 MySQL 与 SQLite
        （测试注册同名自定义函数）都是普通函数调用，unit 无关键字语法差异。
        """
        return func.datediff(func.now(), Task.created_at)

    @staticmethod
    async def get_ticket_aging_analysis(
        db: AsyncSession,
        project_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """工单账龄积压分析 —— 流转中（未关闭）工单从创建到现在的存活天数分桶。

        口径：只统计流转中状态（new / in_progress / pending_requested / pending /
        unsolvable_requested / unsolvable），与「超时工单」互补而非同一口径——
        超时看 curr_step_endtime 是否已过，账龄看工单整体活了多久。
        分桶阈值写死为常量 AGING_BUCKETS（≤3 / 4-7 / 8-14 / 15-30 / >30 天），
        与响应时间分桶 RESPONSE_BUCKETS 同为常量风格，后续可配置化。

        SQL 端聚合：一条 CASE WHEN + GROUP BY 同时取各桶计数与最老账龄，
        不拉全量行回 Python；top_stale 单独 LIMIT 5（>30 天、最老在前）。
        """
        if project_ids is not None and len(project_ids) == 0:
            return {
                "total_open": 0,
                "max_age_days": 0,
                "by_bucket": [{"key": key, "label": label, "count": 0} for key, _up, label in AGING_BUCKETS],
                "top_stale": [],
            }

        aging_days = TaskDashboardService._aging_expr()
        bucket_expr = case(
            (aging_days <= 3, "within_3d"),
            (aging_days <= 7, "within_7d"),
            (aging_days <= 14, "within_14d"),
            (aging_days <= 30, "within_30d"),
            else_="over_30d",
        )
        bucket_query = (
            select(bucket_expr.label("bucket"), func.count(Task.id), func.max(aging_days))
            .where(Task.status.in_(OPEN_AGING_STATUSES))
            .group_by("bucket")
        )
        if project_ids is not None:
            bucket_query = bucket_query.where(Task.project_id.in_(project_ids))
        bucket_rows = (await db.execute(bucket_query)).all()
        bucket_counts = {bucket: count for bucket, count, _max in bucket_rows}

        max_age_days = 0
        for _bucket, _count, max_days in bucket_rows:
            if max_days is not None:
                max_age_days = max(max_age_days, int(max_days))

        by_bucket = [
            {"key": key, "label": label, "count": bucket_counts.get(key, 0)}
            for key, _upper, label in AGING_BUCKETS
        ]

        # >30 天积压工单 TOP 5：最老在前，带处理人显示名
        stale_query = (
            select(Task.id, Task.title, Task.project_name, Task.assigned_to,
                   Task.created_at, aging_days.label("age_days"))
            .where(Task.status.in_(OPEN_AGING_STATUSES), aging_days > 30)
            .order_by(Task.created_at.asc(), Task.id.asc())
            .limit(5)
        )
        if project_ids is not None:
            stale_query = stale_query.where(Task.project_id.in_(project_ids))
        stale_rows = (await db.execute(stale_query)).all()

        assignee_ids = {row[3] for row in stale_rows if row[3]}
        user_map = {}
        if assignee_ids:
            user_map = await run_in_threadpool(user_service.get_user_map)

        top_stale = [
            {
                "id": task_id,
                "title": title,
                "age_days": int(age) if age is not None else 0,
                "project_name": project_name or "",
                "assignee_name": user_map.get(assignee, assignee) if assignee else None,
            }
            for task_id, title, project_name, assignee, _created, age in stale_rows
        ]

        return {
            "total_open": sum(bucket_counts.values()),
            "max_age_days": max_age_days,
            "by_bucket": by_bucket,
            "top_stale": top_stale,
        }

    @staticmethod
    def aging_scope_filters(status_key: str) -> List[Any]:
        """账龄下钻 scope 的过滤条件（与 get_ticket_aging_analysis 分桶同边界）。"""
        max_days = AGING_SCOPE_MAX_DAYS[status_key]
        aging_days = TaskDashboardService._aging_expr()
        filters = [Task.status.in_(OPEN_AGING_STATUSES)]
        if max_days is None:
            filters.append(aging_days > 30)
        else:
            # 上一桶的上界 +1 为本桶下界（within_3d 下界即 0，无需限制）
            lower = None
            for key, upper, _label in AGING_BUCKETS:
                if key == status_key:
                    break
                lower = upper
            if lower is not None:
                filters.append(aging_days > lower)
            filters.append(aging_days <= max_days)
        return filters


task_dashboard_service = TaskDashboardService()
