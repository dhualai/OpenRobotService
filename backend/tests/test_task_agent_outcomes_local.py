from typing import get_args
from sqlalchemy import create_engine, select, literal, union_all
from app.modules.admin.api.task_agent_reviews import Outcome, _reply_groups, evaluation_drill


def test_exclusive_outcomes_and_funnel():
    kinds = (*get_args(Outcome), "unreviewed")
    rows = union_all(*(select(
        literal(None if k == "unreviewed" else k).label("outcome"),
        literal(0).label("has_mention"), literal(1).label("has_automatic")
    ) for k in kinds)).subquery()
    groups = _reply_groups(rows)
    assert set(kinds) <= set(get_args(evaluation_drill.__annotations__["kind"]))
    with create_engine("sqlite://").connect() as conn:
        result = conn.execute(select(*(groups[k].label(k) for k in
            (*kinds, "judged_tickets", "advanced_tickets", "resolved_tickets")))).mappings().all()
    for k, row in zip(kinds, result):
        assert [name for name in kinds if row[name]] == [k]
        assert bool(row["judged_tickets"]) == (k not in ("unreviewed", "undetermined", "out_of_scope"))
        assert bool(row["advanced_tickets"]) == (k in ("advanced", "root_cause", "resolved"))
        assert bool(row["resolved_tickets"]) == (k == "resolved")
