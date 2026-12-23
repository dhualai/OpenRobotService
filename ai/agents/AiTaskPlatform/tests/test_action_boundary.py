"""U老师能力边界：不得声称已执行转派/启动/关闭等工单操作。"""
from ai.agents.AiTaskPlatform.handlers.discuss_flow import (
    _ACTION_BOUNDARY_REPLY,
    _guard_fake_ticket_action_claim,
)
from ai.agents.AiTaskPlatform.prompts.prompts import (
    DIAGNOSE_SYSTEM_PROMPT,
    DISCUSS_LIGHT_SYSTEM_PROMPT,
    DISCUSS_SYSTEM_PROMPT,
    U_TEACHER_DISCUSS_SYSTEM_PROMPT,
    U_TEACHER_SYSTEM_PROMPT,
)


def test_prompts_declare_no_ticket_operation_permission():
    for prompt in (
        DISCUSS_SYSTEM_PROMPT,
        DISCUSS_LIGHT_SYSTEM_PROMPT,
        U_TEACHER_DISCUSS_SYSTEM_PROMPT,
        U_TEACHER_SYSTEM_PROMPT,
        DIAGNOSE_SYSTEM_PROMPT,
    ):
        assert "权限" in prompt
        assert "转派" in prompt
        assert "已帮你" in prompt or "不得声称" in prompt


def test_guard_replaces_fake_reassign_success():
    out = _guard_fake_ticket_action_claim(
        "已帮你转派给张三了，请留意。", "帮我转派给张三"
    )
    assert out == _ACTION_BOUNDARY_REPLY
    assert "已帮你转派" not in out


def test_guard_replaces_fake_start_and_close_success():
    for query, reply in [
        ("帮忙启动工单", "好的，工单已启动，进入处理中。"),
        ("帮我把工单关闭一下", "已为你关闭工单。"),
        ("麻烦你重新派单给李四", "重新派单成功，已指派给李四。"),
        ("@U老师 帮我处理完成", "已帮你处理完成，工单状态已更新为已解决。"),
    ]:
        out = _guard_fake_ticket_action_claim(reply, query)
        assert out == _ACTION_BOUNDARY_REPLY, (query, reply, out)


def test_guard_keeps_honest_refusal():
    reply = "我没有执行转派工单的权限，无法代为处理，请你在工单详情页操作。"
    assert _guard_fake_ticket_action_claim(reply, "帮我转派给张三") == reply


def test_guard_does_not_touch_information_query():
    query = "帮我查一下这个工单转派给谁了"
    reply = "该工单已转派给张三。"
    assert _guard_fake_ticket_action_claim(reply, query) == reply


def test_guard_does_not_touch_unrelated_reply():
    reply = "根因是路径规划无解，建议先检查地图点位。"
    assert _guard_fake_ticket_action_claim(reply, "帮我转派给张三") == reply
