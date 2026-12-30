"""dispatch_hint（提单信息充分性信号）链路测试

覆盖：
  1. dispatch_hint_text 枚举话术映射（合法值/垃圾值/空）
  2. 当前派单 prompt 注入（Step0 工单段 / 双树领域判定 / 多人裁决）：
     有值注入一行、无值或垃圾值不出现「提单提示」
  3. _build_ticket 生成端：LLM 输出合法枚举 → result 写入；
     垃圾值/缺字段 → result 不写键（白名单防幻觉）
"""

import asyncio
from unittest.mock import AsyncMock

import pytest

from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    EngineerProfile,
    TicketContext,
    dispatch_hint_text,
)
from ai.tests.fakes import ticket_json

# ================================================================
# 1. 话术映射
# ================================================================


class TestDispatchHintText:
    @pytest.mark.parametrize(
        "hint,needle",
        [
            ("lacking", "信息不足"),
            ("severe", "严重不足"),
            (" lacking ", "信息不足"),  # 容忍首尾空白
        ],
    )
    def test_known_levels_map_to_text(self, hint, needle):
        text = dispatch_hint_text(hint)
        assert text.startswith("提单提示：")
        assert needle in text

    @pytest.mark.parametrize("hint", [None, "", "whatever", "不足", "SEVERE"])
    def test_unknown_or_empty_returns_blank(self, hint):
        assert dispatch_hint_text(hint) == ""


def _ticket(**kw) -> TicketContext:
    base = dict(id="T1", title="测试工单", problem_description="机器人不动了", status="new")
    base.update(kw)
    return TicketContext(**base)


# ================================================================
# 2. 派单侧当前 prompt 注入
# ================================================================


class _CaptureLlm:
    def __init__(self, reply: str = "{}"):
        self.reply = reply
        self.prompts: list[str] = []

    async def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return self.reply


def _step0_prompt(ticket: TicketContext) -> str:
    from ai.agents.AiDiagnosisPlatform.assigner.prompts.shared import ticket_fields_block

    return ticket_fields_block(ticket)


def _domain_prompt(ticket: TicketContext) -> str:
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import DualTreeExperiment
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import Catalog

    llm = _CaptureLlm('{"domains":[]}')
    asyncio.run(
        DualTreeExperiment(Catalog()).run(
            {
                "title": ticket.title,
                "problem_description": ticket.problem_description,
                "dispatch_hint": ticket.dispatch_hint or "",
            },
            llm,
        )
    )
    return llm.prompts[0]


def _decision_prompt(ticket: TicketContext) -> str:
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import _arbitrate_candidates
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import (
        ExperimentResult,
        PersonHit,
    )
    from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import Catalog

    pool = [
        PersonHit(user_id="u1", name="张三", sides=["技能"], nodes=["路径规划"]),
        PersonHit(user_id="u2", name="李四", sides=["组织"], nodes=["智能规划研究院"]),
    ]
    eng_map = {
        "u1": EngineerProfile(id="u1", name="张三"),
        "u2": EngineerProfile(id="u2", name="李四"),
    }
    llm = _CaptureLlm()
    asyncio.run(
        _arbitrate_candidates(
            llm,
            ticket,
            pool,
            eng_map,
            ExperimentResult([], [], [], []),
            preferred_assignee_id=None,
            prev_assignee_id=None,
            contact_assignee_id=None,
            creator_id=None,
            catalog=Catalog(names={uid: eng.name for uid, eng in eng_map.items()}),
        )
    )
    return llm.prompts[0]


_ALL_PROMPTS = [_step0_prompt, _domain_prompt, _decision_prompt]


class TestPromptInjection:
    @pytest.mark.parametrize("build", _ALL_PROMPTS)
    @pytest.mark.parametrize(
        "hint,needle",
        [
            ("lacking", "信息不足"),
            ("severe", "严重不足"),
        ],
    )
    def test_hint_injected_when_present(self, build, hint, needle):
        prompt = build(_ticket(dispatch_hint=hint))
        assert "提单提示" in prompt
        assert needle in prompt

    @pytest.mark.parametrize("build", _ALL_PROMPTS)
    def test_no_hint_line_when_absent_or_garbage(self, build):
        for ticket in (_ticket(), _ticket(dispatch_hint=None), _ticket(dispatch_hint="信息不太够")):
            assert "提单提示" not in build(ticket)


# ================================================================
# 3. 提单端生成（_build_ticket 白名单写入）
# ================================================================


class TestBuildTicketHint:
    @pytest.mark.asyncio
    async def test_valid_hint_written_to_result(self, platform, mock_llm, make_state):
        mock_llm.complete = AsyncMock(return_value=ticket_json(dispatch_hint="severe"))
        memory = await platform._memory_manager.get_memory("dh-1")
        result = await platform._build_ticket("dh-1", make_state(), memory)
        assert result.get("dispatch_hint") == "severe"

    @pytest.mark.asyncio
    async def test_lacking_level_written(self, platform, mock_llm, make_state):
        mock_llm.complete = AsyncMock(return_value=ticket_json(dispatch_hint="lacking"))
        memory = await platform._memory_manager.get_memory("dh-2")
        result = await platform._build_ticket("dh-2", make_state(), memory)
        assert result.get("dispatch_hint") == "lacking"

    @pytest.mark.asyncio
    async def test_garbage_hint_dropped(self, platform, mock_llm, make_state):
        mock_llm.complete = AsyncMock(return_value=ticket_json(dispatch_hint="用户没说清楚"))
        memory = await platform._memory_manager.get_memory("dh-3")
        result = await platform._build_ticket("dh-3", make_state(), memory)
        assert "dispatch_hint" not in result

    @pytest.mark.asyncio
    async def test_absent_hint_no_key(self, platform, mock_llm, make_state):
        mock_llm.complete = AsyncMock(return_value=ticket_json())
        memory = await platform._memory_manager.get_memory("dh-4")
        result = await platform._build_ticket("dh-4", make_state(), memory)
        assert "dispatch_hint" not in result
