"""task_steps 阶段模板同名去重（工单 #1627）。"""
from types import SimpleNamespace

from app.modules.tasks.api.task import _dedupe_task_step_rows


def test_dedupe_task_step_rows_keeps_first_same_name():
    rows = [
        SimpleNamespace(id=29, step_name="等待外部条件", sequence=-2),
        SimpleNamespace(id=30, step_name="等待前置工单", sequence=-1),
        SimpleNamespace(id=39, step_name="等待外部条件", sequence=-2),
        SimpleNamespace(id=40, step_name="等待前置工单", sequence=-1),
        SimpleNamespace(id=16, step_name="初步响应", sequence=0),
    ]
    steps = _dedupe_task_step_rows(rows)
    assert [(s["id"], s["step_name"], s["sequence"]) for s in steps] == [
        (29, "等待外部条件", -2),
        (30, "等待前置工单", -1),
        (16, "初步响应", 0),
    ]
