"""LogSubAgent 的 pull 动作（WP7）：推理中途按需现场只读拉一小段窗口。

不连真实 SSH / LLM：pull 用 monkeypatch 替换 _pull_live，LLM 用脚本化回复。
"""
import asyncio
from pathlib import Path

from ai.agents.AiTaskPlatform.log_analyzer import sub_agent as S
from ai.agents.AiTaskPlatform.log_analyzer.test_log_context import _ScriptedLLM


def test_pull_window_is_clamped_to_30_minutes_and_keeps_seconds():
    win = S._pull_window_from_cmd({"time_start": "2026-12-04 09:00:00", "time_end": "2026-12-04 10:00:00"})
    assert win == ("2026-12-04 09:30:00", "2026-12-04 10:00:00")
    assert S._pull_window_from_cmd({"time_start": "2026-12-04 09:20:15", "time_end": "2026-12-04 09:20:45"}) == (
        "2026-12-04 09:20:15", "2026-12-04 09:20:45")


def test_pull_window_swaps_reversed_and_rejects_unparseable():
    assert S._pull_window_from_cmd({"time_start": "2026-12-04 09:20", "time_end": "2026-12-04 09:10"}) == (
        "2026-12-04 09:10:00", "2026-12-04 09:20:00")
    assert S._pull_window_from_cmd({"time_start": "昨天下午", "time_end": ""}) is None


def test_pull_window_converts_utc_to_cst():
    # 库里的 UTC 时间带后缀：按 CST 窗口拉，不能偏 8 小时
    win = S._pull_window_from_cmd({"time_start": "2026-12-04 01:20:00 UTC", "time_end": "2026-12-04 01:25:00 UTC"})
    assert win == ("2026-12-04 09:20:00", "2026-12-04 09:25:00")


def test_observation_is_redacted_and_budgeted():
    res = {"ok": True, "sources": {"algo": {"count": 3, "entries": [
        "2026-12-04 09:20:00 login password=abc123 robot=XQE-3",
        "x" * 400,
        "y" * 400,
    ]}}}
    text = S._render_pull_observation(res, budget=500)
    assert "abc123" not in text and "password=***" in text
    assert "[algo] 命中 3 条" in text
    assert "观察预算已满" in text  # 第三行超预算，明确写出没展示


def test_observation_failure_and_zero_hit_wording():
    assert "现场拉取失败" in S._render_pull_observation({"ok": False, "error": "ssh down"})
    zero = S._render_pull_observation({"ok": True, "sources": {"algo": {"count": 0, "entries": []}}})
    assert "0 命中" in zero and "不代表没发生" in zero


def _log(tmp_path: Path) -> str:
    log = tmp_path / "robot.log"
    log.write_text("2026-12-04 09:20:00 INFO XQE-3 idle\n", encoding="utf-8")
    return str(log)


def test_pull_action_fetches_once_and_feeds_observation_back(tmp_path, monkeypatch):
    calls = []

    async def fake_pull(env_id, start, end, *, robot, task, keyword):
        calls.append((env_id, start, end, robot, task, keyword))
        return {"ok": True, "sources": {"base.mqtt": {"count": 1, "entries": [
            "2026-12-04 09:20:03 [robot/2.0/EP/XQE-3/state] password=zzz"]}}}

    monkeypatch.setattr(S, "_pull_live", fake_pull)
    llm = _ScriptedLLM([
        '{"action":"anchor","phenomenon":"状态断了","time_start":"2026-12-04 09:20","robot":"XQE-3"}',
        '{"action":"pull","analysis":"缺环:本地没有 mqtt","time_start":"2026-12-04 09:19:00","time_end":"2026-12-04 09:21:00","robot":"XQE-3","keyword":"state"}',
        '{"action":"conclude","conclusion":"mqtt 在 09:20:03 仍有 state 上报","confidence":0.6,"evidence_lines":[]}',
    ])
    agent = S.LogSubAgent(_log(tmp_path), source_name="robot.log")
    agent._llm = llm
    result = asyncio.run(agent.analyze({"title": "t", "description": "d"}, user_question="XQE-3 心跳还在吗", pull_env_id=7))

    assert calls == [(7, "2026-12-04 09:19:00", "2026-12-04 09:21:00", "XQE-3", "", "state")]
    joined = "\n".join(llm.user_turns)
    assert "现场拉取结果" in joined and "时间为现场容器本地时间 CST" in joined
    assert "zzz" not in joined and "password=***" in joined
    assert "mqtt 在 09:20:03" in result.conclusion
    assert result.evidence == [{
        "ref": "P2-1", "source": "base.mqtt", "round": 2,
        "window": ("2026-12-04 09:19:00", "2026-12-04 09:21:00"),
        "summary": "2026-12-04 09:20:03 [robot/2.0/EP/XQE-3/state] password=***",
    }]
    assert "P2-1 [base.mqtt]" in result.to_prompt_text()


def test_citations_can_select_local_lines_and_remote_evidence():
    result = S.LogAnalysisResult()
    local = {"line": 13, "summary": "release"}
    remote = {"ref": "P2-1", "source": "algo:TMS", "summary": "planning stopped"}
    result.evidence = [local, remote, {"ref": "P2-2", "source": "algo:TMS", "summary": "unrelated"}]
    S._filter_evidence_by_citation(result, ["L0013: release", "P2-1: planning stopped"])
    assert result.evidence == [local, remote]


def test_pull_disabled_without_env_is_told_plainly(tmp_path, monkeypatch):
    async def must_not_run(*a, **k):
        raise AssertionError("没有环境时不应发起拉取")

    monkeypatch.setattr(S, "_pull_live", must_not_run)
    llm = _ScriptedLLM([
        '{"action":"pull","time_start":"2026-12-04 09:19","time_end":"2026-12-04 09:21"}',
        '{"action":"conclude","conclusion":"无现场环境，只能用本地","confidence":0.2,"evidence_lines":[]}',
    ])
    agent = S.LogSubAgent(_log(tmp_path), source_name="robot.log")
    agent._llm = llm
    asyncio.run(agent.analyze({"title": "t", "description": "d"}, user_question="q"))
    assert any("pull 不可用" in t for t in llm.user_turns)


def test_pull_limit_is_enforced(tmp_path, monkeypatch):
    calls = []

    async def fake_pull(env_id, start, end, **kw):
        calls.append(1)
        return {"ok": True, "sources": {}}

    monkeypatch.setattr(S, "_pull_live", fake_pull)
    pull = '{"action":"pull","time_start":"2026-12-04 09:19","time_end":"2026-12-04 09:21"}'
    llm = _ScriptedLLM([pull, pull, pull,
                        '{"action":"conclude","conclusion":"结束","confidence":0.1,"evidence_lines":[]}'])
    agent = S.LogSubAgent(_log(tmp_path), source_name="robot.log")
    agent._llm = llm
    asyncio.run(agent.analyze({"title": "t", "description": "d"}, user_question="q", pull_env_id=7))
    assert len(calls) == S.PULL_LIMIT
    assert any("现场拉取已用满" in t for t in llm.user_turns)


def test_pull_failure_is_an_observation_not_a_crash(tmp_path, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("ssh reset")

    monkeypatch.setattr(S, "_pull_live", boom)
    llm = _ScriptedLLM([
        '{"action":"pull","time_start":"2026-12-04 09:19","time_end":"2026-12-04 09:21"}',
        '{"action":"conclude","conclusion":"拉取失败但已结束","confidence":0.1,"evidence_lines":[]}',
    ])
    agent = S.LogSubAgent(_log(tmp_path), source_name="robot.log")
    agent._llm = llm
    result = asyncio.run(agent.analyze({"title": "t", "description": "d"}, user_question="q", pull_env_id=7))
    assert any("现场拉取失败" in t and "ssh reset" in t for t in llm.user_turns)
    assert "拉取失败但已结束" in result.conclusion


def test_parser_accepts_pull_action():
    cmd = S._parse_llm_command('{"action":"pull","time_start":"2026-12-04 09:19","time_end":"2026-12-04 09:21"}')
    assert cmd["action"] == "pull"
