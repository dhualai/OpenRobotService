"""诊断 Worker 的 NEW 候选判定：已派单、过等待期、标题+描述不太短。

不连库、不调 LLM。候选查询使用模拟的数据库会话。
"""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from ai.agents.AiTaskPlatform.services import diagnosis_worker as w

NOW = datetime(2026, 12, 6, 12, 0, 0)
GRACE = 5
MIN_CHARS = 20


class _Task:
    def __init__(self, tid, *, assigned_to="u1", minutes_old=10,
                 title="测试工单标题", description="这是一段足够长的描述内容用于测试"):
        self.id = tid
        self.assigned_to = assigned_to
        self.created_at = NOW - timedelta(minutes=minutes_old)
        self.title = title
        self.description = description


def test_new_task_ready_accepts_assigned_old_enough_with_text():
    assert w._new_task_ready(_Task(1), NOW, GRACE, MIN_CHARS) is True


def test_new_task_ready_rejects_unassigned():
    assert w._new_task_ready(_Task(2, assigned_to=""), NOW, GRACE, MIN_CHARS) is False
    assert w._new_task_ready(_Task(2, assigned_to=None), NOW, GRACE, MIN_CHARS) is False


def test_new_task_ready_rejects_within_grace_period():
    assert w._new_task_ready(_Task(3, minutes_old=4), NOW, GRACE, MIN_CHARS) is False
    assert w._new_task_ready(_Task(3, minutes_old=5), NOW, GRACE, MIN_CHARS) is True


def test_new_task_ready_rejects_short_text():
    assert w._new_task_ready(_Task(4, title="短", description=""), NOW, GRACE, MIN_CHARS) is False


def test_new_task_ready_rejects_too_old():
    # 默认最大补诊断年龄 24 小时：太老的 NEW 单不唤醒
    assert w._new_task_ready(_Task(6, minutes_old=25 * 60), NOW, GRACE, MIN_CHARS, 24) is False
    assert w._new_task_ready(_Task(6, minutes_old=23 * 60), NOW, GRACE, MIN_CHARS, 24) is True


def test_new_task_ready_counts_title_plus_description():
    # 标题 10 字 + 描述 10 字 = 20，刚好达到门槛
    task = _Task(5, title="一二三四五六七八九十", description="一二三四五六七八九十")
    assert w._new_task_ready(task, NOW, GRACE, MIN_CHARS) is True


def test_collect_ready_keeps_active_and_filters_new():
    active = [_Task(10)]
    fresh = [
        _Task(11),
        _Task(12, assigned_to=""),
        _Task(13, minutes_old=1),
        _Task(14, title="短", description=""),
        _Task(15, minutes_old=25 * 60),
    ]
    got = w._collect_ready(active, fresh, NOW, GRACE, MIN_CHARS)
    assert [t.id for t in got] == [10, 11]


def test_scan_compares_database_timestamps_to_naive_utc(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.replace(tzinfo=timezone.utc).astimezone(tz) if tz else NOW + timedelta(hours=8)

    session = Mock()
    query = session.query.return_value
    query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
    monkeypatch.setattr(w, "_session", lambda: session)
    monkeypatch.setattr(w, "datetime", FrozenDatetime)
    monkeypatch.setattr(w, "get_ai_config", lambda: SimpleNamespace(
        diagnosis_new_grace_minutes=GRACE, diagnosis_min_chars=MIN_CHARS, diagnosis_new_max_age_hours=24,
    ))

    assert w._scan_undiagnosed_tasks() == []
    filters = query.filter.call_args.args
    assert filters[-2].right.value == NOW - timedelta(minutes=GRACE)
    assert filters[-1].right.value == NOW - timedelta(hours=24)
