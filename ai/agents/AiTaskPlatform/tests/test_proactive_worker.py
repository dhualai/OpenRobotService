"""主动介入 Worker：闸门、JSON 判断解析、发布前复检与 discuss 接线。

不连库、不调真 LLM：DB / claim / finish 全部 monkeypatch，LLM 和 agent 用替身。
"""

import asyncio
import inspect
import json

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
        (_snapshot([_c(1, "张三", "车停了")], metadata={"ai_summary": ""}), "no_ai_summary"),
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
        "no_summary",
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
        ('{"action":"reply","reason":"补充排查方向","query":"检查库位配置"}', "reply"),
        ('```json\n{"action":"investigate","reason":"需要看日志","query":"查日志"}\n```', "investigate"),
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
    state = {"finish": [], "release": [], "claims": []}
    if not isinstance(snaps, list):
        snaps = [snaps]
    calls = {"n": 0}

    def _load(tid):
        idx = min(calls["n"], len(snaps) - 1)
        calls["n"] += 1
        return snaps[idx]

    def _claim(tid, *, expected_checked, token):
        state["claims"].append((tid, expected_checked, token))
        return claim

    def _finish(tid, token, **kwargs):
        state["finish"].append({"task_id": tid, "token": token, **kwargs})
        return True

    def _release(tid, token):
        state["release"].append((tid, token))
        return True

    monkeypatch.setattr(w, "proactive_reply_enabled", lambda: True)
    monkeypatch.setattr(w, "proactive_reply_cooldown_minutes", lambda: 30)
    monkeypatch.setattr(w, "proactive_reply_max_per_day", lambda: 3)
    monkeypatch.setattr(w, "_load_snapshot", _load)
    monkeypatch.setattr(w, "_claim_task", _claim)
    monkeypatch.setattr(w, "_finish_task", _finish)
    monkeypatch.setattr(w, "_release_claim", _release)
    monkeypatch.setattr(w, "_checkpoint_skip", lambda *a, **k: True)
    monkeypatch.setattr(w, "_has_active_run", lambda tid: active_run)
    return state


def test_evaluate_replies_proactively_and_checkpoints(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM(
        json.dumps(
            {
                "action": "investigate",
                "reason": "可以补充库位参数排查",
                "query": "检查库位参数配置",
            },
            ensure_ascii=False,
        )
    )
    agent = _FakeAgent(comment_id=88)

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is False and res["comment_id"] == 88
    assert agent.calls[0]["trigger"] == "proactive"
    assert agent.calls[0]["query"] == "检查库位参数配置"
    assert state["finish"][0]["replied"] is True
    assert state["finish"][0]["reply_comment_id"] == 88
    assert state["finish"][0]["advance_to"] == 88
    assert state["finish"][0]["action"] == "investigate"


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


def test_evaluate_llm_error_releases_claim_and_does_not_advance(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM(error=RuntimeError("llm down"))

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=_FakeAgent(), now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "llm_error"
    assert len(state["release"]) == 1
    assert state["finish"] == []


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
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"看看配置"}')
    agent = _FakeAgent()

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "explicit_mention"
    assert agent.calls == []
    assert state["finish"][0]["reason"] == "explicit_mention"


def test_evaluate_active_run_skips(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap, active_run=True)
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"看看配置"}')
    agent = _FakeAgent()

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "active_run"
    assert agent.calls == []
    assert state["finish"][0].get("replied") is not True


def test_evaluate_no_comment_published_releases_claim(monkeypatch):
    snap = _snapshot([_c(1, "张三", "车在二楼不走了")])
    state = _patch_runtime(monkeypatch, snaps=snap)
    llm = _FakeLLM('{"action":"reply","reason":"补充","query":"看看配置"}')
    agent = _FakeAgent(comment_id=None)

    res = asyncio.run(w.evaluate_proactive_reply(7, llm=llm, agent=agent, now_ts=1_700_000_000))

    assert res["skipped"] is True and res["reason"] == "no_comment_published"
    assert len(state["release"]) == 1
    assert state["finish"] == []


def test_summarize_enqueues_proactive_after_summary(monkeypatch):
    import ai.config as cfg
    from ai.agents.AiTaskPlatform.handlers import summarize_flow as sf
    from ai.agents.AiTaskPlatform.services import proactive_worker as pw

    calls = []

    async def _enqueue(tid):
        calls.append(tid)
        return True

    monkeypatch.setattr(cfg, "proactive_reply_enabled", lambda: True)
    monkeypatch.setattr(pw, "enqueue_proactive_review", _enqueue)
    assert asyncio.run(sf.enqueue_proactive_after_summary("7")) is True
    assert calls == ["7"]

    monkeypatch.setattr(cfg, "proactive_reply_enabled", lambda: False)
    assert asyncio.run(sf.enqueue_proactive_after_summary("8")) is False


def test_discuss_flow_accepts_trigger_and_returns_comment_id():
    from ai.agents.AiTaskPlatform.handlers.discuss_flow import DiscussFlow

    src = inspect.getsource(DiscussFlow.discuss)
    impl = inspect.getsource(DiscussFlow._discuss_impl)
    assert 'trigger: str = "mention"' in src
    assert "trigger=trigger" in src
    assert 'trigger: str = "mention"' in impl
    assert 'trigger=trigger or "mention"' in impl
    assert '"comment_id": comment_id' in impl
