"""工单账龄积压分析（task_dashboard_service.get_ticket_aging_analysis）单测。

SQLite 内存库验证：
- 分桶口径：只统计流转中状态（new / in_progress / pending_requested / pending /
  unsolvable_requested / unsolvable），终态（resolved/closed/cancelled/archived/draft）不计入；
- 五档分桶边界与 total_open / max_age_days / top_stale（最老在前、限 5 条）；
- 账龄 scope 下钻（get_tickets_by_status）与分桶计数一一对应。

SQLite 无 DATEDIFF 函数（MySQL 方言），测试在连接上注册同名自定义函数，
语义对齐 MySQL：DATEDIFF(a, b) = a - b 的整天数差（忽略时间部分）。
测试数据 created_at 用真实当前时间偏移（1/5/10/20/45 天），取各桶中段避免
截断/时区 ±1 天跨桶；不用被 mock 的时钟，保证 SQL 的 CURRENT_TIMESTAMP 与
Python 侧 datetime.now() 同源。
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from sqlalchemy import MetaData, event
from sqlalchemy.engine.create import create_engine

from app.models.task import Task, TaskStatus
from app.modules.admin.api.dashboard import get_ticket_aging
from app.modules.admin.services.task_dashboard_service import TaskDashboardService


def _sqlite_datediff(expr1, expr2):
    """SQLite 自定义 DATEDIFF：解析 ISO 字符串，返回 expr1 - expr2 整天差。"""

    def _parse(value):
        if isinstance(value, datetime):
            return value
        if isinstance(value, str):
            text_value = value.strip()
            for fmt in ('%Y-%m-%d %H:%M:%S.%f', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
                try:
                    return datetime.strptime(text_value, fmt)
                except ValueError:
                    continue
        return None

    a, b = _parse(expr1), _parse(expr2)
    if a is None or b is None:
        return 0
    return (a - b).days


class _SqliteDb:
    def __init__(self, connection):
        self.connection = connection

    async def execute(self, query):
        result = self.connection.execute(query)
        if len(query.column_descriptions) == 1 and query.column_descriptions[0]['expr'] is Task:
            items = [SimpleNamespace(**row) for row in result.mappings().all()]
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: items))
        return result


class TestTaskDashboardAging(IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        # SQLite 连接注册 MySQL 方言函数 DATEDIFF（每新连接生效一次）
        event.listen(
            self.engine, 'connect',
            lambda dbapi_conn, _record: dbapi_conn.create_function('datediff', 2, _sqlite_datediff),
        )
        metadata = MetaData()
        self.table = Task.__table__.to_metadata(metadata)
        metadata.create_all(self.engine)
        self.connection = self.engine.connect()
        self.db = _SqliteDb(self.connection)
        self.user_patch = patch(
            'app.modules.admin.services.task_dashboard_service.user_service.get_user_map',
            return_value={'eng1': '王工'},
        )
        self.user_patch.start()

    def tearDown(self):
        self.user_patch.stop()
        self.connection.close()
        self.engine.dispose()

    def make_task(self, task_id, project_id, status, age_days, assigned_to=None):
        """created_at = 当前 UTC（截断到秒）- age_days 天，取桶中段，不依赖被 mock 时钟。

        截断到秒：SQLite CURRENT_TIMESTAMP 精确到秒且执行必晚于构造时刻，
        DATEDIFF(NOW(), created_at) 恒 >= age_days 整天，断言不会被亚秒差拖成 age_days-1。
        """
        base = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
        return {
            'id': task_id,
            'title': f'Task {task_id}',
            'description': '',
            'created_by': 'user1',
            'status': status,
            'project_id': project_id,
            'created_at': base - timedelta(days=age_days),
            'updated_at': base,
            'assigned_to': assigned_to,
        }

    async def test_aging_buckets_count_only_open_statuses(self):
        rows = [
            # 流转中：五档各一单（1/5/10/20/45 天，取桶中段）
            self.make_task(1, 'P1', TaskStatus.NEW, 1),
            self.make_task(2, 'P1', TaskStatus.IN_PROGRESS, 5),
            self.make_task(3, 'P1', TaskStatus.PENDING_REQUESTED, 10),
            self.make_task(4, 'P1', TaskStatus.PENDING, 20),
            self.make_task(5, 'P1', TaskStatus.UNSOLVABLE, 45),
            # 终态不计入账龄
            self.make_task(6, 'P1', TaskStatus.RESOLVED, 60),
            self.make_task(7, 'P1', TaskStatus.CLOSED, 100),
            self.make_task(8, 'P1', TaskStatus.CANCELED, 90),
            self.make_task(9, 'P1', TaskStatus.ARCHIVED, 80),
            self.make_task(10, 'P1', TaskStatus.DRAFT, 70),
        ]
        self.connection.execute(self.table.insert(), rows)
        result = await TaskDashboardService.get_ticket_aging_analysis(self.db, ['P1'])
        self.assertEqual(result['total_open'], 5)
        by_key = {b['key']: b['count'] for b in result['by_bucket']}
        self.assertEqual(
            by_key,
            {'within_3d': 1, 'within_7d': 1, 'within_14d': 1, 'within_30d': 1, 'over_30d': 1},
        )
        self.assertGreaterEqual(result['max_age_days'], 45)
        self.assertLess(result['max_age_days'], 50)

    async def test_aging_project_scope_and_empty(self):
        rows = [
            self.make_task(1, 'P1', TaskStatus.NEW, 2),
            self.make_task(2, 'P2', TaskStatus.NEW, 40),
        ]
        self.connection.execute(self.table.insert(), rows)
        for project_ids, expected in [(None, 2), (['P1'], 1), (['P2'], 1), (['missing'], 0)]:
            with self.subTest(project_ids=project_ids):
                result = await TaskDashboardService.get_ticket_aging_analysis(self.db, project_ids)
                self.assertEqual(result['total_open'], expected)
        # 空列表 = 无关联项目，全零结构
        empty = await TaskDashboardService.get_ticket_aging_analysis(self.db, [])
        self.assertEqual(empty['total_open'], 0)
        self.assertEqual(len(empty['by_bucket']), 5)
        self.assertEqual(empty['top_stale'], [])

    async def test_top_stale_orders_oldest_first_and_caps_at_five(self):
        rows = [
            self.make_task(idx + 1, 'P1', TaskStatus.IN_PROGRESS, 40 + idx * 5, assigned_to='eng1')
            for idx in range(6)
        ]
        self.connection.execute(self.table.insert(), rows)
        result = await TaskDashboardService.get_ticket_aging_analysis(self.db, ['P1'])
        self.assertEqual(result['by_bucket'][-1]['count'], 6)
        top = result['top_stale']
        self.assertEqual(len(top), 5)
        # 最老在前：age_days 降序
        self.assertEqual([t['age_days'] for t in top], sorted([t['age_days'] for t in top], reverse=True))
        # 6 单中 age 最大的是 Task 6（65 天），最小的 Task 1（40 天）被 5 条上限截掉
        self.assertEqual(top[0]['title'], 'Task 6')
        self.assertEqual(top[0]['assignee_name'], '王工')
        self.assertNotIn(1, [t['id'] for t in top])

    async def test_aging_scope_drilldown_matches_bucket_counts(self):
        rows = [
            self.make_task(1, 'P1', TaskStatus.NEW, 1),
            self.make_task(2, 'P1', TaskStatus.IN_PROGRESS, 5),
            self.make_task(3, 'P1', TaskStatus.PENDING, 10),
            self.make_task(4, 'P1', TaskStatus.UNSOLVABLE_REQUESTED, 20),
            self.make_task(5, 'P1', TaskStatus.IN_PROGRESS, 45),
            self.make_task(6, 'P1', TaskStatus.IN_PROGRESS, 50),
            self.make_task(7, 'P1', TaskStatus.RESOLVED, 60),
        ]
        self.connection.execute(self.table.insert(), rows)
        analysis = await TaskDashboardService.get_ticket_aging_analysis(self.db, ['P1'])
        expected = {b['key']: b['count'] for b in analysis['by_bucket']}
        for scope in ['within_3d', 'within_7d', 'within_14d', 'within_30d', 'over_30d']:
            with self.subTest(scope=scope):
                result = await TaskDashboardService.get_tickets_by_status(self.db, scope, limit=100)
                self.assertEqual(result['total'], expected[scope])
                self.assertEqual(len(result['items']), expected[scope])
                # 账龄 scope 的 item 带 age_days，且状态均在流转中集合
                for item in result['items']:
                    self.assertIsNotNone(item['age_days'])
                    self.assertIn(
                        item['status'],
                        {'new', 'in_progress', 'pending_requested', 'pending', 'unsolvable_requested', 'unsolvable'},
                    )

    async def test_aging_scope_over_30d_orders_oldest_first(self):
        rows = [
            self.make_task(idx + 1, 'P1', TaskStatus.IN_PROGRESS, 45 + idx * 10)
            for idx in range(3)
        ]
        self.connection.execute(self.table.insert(), rows)
        result = await TaskDashboardService.get_tickets_by_status(self.db, 'over_30d', limit=100)
        # created_at 最早（age 最大）在前
        self.assertEqual([item['age_days'] for item in result['items']], [65, 55, 45])

    async def test_api_forwards_project_scope(self):
        with patch(
            'app.modules.admin.api.dashboard.task_dashboard_service.get_ticket_aging_analysis',
            new_callable=AsyncMock,
            return_value={'total_open': 0, 'max_age_days': 0, 'by_bucket': [], 'top_stale': []},
        ) as fetch:
            result = await get_ticket_aging(project_ids='P1,P2', db=self.db)
            fetch.assert_awaited_once_with(self.db, ['P1', 'P2'])
            self.assertEqual(result['data']['total_open'], 0)
