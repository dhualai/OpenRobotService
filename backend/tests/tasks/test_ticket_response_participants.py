"""详情响应必须保留 participants（ORS-1332 需求单「相关参与人」显示为「—」的回归）。

根因：GET /api/tasks/{id} 已把 participants 挂到 ORM 对象，但 TicketResponse
没声明该字段，Pydantic 序列化时丢弃；列表响应声明了，所以只有详情页坏。
"""
from app.modules.tasks.schemas.ticket import TicketResponse


def test_ticket_response_declares_participants():
    assert "participants" in TicketResponse.model_fields


def test_ticket_response_participants_defaults_to_empty_list():
    field = TicketResponse.model_fields["participants"]
    assert field.default_factory is list
