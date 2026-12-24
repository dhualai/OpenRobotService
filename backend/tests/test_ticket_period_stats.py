"""工单数据看板「限定时间窗 + 同比趋势」统计（ticket_period_stats_service）单测。

两部分：
- 日历纯函数：周期起止 / key / 去年同期（含 ISO 第 53 周、闰日回退）；
- 服务整体：SQLite 内存库灌入 tasks / task_operation_logs / users / companies / departments，
  校验本期窗口统计、去年同期对照与趋势序列的归期、同比、组织 TopN 折叠口径。
"""
from datetime import date, datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import Integer, MetaData, create_engine

from app.models.base import Base
from app.models.task import OperationType, TaskStatus, TaskType
from app.modules.admin.api.dashboard import get_ticket_period_stats
from app.modules.admin.services import ticket_period_stats_service as svc
from app.modules.admin.services.ticket_period_stats_service import (
    BUSINESS_TZ,
    MAX_WINDOW_SIZE,
    TREND_PERIODS,
    TicketPeriodStatsService,
    build_periods,
    local_date_of,
    period_end,
    period_key,
    period_start,
    same_period_last_year,
    shift_period,
    to_utc_naive,
)


class TestPeriodCalendar(TestCase):
    def test_period_start_and_end_by_granularity(self):
        day = date(2026, 12, 8)  # 周二
        for granularity, start, end in [
            ('day', date(2026, 12, 8), date(2026, 12, 9)),
            ('week', date(2026, 12, 7), date(2026, 12, 14)),
            ('month', date(2026, 12, 1), date(2027, 1, 1)),
            ('quarter', date(2026, 10, 1), date(2027, 1, 1)),
            ('year', date(2026, 1, 1), date(2027, 1, 1)),
        ]:
            with self.subTest(granularity=granularity):
                self.assertEqual(period_start(granularity, day), start)
                self.assertEqual(period_end(granularity, start), end)

    def test_period_key_is_stable_and_shift_crosses_year(self):
        self.assertEqual(period_key('day', date(2026, 12, 8)), '2026-12-08')
        self.assertEqual(period_key('week', date(2026, 12, 7)), '2026-W50')
        self.assertEqual(period_key('month', date(2026, 12, 1)), '2026-12')
        self.assertEqual(period_key('quarter', date(2026, 10, 1)), '2026-Q4')
        self.assertEqual(period_key('year', date(2026, 1, 1)), '2026')
        self.assertEqual(shift_period('month', date(2026, 1, 1), -1), date(2025, 12, 1))
        self.assertEqual(shift_period('quarter', date(2026, 1, 1), -2), date(2025, 7, 1))
        self.assertEqual(shift_period('week', date(2026, 1, 5), -1), date(2025, 12, 29))

    def test_same_period_last_year_handles_leap_day_and_week_53(self):
        self.assertEqual(same_period_last_year('day', date(2024, 2, 29)), date(2023, 2, 28))
        self.assertEqual(same_period_last_year('month', date(2026, 12, 1)), date(2025, 12, 1))
        self.assertEqual(same_period_last_year('quarter', date(2026, 10, 1)), date(2025, 10, 1))
        self.assertEqual(same_period_last_year('year', date(2026, 1, 1)), date(2025, 1, 1))
        # 2026-W50 → 2025-W50（周一）
        self.assertEqual(same_period_last_year('week', date(2026, 12, 7)), date(2025, 12, 8))
        # 2020 有第 53 周（12-28 起），2019 没有 → 回退到 2019-W52
        self.assertEqual(same_period_last_year('week', date(2020, 12, 28)), date(2019, 12, 23))

    def test_build_periods_counts_and_order(self):
        for granularity, count in TREND_PERIODS.items():
            with self.subTest(granularity=granularity):
                starts, compare = build_periods(granularity, date(2026, 12, 8))
                self.assertEqual(len(starts), count)
                self.assertEqual(len(compare), count)
                self.assertEqual(starts[-1], period_start(granularity, date(2026, 12, 8)))
                self.assertEqual(starts, sorted(starts))
                self.assertTrue(all(c < s for c, s in zip(compare, starts)))

    def test_business_timezone_roundtrip(self):
        # 东八区 2026-12-08 00:00 = UTC 2026-12-07 16:00
        self.assertEqual(to_utc_naive(date(2026, 12, 8)), datetime(2026, 12, 7, 16, 0))
        self.assertEqual(local_date_of(datetime(2026, 12, 7, 16, 0)), date(2026, 12, 8))
        self.assertEqual(local_date_of(datetime(2026, 12, 7, 15, 59)), date(2026, 12, 7))


class _SqliteDb:
    def __init__(self, connection):
        self.connection = connection

    async def execute(self, query):
        return self.connection.execute(query)


class TestTicketPeriodStatsService(IsolatedAsyncioTestCase):
    """锚点 2026-12-08（周二），月粒度：本期 2026-12，去年同期 2025-12。"""

    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        metadata = MetaData()
        for name in ('companies', 'departments', 'users', 'tasks', 'task_operation_logs'):
            Base.metadata.tables[name].to_metadata(metadata)
        for column_name in ('job_level', 'timezone_locked'):
            metadata.tables['users'].c[column_name].type = Integer()
        metadata.create_all(self.engine)
        self.connection = self.engine.connect()
        self.db = _SqliteDb(self.connection)
        self.tables = metadata.tables
        # 固定「现在」：2026-12-08 08:00 UTC，超时判断用
        self.now = datetime(2026, 12, 8, 8, 0, 0)
        clock = patch.object(svc, 'datetime', wraps=datetime)
        self.clock = clock.start()
        self.clock.now.side_effect = lambda tz=None: (
            self.now.replace(tzinfo=timezone.utc).astimezone(tz) if tz is not None else self.now
        )
        self.addCleanup(clock.stop)
        self.task_seq = 0
        self.log_seq = 0

        self.connection.execute(self.tables['companies'].insert(), [
            {'id': 'C1', 'name': '甲公司'},
            {'id': 'C2', 'name': '乙公司'},
        ])
        self.connection.execute(self.tables['departments'].insert(), [
            {'id': 'D1', 'name': '实施部', 'company_id': 'C1'},
        ])
        self.connection.execute(self.tables['users'].insert(), [
            {'id': 'u1', 'username': 'alice', 'password_hash': 'x', 'status': 'active', 'company_id': 'C1', 'department_id': 'D1'},
            {'id': 'u2', 'username': 'bob', 'password_hash': 'x', 'status': 'active', 'company_id': 'C2', 'department_id': None},
            {'id': 'u3', 'username': 'carol', 'password_hash': 'x', 'status': 'active', 'company_id': None, 'department_id': None},
            {'id': 'h1', 'username': 'handler', 'password_hash': 'x', 'status': 'active', 'company_id': None, 'department_id': None},
        ])

    def tearDown(self):
        self.connection.close()
        self.engine.dispose()

    def add_task(self, local_day: date, hour=10, **overrides):
        """按东八区自然日落库（转 naive UTC），返回 task_id。"""
        self.task_seq += 1
        created = to_utc_naive(local_day) + timedelta(hours=hour)
        row = {
            'id': self.task_seq,
            'title': f'T{self.task_seq}',
            'description': '',
            'task_type': TaskType.PROBLEM,
            'status': TaskStatus.NEW,
            'created_by': 'u1',
            'project_id': 'P1',
            'created_at': created,
            'updated_at': created,
            **overrides,
        }
        self.connection.execute(self.tables['tasks'].insert(), [row])
        return self.task_seq, created

    def add_view(self, task_id, operator, viewed_at):
        self.log_seq += 1
        self.connection.execute(self.tables['task_operation_logs'].insert(), [{
            'id': self.log_seq, 'task_id': task_id, 'operation_type': OperationType.VIEW,
            'operator': operator, 'created_at': viewed_at,
        }])

    async def test_month_window_compare_and_trend(self):
        # 本期 2026-12：3 单（bug×2 来自 u1/甲公司，problem×1 来自 u2/乙公司）
        t1, c1 = self.add_task(date(2026, 12, 1), task_type=TaskType.BUG, status=TaskStatus.CLOSED,
                               assigned_to='h1')
        self.connection.execute(
            self.tables['tasks'].update().where(self.tables['tasks'].c.id == t1)
            .values(closed_at=c1 + timedelta(hours=2)),
        )
        t2, c2 = self.add_task(date(2026, 12, 5), task_type=TaskType.BUG, status=TaskStatus.IN_PROGRESS,
                               assigned_to='handler', curr_step_endtime=self.now - timedelta(hours=1))
        t3, _ = self.add_task(date(2026, 12, 8), created_by='u2', status=TaskStatus.RESOLVED)
        # 东八区 12-01 00:00 = UTC 11-30 16:00 → 必须归入 12 月（时区边界）
        t4, _ = self.add_task(date(2026, 12, 1), hour=0, created_by='u3')
        # 去年同期 2025-12：2 单
        self.add_task(date(2025, 12, 20), task_type=TaskType.BUG)
        self.add_task(date(2025, 12, 31), created_by='u2', status=TaskStatus.CANCELED)
        # 窗口外（单月窗口只含 2026-12）与去年窗口外（不应出现在趋势/聚合中）
        self.add_task(date(2026, 11, 15))
        self.add_task(date(2025, 11, 15))
        self.add_task(date(2024, 12, 15))
        # 不在项目 P1 的工单
        self.add_task(date(2026, 12, 2), project_id='P9')

        # 响应：t1 处理人 h1 10 分钟后查看（且先有创建人查看，不算）；t2 处理人按 username 匹配 30 分钟
        self.add_view(t1, 'alice', c1 + timedelta(minutes=1))
        self.add_view(t1, 'h1', c1 + timedelta(minutes=10))
        self.add_view(t1, 'h1', c1 + timedelta(minutes=50))
        self.add_view(t2, 'h1', c2 + timedelta(minutes=30))

        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'month', anchor=date(2026, 12, 8), project_ids=['P1'],
        )

        self.assertEqual(data['window']['key'], '2026-12')
        self.assertEqual(data['window']['title'], '2026年12月')
        self.assertEqual(data['compare_window']['key'], '2025-12')

        cur = data['current']
        self.assertEqual(cur['tickets']['total'], 4)
        self.assertEqual(cur['tickets']['by_status']['new'], 1)
        self.assertEqual(cur['tickets']['by_status']['closed'], 1)
        self.assertEqual(cur['tickets']['pending_count'], 1)
        self.assertEqual(cur['tickets']['overdue_count'], 1)
        self.assertEqual(cur['tickets']['resolved_rate'], 0.5)
        self.assertEqual({t['key']: t['count'] for t in cur['source']['by_type']}, {'bug': 2, 'problem': 2})
        self.assertEqual(cur['avg_close_time']['by_type'], [{'key': 'bug', 'count': 1, 'avg_seconds': 7200}])
        self.assertEqual(cur['response_time']['total'], 4)
        self.assertEqual(cur['response_time']['responded'], 2)
        self.assertEqual(cur['response_time']['avg_seconds'], 1200)
        self.assertEqual(
            {b['key']: b['count'] for b in cur['response_time']['by_bucket']},
            {'within_15m': 1, 'within_1h': 1, 'within_4h': 0, 'other': 0},
        )
        self.assertEqual(cur['creator_org']['dimension'], 'company')
        self.assertEqual(
            cur['creator_org']['by_org'],
            [{'label': '甲公司', 'count': 2}, {'label': '乙公司', 'count': 1}, {'label': '未分配公司', 'count': 1}],
        )

        cmp = data['compare']
        self.assertEqual(cmp['tickets']['total'], 2)
        self.assertEqual(cmp['tickets']['by_status']['cancelled'], 1)
        self.assertEqual({t['key']: t['count'] for t in cmp['source']['by_type']}, {'bug': 1, 'problem': 1})
        self.assertEqual(cmp['response_time']['responded'], 0)
        self.assertIsNone(cmp['response_time']['avg_seconds'])

        trend = data['trend']
        # 趋势序列 = 窗口内各期（窗口 1 个月 → 横坐标只有 2026-12 一期）
        self.assertEqual(len(trend['periods']), 1)
        self.assertEqual([p['key'] for p in trend['periods']], ['2026-12'])
        self.assertEqual([p['key'] for p in trend['compare_periods']], ['2025-12'])
        self.assertEqual(trend['tickets']['current']['total'], [4])
        self.assertEqual(trend['tickets']['last_year']['total'], [2])
        self.assertEqual(sum(trend['tickets']['current']['total']), 4)
        self.assertEqual(sum(trend['tickets']['last_year']['total']), 2)
        self.assertEqual(trend['source']['keys'], ['bug', 'problem'])
        self.assertEqual(trend['source']['current']['bug'], [2])
        self.assertEqual(trend['source']['last_year']['bug'], [1])
        self.assertEqual(trend['response_time']['current']['avg_minutes'], [20.0])
        # 无响应数据的周期：同比趋势 avg_minutes 默认 0（而非 None）
        self.assertEqual(trend['response_time']['last_year']['avg_minutes'], [0.0])
        self.assertEqual(trend['response_time']['current']['responded'], [2])
        self.assertEqual(trend['creator_org']['keys'], ['甲公司', '乙公司', '未分配公司', '其他'])
        self.assertEqual(trend['creator_org']['current']['甲公司'], [2])
        self.assertEqual(trend['creator_org']['last_year']['乙公司'], [1])

    async def test_window_size_aggregates_multiple_periods(self):
        # 月粒度窗口 2 个月：本期 2026-11 + 2026-12，同比去年同起止同长度（2025-11 + 2025-12）
        self.add_task(date(2026, 12, 1), task_type=TaskType.BUG)
        self.add_task(date(2026, 11, 15), task_type=TaskType.BUG)
        self.add_task(date(2026, 10, 15))  # 窗口外，不计
        self.add_task(date(2025, 12, 1))
        self.add_task(date(2025, 11, 1))
        self.add_task(date(2025, 10, 1))  # 去年窗口外，不计
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'month', anchor=date(2026, 12, 8), window_size=2,
        )
        win = data['window']
        self.assertEqual(win['key'], '2026-12')  # 锚点周期 key 保持
        self.assertEqual(win['start'], '2026-11-01')
        self.assertEqual(win['end'], '2027-01-01')
        self.assertEqual(win['size'], 2)
        self.assertEqual(win['title'], '2026年11月1日 – 12月31日')
        cmp_win = data['compare_window']
        self.assertEqual(cmp_win['start'], '2025-11-01')
        self.assertEqual(cmp_win['end'], '2026-01-01')
        self.assertEqual(cmp_win['title'], '2025年11月1日 – 12月31日')
        # 窗口聚合：各卡片统计 = 窗口内周期合并
        self.assertEqual(data['current']['tickets']['total'], 2)
        self.assertEqual(data['current']['source']['by_type'], [{'key': 'bug', 'count': 2}])
        self.assertEqual(data['compare']['tickets']['total'], 2)
        # 趋势序列 = 窗口内各期（2 个月），横坐标随窗口变化
        trend = data['trend']
        self.assertEqual(len(trend['periods']), 2)
        self.assertEqual([p['key'] for p in trend['periods']], ['2026-11', '2026-12'])
        self.assertEqual(trend['tickets']['current']['total'], [1, 1])
        self.assertEqual(trend['tickets']['last_year']['total'], [1, 1])

    async def test_day_window_three_days_and_size_clamped(self):
        self.add_task(date(2026, 12, 8))
        self.add_task(date(2026, 12, 7))
        self.add_task(date(2026, 12, 6))
        self.add_task(date(2026, 12, 5))  # 窗口外，不计
        self.add_task(date(2025, 12, 8))
        self.add_task(date(2025, 12, 6))
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'day', anchor=date(2026, 12, 8), window_size=3,
        )
        self.assertEqual(data['window']['start'], '2026-12-06')
        self.assertEqual(data['window']['end'], '2026-12-09')
        self.assertEqual(data['window']['title'], '2026年12月6日 – 12月8日')
        self.assertEqual(data['current']['tickets']['total'], 3)
        self.assertEqual(data['compare_window']['start'], '2025-12-06')
        self.assertEqual(data['compare_window']['end'], '2025-12-09')
        self.assertEqual(data['compare']['tickets']['total'], 2)
        # 窗口大小超出粒度上限时夹到上限，趋势序列扩展到窗口长度
        clamped = await TicketPeriodStatsService.get_period_stats(
            self.db, 'day', anchor=date(2026, 12, 8), window_size=999,
        )
        self.assertEqual(clamped['window']['size'], MAX_WINDOW_SIZE['day'])
        self.assertEqual(len(clamped['trend']['periods']), MAX_WINDOW_SIZE['day'])
        self.assertEqual(clamped['window']['start'], clamped['trend']['periods'][0]['start'])

    async def test_window_size_extends_trend_beyond_default(self):
        # 自定义窗口 45 天：趋势序列 = 窗口内 45 期，窗口覆盖 45 天
        self.add_task(date(2026, 12, 8))
        self.add_task(date(2026, 11, 1))  # 窗口内（45 天前，仍含）
        self.add_task(date(2026, 10, 25))  # 第 45 天（含）
        self.add_task(date(2026, 10, 24))  # 窗口外（第 46 天，不计）
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'day', anchor=date(2026, 12, 8), window_size=45,
        )
        self.assertEqual(data['window']['size'], 45)
        self.assertEqual(data['window']['start'], '2026-10-25')
        self.assertEqual(data['window']['end'], '2026-12-09')
        self.assertEqual(data['current']['tickets']['total'], 3)
        self.assertEqual(len(data['trend']['periods']), 45)
        self.assertEqual(data['trend']['periods'][0]['start'], '2026-10-25')
        self.assertEqual(data['trend']['tickets']['current']['total'][-1], 1)
        self.assertEqual(sum(data['trend']['tickets']['current']['total']), 3)

    async def test_department_dimension_only_counts_selected_company(self):
        self.add_task(date(2026, 12, 1))                   # u1 → 甲公司/实施部
        self.add_task(date(2026, 12, 2), created_by='u2')  # 乙公司，不计
        self.add_task(date(2026, 12, 3), created_by='u3')  # 无公司，不计
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'month', anchor=date(2026, 12, 8), company_id='C1',
        )
        org = data['current']['creator_org']
        self.assertEqual(org['dimension'], 'department')
        self.assertEqual(sorted(c['id'] for c in org['companies']), ['C1', 'C2'])
        self.assertEqual(org['by_org'], [{'label': '实施部', 'count': 1}])
        self.assertEqual(data['trend']['creator_org']['keys'], ['实施部', '其他'])
        self.assertEqual(data['trend']['creator_org']['current']['实施部'][-1], 1)
        self.assertEqual(data['current']['tickets']['total'], 3)

    async def test_week_and_day_boundaries_follow_business_timezone(self):
        # 东八区 2026-12-07（周一）00:10 → 属本周/本日；12-06 23:50 → 上周/前一日
        self.add_task(date(2026, 12, 7), hour=0)
        self.connection.execute(
            self.tables['tasks'].update().where(self.tables['tasks'].c.id == 1)
            .values(created_at=to_utc_naive(date(2026, 12, 7)) + timedelta(minutes=10)),
        )
        self.add_task(date(2026, 12, 6), hour=23)
        week = await TicketPeriodStatsService.get_period_stats(self.db, 'week', anchor=date(2026, 12, 7))
        self.assertEqual(week['window']['key'], '2026-W50')
        self.assertEqual(week['current']['tickets']['total'], 1)
        self.assertEqual(week['trend']['tickets']['current']['total'], [1])  # 趋势=窗口内各期（1 周）
        day = await TicketPeriodStatsService.get_period_stats(self.db, 'day', anchor=date(2026, 12, 7))
        self.assertEqual(day['window']['key'], '2026-12-07')
        self.assertEqual(day['current']['tickets']['total'], 1)
        self.assertEqual(day['trend']['tickets']['current']['total'], [1])
        self.assertEqual(len(day['trend']['periods']), 1)

    async def test_year_granularity_compare_is_previous_year(self):
        self.add_task(date(2026, 3, 1))
        self.add_task(date(2025, 6, 1))
        self.add_task(date(2025, 7, 1))
        data = await TicketPeriodStatsService.get_period_stats(self.db, 'year', anchor=date(2026, 12, 8))
        self.assertEqual(data['window']['key'], '2026')
        self.assertEqual(data['compare_window']['key'], '2025')
        self.assertEqual(data['current']['tickets']['total'], 1)
        self.assertEqual(data['compare']['tickets']['total'], 2)
        # 窗口 1 年：趋势只有 2026 一期；年粒度下同一行同时落在「当前 2026 期」和「2025 的去年同期」
        self.assertEqual(data['trend']['tickets']['current']['total'], [1])
        self.assertEqual(data['trend']['tickets']['last_year']['total'], [2])

    async def test_empty_project_scope_returns_zero_series(self):
        self.add_task(date(2026, 12, 1))
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'quarter', anchor=date(2026, 12, 8), project_ids=[],
        )
        self.assertEqual(data['current']['tickets']['total'], 0)
        self.assertEqual(data['current']['creator_org']['by_org'], [])
        self.assertEqual(data['trend']['tickets']['current']['total'], [0])  # 趋势=窗口内各期（1 季）
        self.assertEqual(data['trend']['source']['keys'], [])

    async def test_exclude_dept_filters_creator_org_only(self):
        # 「除智能规划研究院」：该部门提单人的工单不计入组织分布，其余卡片不受影响（与 company_id 同口径）
        self.connection.execute(self.tables['departments'].insert(), [
            {'id': 'D2', 'name': '智能规划研究院', 'company_id': 'C1'},
        ])
        self.connection.execute(self.tables['users'].insert(), [
            {'id': 'u5', 'username': 'erin', 'password_hash': 'x', 'status': 'active',
             'company_id': 'C1', 'department_id': 'D2'},
        ])
        self.add_task(date(2026, 12, 1))                  # u1 → 甲公司/实施部
        self.add_task(date(2026, 12, 2), created_by='u5')  # 智能规划研究院（属甲公司）→ 排除
        data = await TicketPeriodStatsService.get_period_stats(
            self.db, 'month', anchor=date(2026, 12, 8), exclude_dept_name='智能规划研究院',
        )
        # 只影响 creator_org：tickets 总数不变，组织分布不含被排除部门提单人的工单
        self.assertEqual(data['current']['tickets']['total'], 2)
        self.assertEqual(data['current']['creator_org']['dimension'], 'company')
        self.assertEqual(data['current']['creator_org']['by_org'], [{'label': '甲公司', 'count': 1}])
        self.assertEqual(data['trend']['creator_org']['current']['甲公司'], [1])
        # 不排除时两单都计入甲公司
        plain = await TicketPeriodStatsService.get_period_stats(
            self.db, 'month', anchor=date(2026, 12, 8),
        )
        self.assertEqual(plain['current']['creator_org']['by_org'], [{'label': '甲公司', 'count': 2}])

    async def test_creator_org_analysis_excludes_dept_members(self):
        from app.modules.admin.services.task_dashboard_service import TaskDashboardService

        self.connection.execute(self.tables['departments'].insert(), [
            {'id': 'D2', 'name': '智能规划研究院', 'company_id': 'C1'},
        ])
        self.connection.execute(self.tables['users'].insert(), [
            {'id': 'u5', 'username': 'erin', 'password_hash': 'x', 'status': 'active',
             'company_id': 'C1', 'department_id': 'D2'},
        ])
        self.add_task(date(2026, 12, 1))
        self.add_task(date(2026, 12, 2), created_by='u5')
        data = await TaskDashboardService.get_creator_org_analysis(
            self.db, exclude_dept_name='智能规划研究院',
        )
        self.assertEqual(data['dimension'], 'company')
        self.assertEqual(data['by_org'], [{'label': '甲公司', 'count': 1}])

    async def test_creator_org_api_forwards_exclude_dept(self):
        from app.modules.admin.api.dashboard import get_ticket_creator_org_analysis

        with patch(
            'app.modules.admin.api.dashboard.task_dashboard_service.get_creator_org_analysis',
            new_callable=AsyncMock,
            return_value={'dimension': 'company', 'companies': [], 'by_org': []},
        ) as fetch:
            result = await get_ticket_creator_org_analysis(
                project_ids='P1,P2', company_id=None, exclude_dept='智能规划研究院', db=self.db,
            )
            fetch.assert_awaited_once_with(self.db, ['P1', 'P2'], None, '智能规划研究院')
            self.assertEqual(result, {'code': 0, 'data': {'dimension': 'company', 'companies': [], 'by_org': []}})

    async def test_default_anchor_is_business_today(self):
        # now=2026-12-08 08:00 UTC = 东八区 16:00 → 今天 12-08（断言用被 mock 的 svc.datetime，不依赖真实日期）
        data = await TicketPeriodStatsService.get_period_stats(self.db, 'day')
        self.assertEqual(data['window']['key'], svc.datetime.now(BUSINESS_TZ).date().isoformat())
        self.assertEqual(data['window']['key'], '2026-12-08')

    async def test_api_validates_granularity_and_forwards_params(self):
        with self.assertRaises(HTTPException) as ctx:
            await get_ticket_period_stats(granularity='hour', anchor=None, project_ids=None, company_id=None, db=self.db)
        self.assertEqual(ctx.exception.status_code, 400)
        with patch(
            'app.modules.admin.api.dashboard.ticket_period_stats_service.get_period_stats',
            new_callable=AsyncMock, return_value={'granularity': 'week'},
        ) as fetch:
            result = await get_ticket_period_stats(
                granularity='week', anchor=date(2026, 12, 8), project_ids='P1,P2', company_id='C1', db=self.db,
            )
            fetch.assert_awaited_once_with(
                self.db, 'week', anchor=date(2026, 12, 8), window_size=1, project_ids=['P1', 'P2'], company_id='C1',
                exclude_dept_name=None,
            )
            self.assertEqual(result, {'code': 0, 'data': {'granularity': 'week'}})
        with patch(
            'app.modules.admin.api.dashboard.ticket_period_stats_service.get_period_stats',
            new_callable=AsyncMock, return_value={'granularity': 'week'},
        ) as fetch:
            await get_ticket_period_stats(
                granularity='week', anchor=date(2026, 12, 8), project_ids='P1,P2', company_id='C1',
                exclude_dept='智能规划研究院', db=self.db,
            )
            fetch.assert_awaited_once_with(
                self.db, 'week', anchor=date(2026, 12, 8), window_size=1, project_ids=['P1', 'P2'], company_id='C1',
                exclude_dept_name='智能规划研究院',
            )
            # 传窗口大小时透传给 service（未传 exclude_dept → None）
            await get_ticket_period_stats(
                granularity='week', anchor=date(2026, 12, 8), window_size=2,
                project_ids='P1', company_id='C1', db=self.db,
            )
            fetch.assert_awaited_with(
                self.db, 'week', anchor=date(2026, 12, 8), window_size=2, project_ids=['P1'], company_id='C1',
                exclude_dept_name=None,
            )
