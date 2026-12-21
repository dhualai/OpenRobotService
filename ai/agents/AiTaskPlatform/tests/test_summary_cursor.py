from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from ai.agents.AiTaskPlatform.contexts.comments import comments_after_summary


def test_cursor_keeps_same_second_and_in_flight_comments():
    rows = [SimpleNamespace(id=i, created_at=datetime(2026, 12, 18, 7, 18, 35))
            for i in (10, 11, 12)]
    meta = {"ai_summary_last_comment_id": 10, "ai_summary_at": "2026-12-18 07:18:37"}
    assert comments_after_summary(rows, meta) == rows[1:]


def test_previous_local_timestamp_against_utc_comments():
    rows = [SimpleNamespace(id=i, created_at=datetime(2026, 12, 18, 7, 18, i))
            for i in (35, 40)]
    local = timezone(timedelta(hours=8))
    meta = {"ai_summary_at": "2026-12-18 15:18:37"}
    assert comments_after_summary(rows, meta, legacy_tz=local) == rows[1:]
    assert comments_after_summary(rows, {}, legacy_tz=local) == rows
    assert comments_after_summary(rows, {"ai_summary_at": "invalid"}) == rows
