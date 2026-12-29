"""U老师回答不得重复工单里已排查/已排除的方向与操作。"""

from ai.agents.AiTaskPlatform.prompts.prompts import (
    DIAGNOSE_SYSTEM_PROMPT,
    DISCUSS_SYSTEM_PROMPT,
    DISCUSS_USER_TEMPLATE,
    U_TEACHER_DISCUSS_SYSTEM_PROMPT,
    U_TEACHER_SYSTEM_PROMPT,
)


def test_prompts_forbid_repeating_already_checked_items():
    for prompt in (
        DISCUSS_SYSTEM_PROMPT,
        U_TEACHER_DISCUSS_SYSTEM_PROMPT,
        U_TEACHER_SYSTEM_PROMPT,
        DIAGNOSE_SYSTEM_PROMPT,
    ):
        assert "已排查" in prompt
        assert any(k in prompt for k in ("重复建议", "同样视为已排除"))


def test_discuss_template_has_ruled_out_section():
    assert "{ruled_out}" in DISCUSS_USER_TEMPLATE
    rendered = DISCUSS_USER_TEMPLATE.format(
        title="2号车休息任务不结束",
        description="已排查车辆停位、任务完成信号同步及休息点绑定状态，均未恢复。",
        diagnosis_summary="推测: 无",
        ruled_out="- 已排查车辆停位\n- 已排查休息点绑定状态",
        discussion_history="（无）",
        quoted_comment="",
        query="怎么继续排查？",
        referenced_tickets="",
        facultative_analysis="",
    )
    assert "已排除 / 已排查项" in rendered
    assert "已排查休息点绑定状态" in rendered
