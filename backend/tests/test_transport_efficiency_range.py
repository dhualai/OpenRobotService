"""搬运效率时间段聚合：纯聚合函数 + API 时间段参数校验。

聚合函数为纯函数（不连库），直接断言多日数据合并结果；
API 用例直接调用端点函数（与既有后端测试口径一致），mock service 方法验证参数流转。
"""
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.modules.admin.services.transport_efficiency_aggregate import (
    aggregate_robots,
    aggregate_summaries,
)


def _summary(**overrides):
    base = {
        "total_tasks": None,
        "carry_task_count": None,
        "effective_work_hours": None,
        "fault_hours": None,
        "idle_hours": None,
        "avg_error_count": None,
        "avg_fault_duration_minutes": None,
        "avg_carry_duration_minutes": None,
        "avg_manual_switch_count": None,
        "manual_intervention_rate": None,
    }
    base.update(overrides)
    return base


def _robot(model, **overrides):
    base = {
        "robot_model": model,
        "carry_task_total": None,
        "effective_work_hours": None,
        "effective_efficiency": None,
        "fault_hours": None,
        "idle_hours": None,
        "avg_fault_duration_minutes": None,
        "avg_carry_duration_minutes": None,
    }
    base.update(overrides)
    return base


class TestAggregateSummaries:
    def test_空列表返回_none(self):
        assert aggregate_summaries([]) is None

    def test_数量时长类跨天求和(self):
        result = aggregate_summaries([
            _summary(total_tasks=10, carry_task_count=8, effective_work_hours=5.5, fault_hours=0.3, idle_hours=1.1),
            _summary(total_tasks=12, carry_task_count=9, effective_work_hours=6.25, fault_hours=0.2, idle_hours=0.9),
        ])
        assert result["total_tasks"] == 22
        assert result["carry_task_count"] == 17
        assert result["effective_work_hours"] == 11.75
        assert result["fault_hours"] == 0.5
        assert result["idle_hours"] == 2.0

    def test_均值类跨天取平均(self):
        result = aggregate_summaries([
            _summary(avg_error_count=2, avg_fault_duration_minutes=10, avg_carry_duration_minutes=6,
                     avg_manual_switch_count=1, manual_intervention_rate=0.1),
            _summary(avg_error_count=4, avg_fault_duration_minutes=20, avg_carry_duration_minutes=8,
                     avg_manual_switch_count=3, manual_intervention_rate=0.3),
        ])
        assert result["avg_error_count"] == 3
        assert result["avg_fault_duration_minutes"] == 15
        assert result["avg_carry_duration_minutes"] == 7
        assert result["avg_manual_switch_count"] == 2
        assert result["manual_intervention_rate"] == 0.2

    def test_字段全为none时保持none(self):
        result = aggregate_summaries([
            _summary(total_tasks=10),
            _summary(carry_task_count=5),
        ])
        assert result["total_tasks"] == 10
        assert result["carry_task_count"] == 5
        assert result["fault_hours"] is None
        assert result["avg_error_count"] is None

    def test_均值仅统计有值的天(self):
        result = aggregate_summaries([
            _summary(avg_error_count=2),
            _summary(),  # 无数据的天不参与平均
            _summary(avg_error_count=4),
        ])
        assert result["avg_error_count"] == 3


class TestAggregateRobots:
    def test_按型号分组跨天求和并重算效率(self):
        result = aggregate_robots([
            [_robot("A", carry_task_total=10, effective_work_hours=5, fault_hours=0.5, idle_hours=1,
                    avg_fault_duration_minutes=10, avg_carry_duration_minutes=6)],
            [_robot("A", carry_task_total=6, effective_work_hours=4, fault_hours=0.5, idle_hours=1,
                    avg_fault_duration_minutes=20, avg_carry_duration_minutes=8)],
        ])
        assert len(result) == 1
        row = result[0]
        assert row["robot_model"] == "A"
        assert row["carry_task_total"] == 16
        assert row["effective_work_hours"] == 9
        # effective_efficiency = 总有效时长 / 总搬运任务数
        assert row["effective_efficiency"] == round(9 / 16, 2)
        assert row["fault_hours"] == 1.0
        assert row["idle_hours"] == 2
        assert row["avg_fault_duration_minutes"] == 15
        assert row["avg_carry_duration_minutes"] == 7

    def test_多型号保序分组(self):
        result = aggregate_robots([
            [_robot("A", carry_task_total=1), _robot("B", carry_task_total=2)],
            [_robot("A", carry_task_total=3)],
        ])
        assert [r["robot_model"] for r in result] == ["A", "B"]
        assert result[0]["carry_task_total"] == 4
        assert result[1]["carry_task_total"] == 2

    def test_无任务数时效率为0(self):
        result = aggregate_robots([[_robot("A", effective_work_hours=3)]])
        assert result[0]["effective_efficiency"] == 0


class TestRangeApi:
    """API 时间段参数校验与聚合调用（直调端点函数，mock service）。"""

    @pytest.fixture()
    def api(self, monkeypatch):
        from app.modules.admin.api import transport_efficiency as te_api

        fake_service = MagicMock()
        fake_service.get_range_efficiency.return_value = (
            {"total_tasks": 22}, [], "2026-12-16 10:00:00",
        )
        fake_service.get_collection_summary_and_robots.return_value = (None, [], None)
        fake_service.get_daily_efficiency.return_value = {"total_tasks": 5}
        fake_service.get_robot_efficiency.return_value = []
        monkeypatch.setattr(te_api, "transport_efficiency_service", fake_service)
        return te_api

    async def test_时间段查询调用聚合并把采集时间写入_updated_at(self, api):
        result = await api.get_transport_efficiency(
            "P-0001", date=None, start_date="2026-12-10", end_date="2026-12-16", credentials=None
        )
        assert result == {"summary": {"total_tasks": 22, "updated_at": "2026-12-16 10:00:00"}, "robots": []}
        api.transport_efficiency_service.get_range_efficiency.assert_called_once_with(
            "P-0001", "2026-12-10", "2026-12-16"
        )

    async def test_缺少结束日期返回400(self, api):
        with pytest.raises(HTTPException) as exc:
            await api.get_transport_efficiency(
                "P-0001", date=None, start_date="2026-12-10", end_date=None, credentials=None
            )
        assert exc.value.status_code == 400
        assert "同时提供" in exc.value.detail

    async def test_开始晚于结束返回400(self, api):
        with pytest.raises(HTTPException) as exc:
            await api.get_transport_efficiency(
                "P-0001", date=None, start_date="2026-12-16", end_date="2026-12-10", credentials=None
            )
        assert exc.value.status_code == 400
        assert "不能晚于" in exc.value.detail

    async def test_日期格式非法返回400(self, api):
        with pytest.raises(HTTPException) as exc:
            await api.get_transport_efficiency(
                "P-0001", date=None, start_date="2026/12/10", end_date="2026-12-16", credentials=None
            )
        assert exc.value.status_code == 400
        assert "YYYY-MM-DD" in exc.value.detail

    async def test_无日期无时间段返回400(self, api):
        with pytest.raises(HTTPException) as exc:
            await api.get_transport_efficiency("P-0001", date=None, credentials=None)
        assert exc.value.status_code == 400

    async def test_单日查询保持原有回退链路(self, api):
        result = await api.get_transport_efficiency("P-0001", date="2026-12-16", credentials=None)
        api.transport_efficiency_service.get_collection_summary_and_robots.assert_called_once_with(
            "P-0001", "2026-12-16"
        )
        api.transport_efficiency_service.get_daily_efficiency.assert_called_once_with("P-0001", "2026-12-16")
        assert result["summary"]["total_tasks"] == 5
