"""「与我相关」隐藏已收藏：followedBy 过滤支持 ne（排除当前用户关注）。"""
import pytest
from sqlalchemy.dialects import mysql

from app.modules.tasks.schemas.ticket import TicketFilter, TicketFilterRequest
from app.modules.tasks.services.ticket_service import TicketService


async def _compile(req: TicketFilterRequest) -> str:
    query = await TicketService._build_filter_query(req, current_username='u1')
    return str(query.compile(dialect=mysql.dialect(), compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_followed_by_ne_excludes_followed_tickets():
    req = TicketFilterRequest(filters=[TicketFilter(field='followedBy', op='ne', value=True)])
    sql = await _compile(req)
    assert 'task_followers' in sql
    assert 'not in' in sql.lower()


@pytest.mark.asyncio
async def test_followed_by_eq_still_selects_followed_tickets():
    req = TicketFilterRequest(filters=[TicketFilter(field='followedBy', op='eq', value=True)])
    sql = await _compile(req)
    assert 'task_followers' in sql
    assert 'not in' not in sql.lower()
