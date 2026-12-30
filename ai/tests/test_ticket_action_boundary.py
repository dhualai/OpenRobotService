"""U老师工单操作能力边界：只能查看/解释工单，不得谎称已撤回/已改派/已关闭等。

真实事故（2026-12-25）：用户引用历史工单 #1260 后问「帮我撤回」，模型回复
「好的，已收到撤回请求：工单 #1260 将由你（提单人）撤回，撤回后状态变为已取消」——
U老师没有任何操作工单的工具，这是虚假受理。覆盖：
  - 祈使请求识别（操作请求 vs 信息咨询）
  - 虚假受理/执行话术的机械兜底（流式缓冲替换 + 落盘前替换）
  - prompt 规则注入（oneshot / DIAGNOSIS_PROMPT / 引用工单只读提示）
"""

import pytest

from ai.agents.AiDiagnosisPlatform import pipeline as pipeline_mod
from ai.agents.AiDiagnosisPlatform.action_boundary import (
    TICKET_ACTION_BOUNDARY_REPLY,
    TICKET_ACTION_BOUNDARY_RULE,
    TICKET_REF_READONLY_NOTE,
    guard_fake_ticket_action_claim,
    is_ticket_action_request,
)

# ================================================================
# 祈使请求识别
# ================================================================


@pytest.mark.parametrize(
    "query",
    [
        "帮我撤回",
        "帮我撤回这个工单",
        "帮我把这张单撤回",
        "麻烦你撤回一下",
        "请撤回工单",
        "这个工单帮我撤回",
        "那就撤回",
        "撤回吧",
        "撤回工单",
        "可以帮我撤回吗",
        "帮我转派给张三",
        "帮我把工单转派给张三",
        "把工单关闭",
        "帮我关闭工单",
        "帮我取消这个工单",
        "取消工单",
        "帮我改派",
        "帮我升级上报",
        "帮我催办一下",
        "请帮我重新指派",
        "帮我把工单状态改为已解决",
    ],
)
def test_ticket_action_request_detected(query):
    assert is_ticket_action_request(query), query


@pytest.mark.parametrize(
    "query",
    [
        "我是否可以撤回这个工单？",
        "怎么撤回工单",
        "撤回后状态会怎样",
        "撤回后工单会变为已取消吗",
        "撤回这个工单会怎样",
        "帮我查一下是否已转派",
        "帮我看看工单撤回了吗",
        "帮我撤回了吗",
        "帮我查一下工单转派给谁了",
        "帮我查下我能撤回吗",
        "工单撤回了吗",
        "指派给谁了",
        "基于这个工单提一个扩展需求",
        "这个工单处理的怎么样了",
        "帮我取消提单",
        "帮我取消这个草稿",
        "帮我提醒一下张三",
        "这个工单还有多久处理完",
        "工单流转流程是怎样的",
    ],
)
def test_information_queries_not_treated_as_action_request(query):
    assert not is_ticket_action_request(query), query


# ================================================================
# 虚假回复拦截
# ================================================================

INCIDENT_REPLY = (
    "好的，已收到撤回请求：工单 #1260「希望车可以按边上轨」将由你（提单人）撤回，"
    "撤回后状态变为**已取消**，后续不能再继续处理。\n\n"
    "撤回后建议知会一下当前接单人刘青源，避免他还在安排评估。"
)


def test_guard_rewrites_pasted_incident_reply():
    out = guard_fake_ticket_action_claim(INCIDENT_REPLY, "帮我撤回")
    assert out == TICKET_ACTION_BOUNDARY_REPLY
    assert "已收到撤回请求" not in out
    assert "撤回" in out and "没有操作工单的权限" in out


@pytest.mark.parametrize(
    "reply,query",
    [
        ("好的，工单已撤回。", "帮我撤回一下"),
        ("已帮你撤回该工单，状态变为已取消。", "帮我撤回"),
        ("撤回请求已提交，请等待处理。", "帮我撤回"),
        ("已受理你的撤回申请。", "帮我撤回"),
        ("撤回成功。", "帮我撤回"),
        ("我来帮你撤回，稍等。", "帮我撤回"),
        ("我会为你改派给张三。", "帮我改派给张三"),
        ("已帮你提交撤回申请。", "帮我撤回"),
        ("已经帮你把工单关闭了。", "帮我关闭工单"),
        ("工单状态已更新为已关闭。", "帮我关闭工单"),
        ("好的，已收到。", "帮我撤回"),
    ],
)
def test_guard_rewrites_fake_acceptance_or_success(reply, query):
    assert guard_fake_ticket_action_claim(reply, query) == TICKET_ACTION_BOUNDARY_REPLY


@pytest.mark.parametrize(
    "reply,query",
    [
        ("我没有操作工单的权限，无法帮你撤回；请在工单详情页点「撤回」。", "帮我撤回"),
        ("我无法代为处理，请你在工单详情页自行操作。", "帮我关闭工单"),
        ("撤回后工单状态会变为已取消，之后需要重新提单。", "帮我撤回"),
        ("撤回请求提交后，工单会变为已取消，你可以到历史工单列表点撤回。", "帮我撤回"),
        ("撤回完成后需要重新提单。", "帮我撤回"),
        ("可以撤回。你从历史工单列表找到这张工单后点「撤回」即可。", "我是否可以撤回这个工单？"),
        ("撤回后这张工单就不能再继续处理了。", "我是否可以撤回这个工单？"),
        ("该工单当前状态是已关闭。", "帮我关闭这个工单"),
        ("已关闭的工单不能在列表里操作。", "帮我查一下这个工单"),
    ],
)
def test_guard_keeps_honest_or_informational_replies(reply, query):
    assert guard_fake_ticket_action_claim(reply, query) == reply


# ================================================================
# 流式包装：缓冲整段后再下发（不让「已收到撤回请求」流出去）
# ================================================================


@pytest.mark.asyncio
async def test_guard_stream_events_rewrites_fake_reply(platform):
    fake_message = "好的，已收到撤回请求：工单 #1260 将由你（提单人）撤回"

    async def _events():
        yield {"event": "status", "data": {"stage": "analyzing"}}
        yield {"event": "token", "data": "好的，已收到撤回"}
        yield {"event": "token", "data": "请求：工单 #1260 将由你（提单人）撤回"}
        yield {"event": "result", "data": {"message": fake_message}}

    out = [e async for e in platform._guard_stream_events(_events(), None, "sid-action-1", query="帮我撤回")]
    tokens = "".join(e["data"] for e in out if e["event"] == "token")
    assert tokens == TICKET_ACTION_BOUNDARY_REPLY
    assert "已收到撤回请求" not in tokens
    result = next(e["data"] for e in out if e["event"] == "result")
    assert result["message"] == TICKET_ACTION_BOUNDARY_REPLY
    assert any(e["event"] == "status" for e in out)


@pytest.mark.asyncio
async def test_guard_stream_events_keeps_honest_refusal(platform):
    honest = "我没有操作工单的权限，无法帮你撤回；请在工单详情页点「撤回」。"

    async def _events():
        yield {"event": "token", "data": honest}
        yield {"event": "result", "data": {"message": honest}}

    out = [e async for e in platform._guard_stream_events(_events(), None, "sid-action-2", query="帮我撤回")]
    tokens = "".join(e["data"] for e in out if e["event"] == "token")
    result = next(e["data"] for e in out if e["event"] == "result")
    assert tokens == honest
    assert result["message"] == honest


@pytest.mark.asyncio
async def test_guard_stream_events_leaves_information_answer_alone(platform):
    answer = "可以撤回。你从历史工单列表找到这张工单后点「撤回」即可。"
    fake = "好的，已收到撤回请求"

    async def _events():
        yield {"event": "token", "data": fake}
        yield {"event": "result", "data": {"message": fake}}

    # 信息咨询不是操作请求：不做虚假受理拦截（正常解释操作入口是允许的）
    out = [
        e
        async for e in platform._guard_stream_events(
            _events(), None, "sid-action-3", query="我是否可以撤回这个工单？"
        )
    ]
    tokens = "".join(e["data"] for e in out if e["event"] == "token")
    assert tokens == fake

    # 而真实操作请求 + 诚实回答原样保留
    async def _events2():
        yield {"event": "token", "data": answer}
        yield {"event": "result", "data": {"message": answer}}

    out2 = [
        e async for e in platform._guard_stream_events(_events2(), None, "sid-action-4", query="帮我撤回")
    ]
    assert "".join(e["data"] for e in out2 if e["event"] == "token") == answer


# ================================================================
# 落盘兜底 + prompt 注入
# ================================================================


@pytest.mark.asyncio
async def test_finalize_diagnosis_rewrites_and_persists(platform, make_state):
    state = make_state(phase="diagnosing", problem_summary="", diagnosis_rounds=0)
    sid = state.session_id
    memory = await platform._memory_manager.get_memory(sid)
    memory.turns.append({"role": "user", "content": "帮我撤回"})
    result = await platform._finalize_diagnosis(
        sid,
        state,
        thinking="",
        action="answer",
        message=INCIDENT_REPLY,
        streaming=True,
    )
    assert result["message"] == TICKET_ACTION_BOUNDARY_REPLY
    assert memory.turns[-1]["role"] == "assistant"
    assert memory.turns[-1]["content"] == TICKET_ACTION_BOUNDARY_REPLY


@pytest.mark.asyncio
async def test_oneshot_prompt_has_action_rule_and_readonly_ref_note(platform, make_state, make_request):
    captured = {}

    async def _stream(prompt="", system_prompt="", **kwargs):
        captured["system"] = system_prompt
        yield INCIDENT_REPLY

    platform._llm_client.stream = _stream
    sid = "sid-action-prompt"
    state = make_state(
        session_id=sid,
        phase="diagnosing",
        problem_summary="x",
        ticket_ref_context="#1260 希望车可以按边上轨\n状态：待处理",
    )
    memory = await platform._memory_manager.get_memory(sid)
    memory.turns.append({"role": "user", "content": "帮我撤回"})
    request = make_request(session_id=sid, query="帮我撤回")

    events = [e async for e in platform._diagnosis_oneshot_branch(request, state, memory, "知识库资料")]
    system = captured["system"]
    assert TICKET_ACTION_BOUNDARY_RULE.strip() in system
    assert TICKET_REF_READONLY_NOTE.strip() in system
    assert "#1260 希望车可以按边上轨" in system
    result = next(e["data"] for e in events if e["event"] == "result")
    # 直接分支调用（不经过流式包装）也由 _finalize_diagnosis 兜底改写结果与记忆
    assert result["message"] == TICKET_ACTION_BOUNDARY_REPLY
    assert memory.turns[-1]["content"] == TICKET_ACTION_BOUNDARY_REPLY


def test_diagnosis_prompt_and_planner_declare_ticket_boundary():
    prompt = pipeline_mod.DIAGNOSIS_PROMPT
    assert "不能撤回/撤销/取消工单" in prompt
    assert "已收到撤回/改派请求" in prompt
    planner = pipeline_mod._PLANNER_SYSTEM
    assert "代为操作一张**已有工单**" in planner
    assert "不属于 ticket" in planner


@pytest.mark.asyncio
async def test_run_stream_end_to_end_incident(platform, make_request, monkeypatch):
    """真实 run_stream 全链路（引用工单 + 帮我撤回 + 模型谎称已受理）。"""
    from unittest.mock import AsyncMock

    async def _fake_plan(req, state, memory):
        return "diagnosis", []

    async def _fake_stream(*args, **kwargs):
        for part in [
            "好的，已收到撤回",
            "请求：工单 #1260 将由你（提单人）撤回，",
            "撤回后状态变为已取消。",
        ]:
            yield part

    class _NoTerms:
        async def complete(self, **kwargs):
            return "[]"

    class _ShortTitle:
        async def complete_with_tools(self, **kwargs):
            return {"content": "标题"}

    async def _fake_title_client():
        return _ShortTitle()

    lookup = AsyncMock(return_value="#1260 希望车可以按边上轨\n状态：待处理")
    monkeypatch.setattr(pipeline_mod, "_lookup_ticket_ref", lookup)
    monkeypatch.setenv("AI_PLAN_EXECUTE", "1")
    monkeypatch.setattr(platform, "_plan_tools", _fake_plan)
    monkeypatch.setattr(platform._llm_client, "stream", _fake_stream)
    monkeypatch.setattr(platform, "_noun_extract_client", _NoTerms())
    monkeypatch.setattr(pipeline_mod, "get_intent_client", _fake_title_client)

    request = make_request(
        query="帮我撤回",
        reference_ticket_id=1260,
        skip_retrieval=False,
    )
    events = [ev async for ev in platform.run_stream(request)]
    tokens = "".join(ev["data"] for ev in events if ev["event"] == "token")
    result_ev = [ev for ev in events if ev["event"] == "result"]
    assert result_ev
    assert tokens == TICKET_ACTION_BOUNDARY_REPLY
    assert "已收到撤回请求" not in tokens
    assert result_ev[0]["data"]["message"] == TICKET_ACTION_BOUNDARY_REPLY
    memory = await platform._memory_manager.get_memory(request.session_id)
    assistant_turns = [t["content"] for t in memory.turns if t["role"] == "assistant"]
    assert assistant_turns and assistant_turns[-1] == TICKET_ACTION_BOUNDARY_REPLY
