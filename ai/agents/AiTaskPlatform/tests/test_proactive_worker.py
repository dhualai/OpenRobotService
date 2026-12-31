"""主动介入 Worker：闸门、JSON 判断解析、发布前复检与 discuss 接线。

不连库、不调真 LLM：DB / claim / finish 全部 monkeypatch，LLM 和 agent 用替身。
"""

import asyncio
import inspect
import json
from unittest.mock import AsyncMock, Mock

import pytest

from ai.agents.AiTaskPlatform.services import proactive_worker as w


def _c(cid, created_by, content):
    return {"id": cid, "created_by": created_by, "author": created_by, "content": content}


def _snapshot(comments, *, metadata=None, status="in_progress"):
    meta = {"ai_summary": "用户反馈车停在二楼，已确认激光无异常"}
    meta.update(metadata or {})
    return {
        "task": {"id": 7, "title": "车不动", "description": "二楼停住", "status": status},
        "metadata": meta,
        "comments": comments,
    }


# ── 代码闸门 ─────────────────────────────────────────────────


def test_gate_eligible_with_new_human_comments():
    snap = _snapshot([_c(1, "张三", "车在二楼不走了"), _c(2, "李四", "重试也一样")])
    gate = w._evaluate_gate(snap, now_ts=1_700_000_000, cooldown_minutes=30, max_per_day=3)
    assert gate["eligible"] is True
    assert [c["id"] for c in gate["new_comments"]] == [1, 2]
    assert gate["anchor_id"] == 2


@pytest.mark.parametrize(
    "snap,reason",
    [
        (
            _snapshot([_c(1, "张三", "车停了")], metadata={"ai_participation_mode": "manual"}),
            "participation_manual",
        ),
        (
            _snapshot([_c(1, "张三", "车停了")], metadata={"ai_participation_mode": "off"}),
            "participation_manual",
        ),
        (_snapshot([_c(1, "张三", "车停了")], status="resolved"), "ticket_inactive"),

        (
            _snapshot([_c(1, "张三", "车停了")], metadata={"ai_proactive_checked_comment_id": 1}),
            "no_new_comments",
        ),
        (_snapshot([_c(1, "系统", "工单状态变更为 in_progress")]), "no_human_comments"),
        (_snapshot([_c(1, "张三", "@U老师 帮我看下")]), "explicit_mention"),
        (_snapshot([_c(1, "张三", "车停了"), _c(2, "U老师", "好的，我先看")]), "already_replied"),
    ],
    ids=[
        "manual_mode",
        "off_mode",
        "resolved",

        "no_new_comments",
        "system_notice_only",
        "explicit_mention",
        "already_replied",
    ],
)
def test_gate_skips(snap, reason):
    gate = w._evaluate_gate(snap, now_ts=1_700_000_000, cooldown_minutes=30, max_per_day=3)
    assert gate["eligible"] is False
    assert gate["reason"] == reason


def test_gate_cooldown_and_daily_limit():
    snap = _snapshot(
        [_c(1, "张三", "补充：下午两点开始")],
        metadata={"ai_proactive_last_reply_epoch": 1_700_000_000 - 60},
    )
    gate = w._evaluate_gate(snap, now_ts=1_700_000_000, cooldown_minutes=30, max_per_day=3)
    assert gate["eligible"] is False and gate["reason"] == "cooldown"

    day = "2023-11-14"  # 1_700_000_000 UTC 日期
    snap = _snapshot(
        [_c(1, "张三", "补充")],
        metadata={"ai_proactive_reply_day": day, "ai_proactive_reply_day_count": 3},
    )
    gate = w._evaluate_gate(snap, now_ts=1_700_000_000, cooldown_minutes=30, max_per_day=3)
    assert gate["eligible"] is False and gate["reason"] == "daily_limit"


# ── 判断解析 / prompt ────────────────────────────────────────


@pytest.mark.parametrize(
    "raw,expected_action",
    [
        ('{"action":"reply","reason":"补充排查方向","query":"如何检查库位配置？"}', "reply"),
        ('```json\n{"action":"investigate","reason":"需要看日志","query":"日志记录了什么？"}\n```', "investigate"),
        ('{"action":"reply","query":"解释未到期指第二个动作提前到期"}', "skip"),
        ('{"action":"reply","query":"告诉大家根因已确认是配置错误？"}', "skip"),
        ('{"action":"reply","query":"日志说明了什么？请提单人确认。"}', "skip"),
        ('前言 {"action":"skip","reason":"已有相同建议","query":""} 后记', "skip"),
    ],
)
def test_parse_decision(raw, expected_action):
    d = w.parse_proactive_decision(raw)
    assert d is not None and d["action"] == expected_action


def test_parse_decision_missing_query_turns_into_skip():
    d = w.parse_proactive_decision('{"action":"reply","reason":"有价值"}')
    assert d["action"] == "skip" and d["reason"] == "missing_query"


def test_parse_decision_invalid_returns_none():
    assert w.parse_proactive_decision("完全不是 JSON") is None
    assert w.parse_proactive_decision('{"action":"unknown"}') is None


def test_build_prompt_contains_summary_and_new_comments():
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    gate = w._evaluate_gate(snap, now_ts=1_700_000_000, cooldown_minutes=30, max_per_day=3)
    prompt = w.build_judge_prompt(snap, gate)
    assert "用户反馈车停在二楼" in prompt
    assert "[张三] 车在二楼不走了" in prompt
    assert "action=skip" in prompt


# ── 编排：claim / 调用 discuss / 幂等写回 ────────────────────


class _FakeLLM:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = 0

    async def complete(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.reply


class _FakeAgent:
    def __init__(self, comment_id=88):
        self.comment_id = comment_id
        self.calls = []

    async def discuss(self, **kwargs):
        self.calls.append(kwargs)
        return {"comment_id": self.comment_id, "reply": "补充一下"}


def _patch_runtime(monkeypatch, *, snaps, claim=True, active_run=False):
    state = {"finish": [], "release": [], "claims": [], "retry": AsyncMock(return_value={"ok": True})}
    monkeypatch.setattr(w, "_retry_task", state["retry"])
    if not isinstance(snaps, list):
        snaps = [snaps]
    calls = {"n": 0}

    async def _load(tid):
        idx = min(calls["n"], len(snaps) - 1)
        calls["n"] += 1
        return snaps[idx]

    async def _claim(tid, *, expected_checked, token, **kwargs):
        state["claims"].append((tid, expected_checked, token))
        return claim

    async def _finish(tid, token, **kwargs):
        state["finish"].append({"task_id": tid, "token": token, **kwargs})
        if "advance_to" in kwargs:
            snaps[-1]["metadata"]["ai_proactive_checked_comment_id"] = kwargs["advance_to"]
        return True

    async def _release(tid, token):
        state["release"].append((tid, token))
        return True

    monkeypatch.setattr(w, "proactive_reply_enabled", lambda: True)
    monkeypatch.setattr(w, "proactive_reply_cooldown_minutes", lambda: 30)
    monkeypatch.setattr(w, "proactive_reply_max_per_day", lambda: 3)
    monkeypatch.setattr(w, "_load_snapshot", _load)
    monkeypatch.setattr(w, "_claim_task", _claim)
    monkeypatch.setattr(w, "_finish_task", _finish)
    monkeypatch.setattr(w, "_release_claim", _release)
    monkeypatch.setattr(w, "_checkpoint_skip", AsyncMock(return_value=True))
    monkeypatch.setattr(w, "_has_active_run", lambda tid: active_run)
    state["publish"] = AsyncMock(return_value=88)
    monkeypatch.setattr(w, "_publish_comment", state["publish"])
    return state


def test_evaluate_replies_proactively_and_checkpoints(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM(
        json.dumps(
            {
                "action": "investigate", "source": "knowledge",
                "reason": "可以补充库位参数排查",
                "query": "如何检查库位参数配置？",
            },
            ensure_ascii=False,
        )
    )
    agent = _FakeAgent(comment_id=88)

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is False and res["comment_id"] == 88
    assert agent.calls[0]["trigger"] == "proactive"
    assert agent.calls[0]["query"] == "如何检查库位参数配置？"
    assert not state["finish"]  # 成功发布时由 Backend 原子推进
    assert "_publish_proactive" in agent.calls[0]["context"]


def test_evaluate_skip_advances_checkpoint_without_discuss(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"skip","reason":"已有相同结论","query":""}')
    agent = _FakeAgent()

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "已有相同结论"
    assert agent.calls == []
    assert state["finish"][0]["advance_to"] == 1
    assert state["finish"][0].get("replied") is not True


def test_judge_error_allows_replay_without_counting_reply(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM(error=RuntimeError("llm down"))

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=_FakeAgent(), now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "llm_error"
    assert not state["finish"]
    state["retry"].assert_awaited_once()
    llm.error, llm.reply = None, '{"action":"skip","reason":"已核实"}'
    again = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=_FakeAgent()))
    assert again["reason"] == "已核实" and llm.calls == 2


def test_evaluate_claim_failure_does_nothing(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap, claim=False)
    llm = _FakeLLM("{}")

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=_FakeAgent(), now_ts=1_700_000_000))

    assert res["reason"] == "claim_failed"
    assert llm.calls == 0
    assert state["finish"] == []


def test_evaluate_pre_publish_guard_blocks_explicit_mention(monkeypatch):
    first = _snapshot([_c(1, "张三", "车在二楼不走了")])
    second = _snapshot(
        [
            _c(1, "张三", "车在二楼不走了"),
            _c(2, "李四", "@U老师 再帮我确认下"),
        ]
    )
    state = _patch_runtime(monkeypatch, snaps=[first, second])
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"如何核对配置？"}')
    agent = _FakeAgent()

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "explicit_mention"
    assert agent.calls == []
    assert state["finish"][0]["reason"] == "explicit_mention"


def test_evaluate_active_run_defers_then_processes(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap, active_run=True)
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"如何核对配置？"}')
    agent = _FakeAgent()

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "active_run"
    assert agent.calls == []
    assert not state["finish"] and not state["claims"] and not llm.calls
    assert res["retry_at"] > 1_700_000_000
    monkeypatch.setattr(w, "_has_active_run", lambda tid: False)
    result = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=res["retry_at"]))
    assert not result["skipped"] and len(agent.calls) == 1


def test_evaluate_no_comment_published_schedules_retry(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"如何核对配置？"}')
    agent = _FakeAgent(comment_id=None)

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "no_comment_published"
    state["retry"].assert_awaited_once()
    assert state["finish"] == []


def test_new_comment_without_summary_is_eligible():
    snap = _snapshot([_c(1, "甲", "日志显示请求被拒绝")], metadata={"ai_summary": ""})
    assert w._evaluate_gate(snap)["eligible"]


def test_summary_has_no_proactive_side_effects():
    from ai.agents.AiTaskPlatform.handlers import summarize_flow
    assert "enqueue_proactive" not in inspect.getsource(summarize_flow)


def test_discuss_flow_accepts_trigger_and_returns_comment_id():
    from ai.agents.AiTaskPlatform.handlers.discuss_flow import DiscussFlow

    src = inspect.getsource(DiscussFlow.discuss)
    impl = inspect.getsource(DiscussFlow._discuss_impl)
    assert 'trigger: str = "mention"' in src
    assert "trigger=trigger" in src
    assert 'trigger: str = "mention"' in impl
    assert 'trigger=trigger or "mention"' in impl
    assert '"comment_id": comment_id' in impl


@pytest.mark.parametrize("case", ["empty", "stale", "timeout", "late_error", "recovered", "mention", "mention_changed", "mention_memory", "cancel"])
async def test_proactive_discussion_lifecycle(monkeypatch, case):
    """走真实 discuss 和发布判断，替换外部存储、模型、进度传输。"""
    import ai.config as cfg
    from ai.agents.AiTaskPlatform import memory
    from ai.agents.AiTaskPlatform.capabilities import Router, Supervisor
    from ai.agents.AiTaskPlatform.contexts import agent_state
    from ai.agents.AiTaskPlatform.handlers import discuss_flow
    from ai.agents.AiTaskPlatform.pipeline import AiTaskAgent
    from ai.agents.AiTaskPlatform.schemas import TaskContext
    from ai.agents.AiTaskPlatform.troubleshoot.investigation import Investigation

    snap = _snapshot([_c(1, "用户", "车辆在二楼停住了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    monkeypatch.setattr(cfg, "agent_state_enabled", lambda: False)
    monkeypatch.setattr(agent_state, "discussion_snapshot", lambda *a, **kw: ("", [], snap["comments"], 0))
    monkeypatch.setattr(memory, "prepare_discuss_memory", AsyncMock(return_value=("", "")))
    if case == "mention_memory":
        # 状态读取降级时仍要沿用发布校验过的讨论版本。
        monkeypatch.setattr(cfg, "agent_state_enabled", lambda: True)
        monkeypatch.setattr(agent_state, "load_state", Mock(return_value={}))
        monkeypatch.setattr(agent_state, "save_investigation", Mock())
        monkeypatch.setattr(Investigation, "should_save", lambda *_: True)
        monkeypatch.setattr("ai.agents.AiTaskPlatform.services.agent_state_worker.enqueue_ticket_state", AsyncMock())
    fault = case in ("stale", "mention", "mention_changed", "mention_memory")
    snap["task"]["task_type"] = "problem" if fault else "requirement"
    intent = "log_analysis" if fault else "howto"
    monkeypatch.setattr(Router, "classify_full", AsyncMock(return_value={"intent": intent}))
    plan = AsyncMock(return_value={})
    if case == "timeout":
        plan.side_effect = TimeoutError()
    if case == "cancel":
        plan.side_effect = asyncio.CancelledError()
    if case == "late_error":
        monkeypatch.setattr(discuss_flow, "build_reply_prompt", AsyncMock(side_effect=RuntimeError()))
    monkeypatch.setattr(Supervisor, "run", plan)

    async def prepare(inv, *args, **kwargs):
        inv.update({"scope": "usp", "check": "检查车辆状态"}, {})
        inv.update({}, {}, replan=True)
        assert inv.assessment["stale"]

    if fault:
        monkeypatch.setattr(Investigation, "prepare", prepare)
        monkeypatch.setattr(Investigation, "plan_context", lambda self: "")

    progress = []

    async def capture(task_id, run_id, todos, phase):
        progress.append((run_id, phase))

    monkeypatch.setattr(discuss_flow, "_broadcast_ai_progress_await", capture)
    agent = AiTaskAgent()
    agent._retriever = Mock()
    agent._llm_client = Mock()
    agent._llm_client.stream = Mock(return_value=AsyncMock())
    agent._llm_client.complete = AsyncMock(return_value="恢复后的正文" if case == "recovered" else "")
    agent._load_task_context = AsyncMock(return_value=TaskContext(
        task_id="7", task_type="problem" if fault else "requirement", title="车辆状态", discussion_revision="v1",
    ))
    write = agent._add_diagnosis_comment_short = Mock(return_value=88)
    judge = _FakeLLM('{"action":"investigate","source":"knowledge","reason":"补充","query":"如何检查车辆状态？"}')
    if case == "recovered":
        judge.complete = AsyncMock(side_effect=[
            judge.reply, '{"publish":true,"value":"next_step","basis":"车辆在二楼停住了","delta":"恢复后的正文"}',
        ])

    async def evaluate():
        return await w.evaluate_proactive_reply(7, llm=judge, agent=agent)

    if case == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await evaluate()
        write.assert_not_called()
        assert len(state["release"]) == 1
    elif case == "mention_changed":
        from ai.agents.AiTaskPlatform.contexts.comments import StaleDiscussion
        write.side_effect = StaleDiscussion(7)
        rewrite = AsyncMock()
        result = await agent.discuss(task_id="7", query="检查车辆状态", context={}, trigger="mention", on_rewrite=rewrite)
        assert result["stale_discussion"] is True
        assert result["comment_id"] is None and "未发布" in result["reply"]
        assert rewrite.await_args.args == (result["reply"],)
    elif case in ("mention", "mention_memory"):
        result = await agent.discuss(task_id="7", query="检查车辆状态", context={}, trigger="mention")
        assert "未能完成对新增材料的判断" in result["reply"]
        write.assert_called_once()
        assert write.call_args.kwargs["expected_revision"] == "v1"
        if case == "mention_memory":
            agent_state.save_investigation.assert_called_once()
            assert agent_state.save_investigation.call_args.args[3] == "v1"
    elif case == "recovered":
        assert (await evaluate())["comment_id"] == 88
        assert judge.complete.await_count == 2
        write.assert_not_called()
        state["publish"].assert_awaited_once()
    elif case in ("empty", "timeout", "late_error"):
        assert (await evaluate())["skipped"]
        write.assert_not_called()
        state["retry"].assert_awaited_once()
        assert not state["finish"]
    else:
        assert (await evaluate())["skipped"]
        write.assert_not_called()
        assert state["finish"][0]["advance_to"] == 1
        assert not state["finish"][0].get("replied")
        assert (await evaluate())["reason"] == "no_new_comments"
        assert judge.calls == 1
        snap["comments"].append(_c(2, "用户", "有新的车辆记录"))
        judge.reply = '{"action":"skip","reason":"已处理"}'
        await evaluate()
        assert judge.calls == 2
    if case in ("mention", "mention_changed", "mention_memory"):
        assert [phase for _, phase in progress] == ["running", "done"]
        assert progress[0][0] == progress[1][0]
    else:
        assert progress == []


# 生产讨论脱敏回放：保留先后关系和分歧，不使用真实账号、附件或现场地址。
@pytest.mark.parametrize("messages,reason", [
    (["甲 确认同意节点「排期」，达成协商一致",
      "乙 预期「排期」时间（周五）。缘由：正在协调。（本轮协商回合：2/3）"], "no_human_comments"),
    (["信息描述不清晰", "@工程师 未到期是什么意思？"], "directed_question"),
], ids=["ORS-1470", "ORS-1549"])
async def test_skip_before_planning(monkeypatch, messages, reason):
    earlier = "版本可在心跳中上报，老版本兼容处理。" if reason == "no_human_comments" else "需核对货叉动作时间。"
    snap = _snapshot([_c(1, "U老师", earlier)] +
                     [_c(i, "甲", s) for i, s in enumerate(messages, 2)],
                     metadata={"ai_proactive_checked_comment_id": 1})
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = _FakeLLM()
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=_FakeAgent())
    assert result["reason"] == reason
    assert not state["claims"] and judge.calls == 0


@pytest.mark.parametrize("history,draft,value,basis,expected", [
    (["扫码点原地等待，第二段沿用同车", "甲 完成阶段「需求澄清」，进入「测试」"],
     "若读码失败或第二段未下发，车辆可能长期占道。建议补充超时告警和人工接管条件。",
     "risk", "扫码点原地等待", True),
    (["AI:之前推测是轮廓问题", "截图显示休息任务没打断", "乙 确认协商节点「等待外部条件」，开始处理工单"],
     "轮廓假设证据不足。请对齐停车、取消请求和任务结束的时间，区分先停车还是先取消。",
     "correction", "截图显示休息任务没打断", True),
    (["截图显示休息任务没打断"], "手动取消休息任务，恢复就能确认根因。", "unsafe", "", False),
    (["任务804记录 floor=None", "已确认楼层参数为空，转交排查"], "808和809楼层参数为空。", "evidence", "808和809楼层参数为空", False),
    (["任务804记录 floor=None", "已确认楼层参数为空，转交排查"], "楼层没有值，并非超范围。", "duplicate", "", False),
    (["AI:建议由 CI 校验接口清单", "看不懂这个是要干嘛？", "我也没看懂"],
     "各模块列出已有的可调用接口并统一文档入口。例如算法模块列出调用方式、输入和输出。",
     "clarification", "统一文档入口", True),
    (["AI:建议由 CI 校验接口清单", "看不懂这个是要干嘛？", "我也没看懂"],
     "发布时必须由 CI 校验接口清单。", "clarification", "建议由 CI 校验接口清单", False),
], ids=["ORS-1522", "ORS-1624", "ORS-1624-unsafe", "ORS-1649-wrong-id", "ORS-1649-repeat",
        "ORS-1685", "ORS-1685-invented-requirement"])
async def test_proactive_value_replay(monkeypatch, history, draft, value, basis, expected):
    comments = [_c(i, "U老师" if msg.startswith("AI:") else f"用户{i}", msg.removeprefix("AI:"))
                for i, msg in enumerate(history, 1)]
    snap = _snapshot(comments)
    snap["task"].update(title="讨论", description="各模块已有接口统一文档入口" if "我也没看懂" in history else "")
    snap["metadata"]["ai_summary"] = "已生成摘要"
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = [
        '{"action":"reply","reason":"待核实","query":"当前讨论还遗漏了什么？"}',
        json.dumps(dict(publish=bool(basis), value=value, basis=basis, delta=draft[:12],
                        previous="之前推测是轮廓问题" if value == "correction" else "")),
    ]
    agent = _draft_agent(monkeypatch, comments, draft)
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    assert judge.complete.await_count == 2
    prompt = judge.complete.await_args.kwargs["prompt"]
    assert draft in prompt and comments[0]["content"] in prompt
    assert result["skipped"] is not expected
    agent._add_diagnosis_comment_short.assert_not_called()
    assert state["publish"].await_count == int(expected)
    if expected:
        assert state["publish"].await_args.args == (7, draft)
        assert not state["finish"]
    if not expected:
        assert state["finish"][0]["advance_to"] == len(comments)
        assert (await w.evaluate_proactive_reply(7, llm=judge, agent=agent))["reason"] == "no_new_comments"


def _draft_agent(monkeypatch, comments, draft):
    """固定候选正文，运行真实讨论、审核、评论发布和水位线分支。"""
    import ai.config as cfg
    from ai.agents.AiTaskPlatform import memory
    from ai.agents.AiTaskPlatform.capabilities import Router
    from ai.agents.AiTaskPlatform.contexts import agent_state
    from ai.agents.AiTaskPlatform.pipeline import AiTaskAgent
    from ai.agents.AiTaskPlatform.schemas import TaskContext

    monkeypatch.setattr(cfg, "agent_state_enabled", lambda: False)
    monkeypatch.setattr(agent_state, "discussion_snapshot", lambda *a, **kw: ("", [], comments, 0))
    monkeypatch.setattr(memory, "prepare_discuss_memory", AsyncMock(return_value=("", "")))
    monkeypatch.setattr(Router, "classify_full", AsyncMock(return_value={"intent": "pure_chat"}))

    async def stream(**kwargs):
        yield draft

    agent = AiTaskAgent()
    agent._retriever = Mock()
    agent._llm_client = Mock(stream=stream)
    agent._load_task_context = AsyncMock(return_value=TaskContext(task_id="7", title="讨论"))
    agent._add_diagnosis_comment_short = Mock(return_value=88)
    return agent


@pytest.mark.parametrize("response,reason", [
    (TimeoutError(), "timeout"), (RuntimeError(), "unavailable"), ("不是 JSON", "invalid"),
    ('{"publish":"true","value":"risk"}', "invalid"),
    ('{"publish":true,"value":"risk","basis":"原地等待","delta":"不存在的增量"}', "unsupported"),
])
async def test_review_fails_closed(monkeypatch, response, reason):
    snap = _snapshot([_c(1, "甲", "原地等待")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = ['{"action":"reply","query":"有哪些风险？"}', response]
    agent = _draft_agent(monkeypatch, snap["comments"], "若后续任务未下发，可能会长期占道。")
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    assert result["reason"] == "review_" + reason
    agent._add_diagnosis_comment_short.assert_not_called()
    if reason in ("timeout", "unavailable", "invalid"):
        state["retry"].assert_awaited_once()
        assert not state["finish"]
    else:
        assert not state["finish"][0].get("replied")


async def test_review_checks_actual_evidence_and_redacts_secrets():
    judge = _FakeLLM('{"publish":true,"value":"evidence","basis":"任务804楼层为空","delta":"任务804楼层为空"}')
    result = await w.review_reply(judge, {}, [("human", "任务804楼层为空")], "核对发现任务804楼层为空", "")
    assert not result["publish"]
    judge.complete = AsyncMock(return_value=judge.reply)
    result = await w.review_reply(judge, {}, [], "核对发现任务804楼层为空", "token=secret123 任务804楼层为空")
    assert result["publish"]
    assert "secret123" not in judge.complete.await_args.kwargs["prompt"]


async def test_exact_repeat_skips_review_call():
    judge = _FakeLLM()
    result = await w.review_reply(judge, {}, [("ai", "已确认楼层为空")], "已确认楼层为空", "")
    assert not result["publish"] and judge.calls == 0


@pytest.mark.parametrize("role,previous,basis,expected", [
    ("ai", "初步怀疑车辆离线", "payload.destination=null", True),
    ("human", "初步怀疑车辆离线", "payload.destination=null", True),
    ("human", "初步怀疑车辆离线", "本轮查到未入队", True),
    ("ai", "初步怀疑车辆离线", "初步怀疑车辆离线", False),
    ("ai", "初步怀疑车辆离线", "早前记录车辆未响应", False),
    ("ai", "初步怀疑车辆离线", "工单原始描述", False),
    ("ai", "初步怀疑车辆离线", "payload.destination=123", False),
    ("ai", "不存在的旧判断", "payload.destination=null", False),
    ("ai", "", "payload.destination=null", False),
    ("human", "同一条发言", "payload.destination=null", False),
])
async def test_correction_requires_separate_new_evidence(role, previous, basis, expected):
    comments = [(role, "初步怀疑车辆离线"), ("human", "早前记录车辆未响应"),
                ("new_human", "同一条发言：payload.destination=null")]
    draft = "先查提交端的目的地字段。"
    judge = _FakeLLM(json.dumps(dict(publish=True, value="correction", previous=previous,
                                     basis=basis, delta=draft)))
    result = await w.review_reply(judge, {"description": "工单原始描述"}, comments, draft, "本轮查到未入队")
    assert result["publish"] is expected


async def test_user_quote_as_basis_and_in_draft():
    quote = "我也没看懂这个需求"
    delta = "统一入口可以一次查到各模块的接口文档。"
    judge = _FakeLLM(json.dumps(dict(publish=True, value="clarification", basis=quote, delta=delta)))
    result = await w.review_reply(judge, {}, [("human", quote)], f"你提到「{quote}」，{delta}", "")
    assert result["publish"]


async def test_gateway_log_correction_after_new_user_comment(monkeypatch):
    log = ("10:12:03.104 req=R51 task=T7301 validation failed: destination is required, "
           "payload.destination=null；10:12:03.105 req=R51 task=T7301 HTTP 422, enqueued=false, dispatch_count=0。")
    previous = "初步怀疑车辆离线"
    draft = "网关校验未通过，任务没有入队，先查提交端目的地字段。"
    comments = [_c(1, "U老师", previous), _c(2, "甲", "暂时没别的信息"), _c(3, "乙", log)]
    snap = _snapshot(comments, metadata={"ai_proactive_checked_comment_id": 2})
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = [
        '{"action":"reply","query":"网关日志对之前的判断有什么影响？"}',
        json.dumps(dict(publish=True, value="correction", previous=previous, basis=log, delta=draft)),
    ]
    agent = _draft_agent(monkeypatch, comments, draft)
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    assert not result["skipped"]
    state["publish"].assert_awaited_once()
    assert state["publish"].await_args.args == (7, draft)
    assert state["publish"].await_args.kwargs["anchor"] == 3
    discussion = json.loads(judge.complete.await_args.kwargs["prompt"])["discussion"]
    assert [item["role"] for item in discussion] == ["ai", "human", "new_human"]


async def test_first_comment_event_ignores_historical_mention_and_duplicate(monkeypatch):
    snap = _snapshot([_c(1, "甲", "@U老师 看一下"), _c(7, "乙", "新证据")], metadata={"ai_summary": ""})
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"skip","reason":"已处理"}')
    assert (await w.evaluate_proactive_reply(7, comment_id=7, llm=llm))["reason"] == "已处理"
    assert state["finish"][0]["advance_to"] == 7
    snap["comments"].append(_c(8, "甲", "新讨论"))
    assert (await w.evaluate_proactive_reply(7, comment_id=7, llm=llm))["reason"] == "no_new_comments"
    assert llm.calls == 1


async def test_snapshot_error_releases_claim_without_database_fallback(monkeypatch):
    snap = _snapshot([_c(1, "甲", "补充日志")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    monkeypatch.setattr(w, "_load_snapshot", AsyncMock(side_effect=[snap, TimeoutError()]))
    llm = _FakeLLM('{"action":"reply","query":"新证据说明什么？"}')
    with pytest.raises(TimeoutError):
        await w.evaluate_proactive_reply(7, llm=llm)
    assert len(state["release"]) == 1
    state["publish"].assert_not_awaited()


@pytest.mark.parametrize("raw,expected", [(b"7:18", 18), (b"7", None)])
async def test_consumer_decodes_comment_and_legacy_events(monkeypatch, raw, expected):
    stop = asyncio.Event()

    async def pop(*args, **kwargs):
        stop.set()
        return raw, b"0", 0.0

    redis = AsyncMock()
    monkeypatch.setattr(w, "_pop_due", pop)
    monkeypatch.setattr(w, "proactive_reply_enabled", lambda: True)
    monkeypatch.setattr("redis.asyncio.from_url", Mock(return_value=redis))
    evaluate = AsyncMock(return_value={"skipped": True})
    monkeypatch.setattr(w, "evaluate_proactive_reply", evaluate)
    await w._consumer("queue", stop)
    evaluate.assert_awaited_once()
    assert evaluate.await_args.args == (7,)
    assert evaluate.await_args.kwargs["comment_id"] == expected
    assert callable(evaluate.await_args.kwargs["same_activation"])
    redis.aclose.assert_awaited_once()


async def test_reply_skips_router_and_planning(monkeypatch):
    from ai.agents.AiTaskPlatform.capabilities import Router, Supervisor
    snap = _snapshot([_c(1, "甲", "日志显示请求未入队")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    draft = "先核对提交端的目的地字段。"
    agent = _draft_agent(monkeypatch, [], draft)
    plan = AsyncMock()
    monkeypatch.setattr(Supervisor, "run", plan)
    judge = AsyncMock()
    judge.complete.side_effect = ['{"action":"reply","query":"日志说明了什么？"}',
        json.dumps(dict(publish=True, value="next_step", basis="请求未入队", delta=draft))]
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    assert not result["skipped"]
    Router.classify_full.assert_not_awaited()
    plan.assert_not_awaited()
    state["publish"].assert_awaited_once()


async def test_no_investigation_of_missing_screenshot(monkeypatch):
    snap = _snapshot([_c(1, "甲", "截图显示任务未打断")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = _FakeLLM('{"action":"investigate","source":"attachment","query":"截图显示什么？"}')
    agent = _FakeAgent()
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    assert result["reason"] == "no_investigation_source"
    assert not agent.calls and not state["publish"].called


async def test_evidence_must_match_new_user_or_tool():
    draft = "本次请求未进入调度。"
    quote = "HTTP 422, enqueued=false"
    judge = _FakeLLM(json.dumps(dict(publish=True, value="evidence", basis=quote, delta=draft)))
    for role in ("ai", "human", "new_human"):
        result = await w.review_reply(judge, {}, [(role, quote)], draft, "")
        assert result["publish"] == (role == "new_human")
    assert (await w.review_reply(judge, {}, [], draft, quote))["publish"]


async def test_long_proactive_reply_not_truncated_or_published():
    judge = _FakeLLM()
    result = await w.review_reply(judge, {}, [], "甲" * 151, "")
    assert result["value"] == "too_long" and not judge.calls


async def test_discussion_read_uses_flat_snapshot_and_never_falls_back(monkeypatch):
    from ai.agents.AiTaskPlatform.capabilities.tools.discussion_read import DiscussionReadCapability
    from ai.agents.AiTaskPlatform.contexts import comments
    load = Mock(return_value=[])
    monkeypatch.setattr(comments, "load_comment_rows_after", load)
    cap = DiscussionReadCapability()
    ctx = {"current_task": {"task_id": "7"}, "public_comments": [_c(1, "甲", "公开依据")]}
    result = await cap(**ctx, params={"keyword": "公开依据"})
    assert result.ok and "公开依据" in result.text
    assert (await cap(current_task=ctx["current_task"], public_comments=[])).ok
    assert not (await cap(task_id=8, **ctx)).ok
    load.assert_not_called()
    assert (await cap(current_task=ctx["current_task"])).ok
    load.assert_called_once_with("7", after_id=0)


async def test_clarification_omits_old_ai_suggestions_but_review_keeps_history(monkeypatch):
    snap = _snapshot([_c(1, "U老师", "建议引入 CI 校验"), _c(2, "甲", "我没看懂这个需求")])
    _patch_runtime(monkeypatch, snaps=snap)
    judge = _FakeLLM('{"action":"reply","purpose":"clarification","query":"模型代拟的断言。"}')
    agent = _FakeAgent()
    await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    context = agent.calls[0]["context"]
    assert context["_direct_material"] == [("new_human", "我没看懂这个需求")]
    judge.reply = '{"publish":false,"value":"no_value"}'
    judge.complete = AsyncMock(return_value=judge.reply)
    await context["_review_reply"]("接口文档统一入口", "")
    assert "CI" in judge.complete.await_args.kwargs["prompt"]
    assert "模型代拟" not in agent.calls[0]["query"]


def test_attachment_only_and_quote_keep_turn_without_raw_credentials():
    snap = _snapshot([_c(1, "甲", "请核对时间线"), dict(_c(2, "乙", ""), reply_to=1,
                     attachments=["private/folder/dispatch.log?token=object-secret"])],
                     metadata={"ai_proactive_checked_comment_id": 1, "ai_summary": "token=forgotten-secret"})
    snap["task"].update(title="password=title-secret", description="电话13812345678")
    gate = w._evaluate_gate(snap)
    assert gate["eligible"]
    prompt = w.build_judge_prompt(snap, gate)
    assert "dispatch.log" in prompt and "回复 #1" in prompt
    assert "private/folder" not in prompt and "-secret" not in prompt and "13812345678" not in prompt


def test_directed_turn_and_mention_priority():
    snap = _snapshot([_c(1, "甲", "@张工 为什么失败？"), _c(2, "甲", "昨天升级之后出现的")])
    assert w._evaluate_gate(snap)["reason"] == "directed_question"
    snap["comments"].append(_c(3, "乙", "@U老师 请看日志"))
    assert w._evaluate_gate(snap)["reason"] == "explicit_mention"


async def test_debounce_never_advances_and_edit_reopens_checked_id(monkeypatch):
    snap = _snapshot([_c(1, "甲", "目的地校验失败")], metadata={"ai_proactive_checked_comment_id": 1})
    snap.update(pending_ids=[1], ready_at=1010, revision="new")
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"skip","reason":"已确认"}')
    result = await w.evaluate_proactive_reply(7, comment_id=1, llm=llm, now_ts=1001)
    assert result["reason"] == "debouncing" and not state["finish"] and not state["claims"]
    result = await w.evaluate_proactive_reply(7, comment_id=1, llm=llm, now_ts=1011)
    assert result["reason"] == "已确认" and llm.calls == 1


@pytest.mark.parametrize("value,allowed", [("correction", True), ("clarification", False)])
async def test_cooldown_requires_reviewed_increment(monkeypatch, value, allowed):
    snap = _snapshot([_c(1, "U老师", "车辆可能离线"), _c(2, "甲", "网关返回 HTTP 422，任务未入队")],
                     metadata={"ai_proactive_checked_comment_id": 1, "ai_proactive_last_reply_epoch": 9900})
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = ['{"action":"reply","purpose":"correction"}',
        json.dumps(dict(publish=True, value=value, previous="车辆可能离线", basis="任务未入队", delta="先撤回离线推测"))]
    agent = _draft_agent(monkeypatch, snap["comments"], "先撤回离线推测，任务在入口就被拒绝了。")
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent, now_ts=10000)
    assert judge.complete.await_count == 2
    assert bool(result.get("comment_id")) == allowed
    assert state["publish"].await_count == int(allowed)
    snap["metadata"].update(ai_proactive_reply_day="1970-01-01", ai_proactive_reply_day_count=3,
                            ai_proactive_checked_comment_id=1)
    assert w._evaluate_gate(snap, now_ts=10000, max_per_day=3)["reason"] == "daily_limit"


async def test_same_id_changed_during_judgement(monkeypatch):
    first = dict(_snapshot([_c(1, "甲", "任务A")]), revision="old")
    second = dict(_snapshot([_c(1, "甲", "任务B")]), revision="new")
    state = _patch_runtime(monkeypatch, snaps=[first, second])
    agent = _FakeAgent()
    result = await w.evaluate_proactive_reply(7, llm=_FakeLLM('{"action":"reply","purpose":"risk"}'), agent=agent)
    assert result["reason"] == "discussion_changed"
    assert not agent.calls and state["release"] and not state["finish"]


async def test_model_filter_cleans_tool_results_and_does_not_leak_across_tasks():
    from ai.core.llm import _filtered_payload, model_text_filter

    payload = {"messages": [{"role": "tool", "content": "token=tool-secret 13812345678"},
                            {"role": "user", "content": [{"type": "text", "text": "password=demo-secret"}]}],
               "input": [{"content": "a@example.org"}], "instructions": "Bearer abc123456789"}
    async def inspect(filtered):
        if filtered:
            with model_text_filter(w._clean):
                await asyncio.sleep(0)
                return _filtered_payload(payload)
        return _filtered_payload(payload)
    protected, normal = await asyncio.gather(inspect(True), inspect(False))
    for secret in ("tool-secret", "13812345678", "demo-secret", "a@example.org", "abc123456789"):
        assert secret not in str(protected) and secret in str(normal)
    assert _filtered_payload(payload) is payload


async def test_durable_recovery_handles_multiple_pages_without_moving_scheduled_deadline(monkeypatch):
    pages = AsyncMock(side_effect=[list(range(1, 101)), [201]])
    monkeypatch.setattr(w, "_due_tasks", pages)
    redis = AsyncMock()
    await w._recover_pending(redis, "test")
    assert [c.args[0] for c in pages.await_args_list] == [0, 100]
    assert redis.zadd.await_count == 2
    redis.zadd.assert_awaited_with("test:scheduled", {"201": 0}, nx=True)


async def test_explicit_skip_does_not_retry_or_publish(monkeypatch):
    snap = _snapshot([_c(1, "甲", "已解决")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    agent = _draft_agent(monkeypatch, snap["comments"], "SKIP")
    result = await w.evaluate_proactive_reply(7, llm=_FakeLLM('{"action":"reply","purpose":"risk"}'), agent=agent)
    assert result["reason"] == "review_no_value"
    state["retry"].assert_not_awaited()
    state["publish"].assert_not_awaited()


async def test_pending_turn_ignores_past_mentions_and_keeps_public_reply_context(monkeypatch):
    snap = _snapshot([_c(1, "乙", "@U老师 昨天已解决"), _c(4, "甲", "任务 A 失败"),
                      dict(_c(6, "乙", "新证据"), reply_to=4)], metadata={"ai_summary": ""})
    snap.update(pending_ids=[6], revision="public-turn")
    _patch_runtime(monkeypatch, snaps=snap)
    judge = _FakeLLM('{"action":"investigate","source":"discussion","query":"任务 A 的原始记录是什么？"}')
    agent = _FakeAgent()
    result = await w.evaluate_proactive_reply(7, comment_id=0, llm=judge, agent=agent)
    assert result["comment_id"] == 88
    assert "回复 #4" in w.build_judge_prompt(snap, w._evaluate_gate(snap))
    snap["pending_ids"] = []
    assert (await w.evaluate_proactive_reply(7, comment_id=0, llm=judge))["reason"] == "no_new_comments"
    assert judge.calls == 1


def test_judge_redacts_sensitive_values_before_clipping():
    snap = _snapshot([_c(1, "甲", 'access_token=secret-abc Authorization: Bearer abcdefghi123'),
                      _c(2, "乙", '手机号13800001111，"password": "pass phrase forgotten"')])
    snap["task"]["description"] = "client_secret=secretXYZ"
    prompt = w.build_judge_prompt(snap, w._evaluate_gate(snap))
    for secret in ("secret-abc", "abcdefghi123", "13800001111", "pass phrase", "forgotten", "secretXYZ"):
        assert secret not in prompt


async def test_review_and_publish_share_safe_body(monkeypatch):
    snap = _snapshot([_c(1, "甲", "网关返回 422，任务未入队")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = ['{"action":"reply","purpose":"risk"}',
        json.dumps(dict(publish=True, value="risk", basis="任务未入队", delta="请先核对目的地字段"))]
    agent = _draft_agent(monkeypatch, snap["comments"], "请先核对目的地字段。token=example-only-123，电话13800001111")
    await w.evaluate_proactive_reply(7, llm=judge, agent=agent)
    reviewed = json.loads(judge.complete.await_args.kwargs["prompt"])["candidate"]
    assert "example-only-123" not in reviewed and "13800001111" not in reviewed
    state["publish"].assert_awaited_once()
    assert state["publish"].await_args.args[1] == reviewed


async def test_switch_off_during_review_prevents_publication_and_retries(monkeypatch):
    snap = _snapshot([_c(1, "甲", "目的地为空")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    async def answer(**kw):
        if "candidate" not in kw["prompt"]:
            return '{"action":"reply","purpose":"risk"}'
        monkeypatch.setattr(w, "proactive_reply_enabled", lambda: False)
        return json.dumps(dict(publish=True, value="risk", basis="目的地为空", delta="请核对目的地字段"))
    agent = _draft_agent(monkeypatch, snap["comments"], "请核对目的地字段。")
    llm = AsyncMock()
    llm.complete.side_effect = answer
    result = await w.evaluate_proactive_reply(7, llm=llm, agent=agent)
    assert result["reason"] == "disabled"
    state["publish"].assert_not_awaited()
    state["retry"].assert_not_awaited()
    assert state["finish"][0]["reason"] == "disabled"


async def test_disabled_backlog_does_not_reopen_on_resume(monkeypatch):
    snap = _snapshot([_c(1, "甲", "@U老师 旧问题"), _c(2, "乙", "停用期间的补充")])
    snap.update(pending_ids=[1, 2], event_times={"1": 10, "2": 15}, revision="before")
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"skip","reason":"无需回复"}')
    result = await w.evaluate_proactive_reply(7, comment_id=0, disabled_through=20, llm=llm)
    assert result["reason"] == "disabled" and llm.calls == 0
    w._checkpoint_skip.assert_awaited_once()
    snap["comments"].append(_c(3, "乙", "新的现场问题"))
    snap["pending_ids"].append(3)
    snap["event_times"]["3"] = 21
    result = await w.evaluate_proactive_reply(7, comment_id=0, disabled_through=20, llm=llm)
    assert result["reason"] == "无需回复" and llm.calls == 1
    assert len(state["claims"]) == 1


@pytest.mark.parametrize("tail_ai", [True, False])
async def test_history_edit_stays_in_generation_and_correction_review(monkeypatch, tail_ai):
    rows = [_c(1, "甲", "更正，同一请求 HTTP 422 未入队")]
    rows.extend(_c(i, "甲", "早先的发言") for i in range(2, 18))
    rows.append(_c(18, "U老师", "初步推测车辆离线"))
    if not tail_ai:
        rows.append(_c(19, "乙", "稍后看"))
    snap = _snapshot(rows, metadata={"ai_proactive_checked_comment_id": rows[-1]["id"]})
    snap.update(pending_ids=[1], edited_ids=[1], revision="after")
    state = _patch_runtime(monkeypatch, snaps=snap)
    agent = _draft_agent(monkeypatch, rows, "撤回离线推测，任务被网关拒绝。")
    llm = AsyncMock()
    llm.complete.side_effect = ['{"action":"reply","purpose":"correction"}',
         json.dumps(dict(publish=True, value="correction", previous="初步推测车辆离线",
                         basis="HTTP 422 未入队", delta="撤回离线推测"))]
    original = agent.discuss
    agent.discuss = AsyncMock(side_effect=original)
    result = await w.evaluate_proactive_reply(7, comment_id=0, llm=llm, agent=agent)
    assert result.get("comment_id") == 88
    material = agent.discuss.await_args.kwargs["context"]["_direct_material"]
    assert material[-1] == ("new_human", rows[0]["content"])
    state["publish"].assert_awaited_once()
    snap["edited_ids"] = []
    if tail_ai:
        assert w._evaluate_gate(snap)["reason"] == "already_replied"


async def test_clarification_cannot_cite_its_own_candidate():
    candidate = "把分散的接口文档放在同一处，方便大家查。"
    judge = _FakeLLM(json.dumps(dict(publish=True, value="clarification", basis=candidate, delta="方便大家查")))
    result = await w.review_reply(judge, {"description": "各模块已有接口统一文档入口"},
                                  [("new_human", "我也没看懂")], candidate, "")
    assert result == {"publish": False, "value": "unsupported"}


def test_emergency_stop_is_not_cached(monkeypatch, tmp_path):
    import ai.config as config

    env = tmp_path / "local.env"
    monkeypatch.setattr(config, "_ENV_FILE", env)
    monkeypatch.setattr(config, "_hot_env_cache", {})
    env.write_text("ENABLE_PROACTIVE_REPLY=1", encoding="utf-8")
    assert config.proactive_reply_enabled()
    env.write_text("ENABLE_PROACTIVE_REPLY=0", encoding="utf-8")
    assert not config.proactive_reply_enabled()


async def test_long_run_renews_and_stops_when_cancelled(monkeypatch):
    renewed = asyncio.Event()
    async def renew(tid, token):
        assert tid == 7 and token == "owner"
        renewed.set()
        await asyncio.Event().wait()
    call = AsyncMock(side_effect=renew)
    monkeypatch.setattr(w, "_RENEW_SECONDS", 0.001)
    monkeypatch.setattr(w, "_renew_claim", call)
    monkeypatch.setattr(w, "proactive_reply_enabled", lambda: True)
    async def run():
        async with w._renew_while_running(7, "owner"):
            await asyncio.Event().wait()
    job = asyncio.create_task(run())
    await asyncio.wait_for(renewed.wait(), 2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    call.assert_awaited_once_with(7, "owner")


async def test_stop_then_resume_invalidates_old_generation(monkeypatch):
    snap = _snapshot([_c(1, "甲", "网关返回 422，任务未入队")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = ['{"action":"reply","purpose":"risk"}',
        json.dumps(dict(publish=True, value="risk", basis="任务未入队", delta="核对目的地字段"))]
    agent = _draft_agent(monkeypatch, snap["comments"], "核对目的地字段。")
    redis = AsyncMock()
    redis.mget.return_value = [b"2", b"1234.5"]
    result = await w.evaluate_proactive_reply(7, llm=judge, agent=agent,
        same_activation=lambda: w._same_activation(redis, "q", b"0"))
    assert result["reason"] == "disabled"
    state["publish"].assert_not_awaited()
    state["retry"].assert_not_awaited()


async def test_hung_investigation_stops_renewing_and_retries_silently(monkeypatch):
    snap = _snapshot([_c(1, "甲", "有一份调度日志")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    monkeypatch.setattr(w, "_MAX_RUN_SECONDS", .02)
    agent = AsyncMock()
    async def hang(**kwargs):
        await asyncio.Event().wait()
    agent.discuss.side_effect = hang
    llm = _FakeLLM('{"action":"investigate","source":"knowledge","query":"如何核对调度条件？"}')
    result = await w.evaluate_proactive_reply(7, llm=llm, agent=agent)
    assert result["reason"] == "discuss_error"
    state["publish"].assert_not_awaited()
    state["retry"].assert_awaited_once()


async def test_burst_keeps_early_evidence_in_judgement_draft_and_review(monkeypatch):
    rows = [_c(1, "U老师", "初步判断车辆离线"),
            _c(2, "甲", "心跳 HTTP 200 " + "记录" * 550 + " R51 HTTP 422，任务未入队 token=fake-secret-123 " + "结束" * 400)]
    rows.extend(_c(i, "乙", "等待后续进展") for i in range(3, 17))
    snap = _snapshot(rows)
    snap.update(pending_ids=list(range(2, 17)), revision="burst")
    state = _patch_runtime(monkeypatch, snaps=snap)
    judge = AsyncMock()
    judge.complete.side_effect = [
        '{"action":"reply","purpose":"correction"}',
        json.dumps(dict(publish=True, value="correction", previous="初步判断车辆离线",
                        basis="R51 HTTP 422，任务未入队", delta="撤回离线判断")),
    ]
    agent = _draft_agent(monkeypatch, rows, "撤回离线判断，网关已经拒绝了任务。")
    agent.discuss = AsyncMock(side_effect=agent.discuss)
    await w.evaluate_proactive_reply(7, comment_id=0, llm=judge, agent=agent)
    prompts = [call.kwargs["prompt"] for call in judge.complete.await_args_list]
    material = agent.discuss.await_args.kwargs["context"]["_direct_material"]
    assert all("R51 HTTP 422" in text and "fake-secret-123" not in text for text in [*prompts, str(material)])
    state["publish"].assert_awaited_once()


async def test_run_becomes_active_during_judgement_defers_without_consuming(monkeypatch):
    snap = _snapshot([_c(1, "甲", "HTTP 422，未入队")])
    snap.update(pending_ids=[1], revision="v1")
    state = _patch_runtime(monkeypatch, snaps=snap)
    monkeypatch.setattr(w, "_has_active_run", Mock(side_effect=[False, True]))
    judge = _FakeLLM('{"action":"reply","purpose":"risk"}')
    result = await w.evaluate_proactive_reply(7, comment_id=0, llm=judge, agent=_FakeAgent())
    assert result["reason"] == "active_run" and result["retry_at"] > 0
    assert not state["finish"] and len(state["release"]) == 1
    state["retry"].assert_not_awaited()


async def test_diagnosis_starting_before_publish_defers_even_if_it_finishes_immediately(monkeypatch):
    from ai.agents.AiTaskPlatform.runtime import run_registry

    snap = _snapshot([_c(1, "甲", "日志显示 HTTP 422")])
    has_active = w._has_active_run
    state = _patch_runtime(monkeypatch, snaps=snap)
    monkeypatch.setattr(w, "_has_active_run", has_active)
    other = []
    monkeypatch.setattr(run_registry, "snapshot", lambda: other)

    async def draft(**kwargs):
        other.append({"ticket_id": "7", "kind": "diagnose", "run_id": "diagnosis"})
        cid = await kwargs["context"]["_publish_proactive"]("应先核对日志中的目的地。")
        other.clear()
        return {"comment_id": cid, "reply": "应先核对日志中的目的地。"}

    llm = _FakeLLM('{"action":"reply","purpose":"correction"}')
    result = await w.evaluate_proactive_reply(7, llm=llm, agent=Mock(discuss=draft))
    assert result["reason"] == "active_run" and result["retry_at"] > 0
    assert len(state["release"]) == 1 and not state["finish"]
    state["publish"].assert_not_awaited()
    state["retry"].assert_not_awaited()


async def test_requirement_goal_and_status_reach_both_draft_and_review(monkeypatch):
    from ai.agents.AiTaskPlatform.handlers.discussion_reply import direct_proactive_reply
    from ai.agents.AiTaskPlatform.services.proactive_review import review_reply

    task = {"title": "开放接口文档", "description": "各模块已有接口统一文档入口",
            "task_type": "requirement", "status": "new"}
    discussion = [("new_human", "我也没看懂")]
    draft = "这项需求想把各模块的接口文档放到同一个入口，方便查找。"
    requests = []

    async def stream(**kwargs):
        requests.append(kwargs)
        yield draft

    await direct_proactive_reply(Mock(stream=stream), task, discussion)
    judge = AsyncMock()
    judge.complete.return_value = '{"publish":false,"value":"unsupported"}'
    await review_reply(judge, task, discussion, draft, "")
    requests.append(judge.complete.await_args.kwargs)
    for request in requests:
        data = json.loads(request["prompt"])
        assert data["task_type"] == "requirement" and data["status"] == "new"
        assert "需求目标" in request["system_prompt"] and "已上线" in request["system_prompt"]


@pytest.mark.parametrize("proactive,ok,text,late", [
    (True, True, "  ", False), (True, True, "查到新规则", True),
    (True, False, "", True), (False, True, "", True),
])
def test_empty_optional_kb_does_not_invalidate_planned_log(proactive, ok, text, late):
    from ai.agents.AiTaskPlatform.troubleshoot.investigation import Investigation

    run = Investigation("log_analysis", [], None)
    log = {"ok": True, "text": "R1624 先结束，后收到取消请求"}
    run._planned_results = {"log_analyze": log}
    run.collect({"log_analyze": log, "retrieve_kb": {"ok": ok, "text": text}}, proactive=proactive)
    assert bool(run.reply_guard().late) == late
