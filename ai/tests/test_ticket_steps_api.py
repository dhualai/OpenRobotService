"""提单弹窗处理阶段接口：同名重复阶段去重（工单 #1627）。"""

from types import SimpleNamespace

import ai.api.router as router_mod


def test_ticket_step_items_dedupes_same_name_preserving_order():
    rows = [
        SimpleNamespace(id=25, step_name="等待外部条件", sequence=-2),
        SimpleNamespace(id=26, step_name="等待前置工单", sequence=-1),
        SimpleNamespace(id=35, step_name="等待外部条件", sequence=-2),
        SimpleNamespace(id=36, step_name="等待前置工单", sequence=-1),
        SimpleNamespace(id=4, step_name="问题确认", sequence=0),
    ]
    steps = router_mod._ticket_step_items(rows)
    assert [(s["id"], s["step_name"]) for s in steps] == [
        (25, "等待外部条件"),
        (26, "等待前置工单"),
        (4, "问题确认"),
    ]


def test_ticket_step_items_keeps_distinct_steps():
    rows = [
        SimpleNamespace(id=16, step_name="初步响应", sequence=0),
        SimpleNamespace(id=17, step_name="现场/远程支持", sequence=1),
        SimpleNamespace(id=18, step_name="问题解决", sequence=2),
    ]
    steps = router_mod._ticket_step_items(rows)
    assert [s["step_name"] for s in steps] == ["初步响应", "现场/远程支持", "问题解决"]
