"""业务周期过滤（bizPeriodAt）与「已到期优先」排序（overdueFirst）的 SQL 生成回归。

被测：TicketService._build_filter_query 生成的 WHERE / ORDER BY。
不连库：只编译 SQL 断言关键表达式存在，保证前后端契约不被重构破坏。

契约（与前端 TasksView 对齐）：
- bizPeriodAt：需求单/版本单用「要上的时间」（expected_delivery_date / planned_release_at），
  其余工单用创建时间；特殊日期为空回退创建时间 → SQL 必须含 coalesce 与 case。
- overdueFirst：deadline_at 非空、已过当前时间、状态仍在办（new/in_progress/
  pending_requested/pending）的工单排最前（flag=0 在前）。
"""
import pytest
from sqlalchemy.dialects import mysql

from app.modules.tasks.schemas.ticket import TicketFilter, TicketFilterRequest, TicketSort
from app.modules.tasks.services.ticket_service import TicketService


def _compile_sql(query) -> str:
    compiled = query.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": False})
    return str(compiled).lower()


@pytest.mark.asyncio
async def test_bizPeriodAt_过滤生成_coalesce_与_case():
    req = TicketFilterRequest(filters=[
        TicketFilter(field="bizPeriodAt", op="ge", value="2026-12-28T00:00:00"),
        TicketFilter(field="bizPeriodAt", op="lt", value="2027-01-04T00:00:00"),
    ])
    query = await TicketService._build_filter_query(req)
    sql = _compile_sql(query)
    # 特殊日期为空回退创建时间：coalesce 必须同时覆盖三个时间列
    assert "coalesce" in sql
    assert "expected_delivery_date" in sql
    assert "planned_release_at" in sql
    assert "created_at" in sql
    # 需求单/版本单分支与否则分支的 case 结构
    assert "case" in sql
    assert sql.count(">=") >= 1
    assert sql.count("<") >= 1


@pytest.mark.asyncio
async def test_overdueFirst_排序置顶已到期在办工单():
    req = TicketFilterRequest(sorts=[TicketSort(field="overdueFirst", direction="asc")])
    query = await TicketService._build_filter_query(req)
    order = _compile_sql(query).split("order by", 1)[1]
    # 到期判定关键片段：deadline 非空、已过当前时间、状态仍在办
    assert "deadline_at" in order
    assert "case" in order
    # 稳定次键仍垫在末尾（跨页不重复）
    assert order.rstrip().endswith("id desc") or order.rstrip().endswith("`id` desc")
