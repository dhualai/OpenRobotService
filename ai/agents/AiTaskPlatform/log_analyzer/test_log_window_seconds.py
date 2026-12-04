"""共享时间解析保留秒（原先 HH:MM:SS 被截成分钟，窗口边界最多偏 59 秒）。"""
from __future__ import annotations

from datetime import datetime

from ai.agents.AiTaskPlatform.log_analyzer import log_window as W


def test_full_timestamp_keeps_seconds():
    assert W.parse_occurred_at("2026-12-04 09:17:48") == datetime(2026, 12, 4, 9, 17, 48)
    assert W._parse_ts("2026-12-04 09:17:48,123") == datetime(2026, 12, 4, 9, 17, 48)


def test_minute_precision_still_parses():
    assert W.parse_occurred_at("2026-12-04 09:17") == datetime(2026, 12, 4, 9, 17, 0)
    assert W._parse_ts("2026-12-04 09:17") == datetime(2026, 12, 4, 9, 17, 0)


def test_time_only_keeps_seconds_and_uses_today():
    dt = W.parse_occurred_at("09:17:48")
    assert (dt.hour, dt.minute, dt.second) == (9, 17, 48)
    assert dt.date() == datetime.now().date()
    dt2 = W.parse_occurred_at("9:05")
    assert (dt2.hour, dt2.minute, dt2.second) == (9, 5, 0)


def test_garbage_is_none():
    assert W.parse_occurred_at("not a time") is None
    assert W.parse_occurred_at(None) is None
