"""多轮会话换话题后，检索不能用残留的旧 original_query 污染本轮检索。

回归：用户先问「iNACS 充电桩怎么设置对外通信」，同一会话继续问「适配层日志怎么看」。
旧逻辑把 state.original_query（上一轮问题）作为「原话捞回」并入候选池，
重排后旧话题充电桩文档占满 prompt，模型回答「知识库没有适配层日志内容」。
"""

from types import SimpleNamespace

import pytest

from ai.agents.AiDiagnosisPlatform.pipeline import AgentState, AiDiagnosisPlatform
from ai.core.memory import SessionMemory
from ai.tests.fakes import FakeMemoryManager


class _Retriever:
    def __init__(self):
        self.cheduan_calls = []

    @staticmethod
    def _extract_error_codes(query: str):
        return []

    async def retrieve_domain_dual(self, query, domain, top_k=8, query_filter=None):
        return [], []

    async def retrieve_cheduan(self, query, top_k=3):
        self.cheduan_calls.append(query)
        return []

    async def _rerank_results(self, query, candidates, top_k=6):
        return list(candidates)[:top_k]


def _result(rid, title, content, score=0.7):
    return SimpleNamespace(
        id=rid,
        title=title,
        content=content,
        domain="team",
        sub_domain="USP/faq",
        vector_score=score,
        sparse_score=0.0,
        score=score,
        source_file="USP/faq/faq.md",
    )


def _platform(mem, calls, answers):
    p = AiDiagnosisPlatform()
    p._memory_manager = FakeMemoryManager(mem)
    p._retriever = _Retriever()

    async def fake_three_way(query, domains=None):
        calls.append(query)
        return answers.get(query, [])

    async def fake_rewrite(query, context_turns=None):
        return ""

    async def fake_vm(session_id):
        return None, None

    async def fake_version(result, state, session_id, context_turns=None, query=""):
        return result

    p._three_way_retrieve = fake_three_way
    p._rewrite_query = fake_rewrite
    p._vehicle_mode_domains = fake_vm
    p._with_version_reference = fake_version
    return p


@pytest.mark.asyncio
async def test_stale_original_query_not_used_for_new_topic():
    old_q = "iNACS的充电桩怎么设置对外通信"
    new_q = "适配层日志怎么看"
    calls = []
    mem = SessionMemory(session_id="s-new-topic")
    p = _platform(
        mem,
        calls,
        {
            new_q: [_result("new-1", "适配层日志在哪里看", "适配层日志查看方法：实时日志管理")],
            old_q: [_result("old-1", "充电桩IP栏为空", "旧话题内容不应进入本轮资料")],
        },
    )
    state = AgentState(session_id="s-new-topic", original_query=old_q)

    out = await p._retrieve_inner(
        "s-new-topic", state, context_turns=[], query_override=new_q, current_query=new_q
    )

    assert new_q in calls
    assert old_q not in calls
    assert "适配层日志查看方法" in out
    assert "旧话题内容不应进入本轮资料" not in out


@pytest.mark.asyncio
async def test_orig_query_fallback_uses_current_query_not_stale_state():
    """规划器改写了 search_kb query 时，原话捞回也必须用本轮用户原话，不是旧 original_query。"""
    old_q = "iNACS的充电桩怎么设置对外通信"
    current_q = "适配层日志怎么看"
    planned_q = "适配层日志查看方法"
    calls = []
    mem = SessionMemory(session_id="s-new-topic-2")
    p = _platform(
        mem,
        calls,
        {
            planned_q: [_result("plan-1", "日志获取", "实时日志管理入口")],
            current_q: [_result("orig-1", "适配层日志在哪里看", "command.log / state.log")],
            old_q: [_result("old-1", "旧充电桩", "旧话题内容不应进入本轮资料")],
        },
    )
    state = AgentState(session_id="s-new-topic-2", original_query=old_q)

    out = await p._retrieve_inner(
        "s-new-topic-2", state, context_turns=[], query_override=planned_q, current_query=current_q
    )

    assert planned_q in calls
    assert current_q in calls
    assert old_q not in calls
    assert "command.log / state.log" in out
    assert "旧话题内容不应进入本轮资料" not in out


@pytest.mark.asyncio
async def test_legacy_callers_without_current_query_still_use_original_query():
    q = "旧调用方兼容"
    calls = []
    mem = SessionMemory(session_id="s-legacy")
    p = _platform(
        mem,
        calls,
        {
            q: [_result("legacy-1", "兼容", "旧调用方仍可用")],
        },
    )
    state = AgentState(session_id="s-legacy", original_query=q)
    out = await p._retrieve_inner("s-legacy", state, context_turns=[])
    assert q in calls
    assert "旧调用方仍可用" in out
