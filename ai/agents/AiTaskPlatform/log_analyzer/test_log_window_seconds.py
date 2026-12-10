"""共享时间解析保留秒（原先 HH:MM:SS 被截成分钟，窗口边界最多偏 59 秒）。"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from ai.agents.AiTaskPlatform.capabilities.tools.usp_forensics import resolve_anchor
from ai.agents.AiTaskPlatform.log_analyzer import log_window as W
from ai.agents.AiTaskPlatform.server_pull.occurrence_resolve import from_text_regex


def test_full_timestamp_keeps_seconds():
    assert W.parse_occurred_at("2026-12-04 09:17:48") == datetime(2026, 12, 4, 9, 17, 48)
    assert W._parse_ts("2026-12-04 09:17:48,123") == datetime(2026, 12, 4, 9, 17, 48)


def test_minute_precision_still_parses():
    assert W.parse_occurred_at("2026-12-04 09:17") == datetime(2026, 12, 4, 9, 17, 0)
    assert W._parse_ts("2026-12-04 09:17") == datetime(2026, 12, 4, 9, 17, 0)


def test_time_only_keeps_seconds_and_uses_usp_date(monkeypatch):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime(2026, 12, 4, 23, 59, tzinfo=timezone.utc)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(W, "datetime", FrozenDatetime)
    dt = W.parse_occurred_at("09:17:48")
    assert dt == datetime(2026, 12, 5, 9, 17, 48)
    dt2 = W.parse_occurred_at("9:05")
    assert (dt2.hour, dt2.minute, dt2.second) == (9, 5, 0)


def test_garbage_is_none():
    assert W.parse_occurred_at("not a time") is None
    assert W.parse_occurred_at(None) is None


def test_explicit_utc_is_preserved_in_query_and_cuts_usp_window(tmp_path):
    query = "查一下 2026-12-09T13:51:18Z 那次规划失败"
    stamp, _ = from_text_regex(query)
    assert stamp == "2026-12-09T13:51:18Z"
    assert resolve_anchor({"query": query}) == datetime(2026, 12, 9, 21, 51, 18)
    source = tmp_path / "TMS.log"
    source.write_text(
        "2026-12-09 13:51:18,000 - INFO - earlier event\n"
        "2026-12-09 21:51:18,000 - INFO - requested event\n",
        encoding="utf-8",
    )
    sliced = Path(W.extract_time_window(str(source), occurred_at=stamp, window_minutes=1))
    try:
        text = sliced.read_text(encoding="utf-8")
        assert "requested event" in text
        assert "earlier event" not in text
    finally:
        if sliced != source:
            sliced.unlink()
