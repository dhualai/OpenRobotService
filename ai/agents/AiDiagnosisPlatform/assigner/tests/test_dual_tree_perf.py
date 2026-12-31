"""双树派单的性能优化：LLM 调用缓存、领域内/领域间 LLM 并行。"""

import asyncio
import json
import re
from types import SimpleNamespace

from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import run_dual_tree
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import DualTreeExperiment
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import Catalog, OrgNode, SkillLeaf
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.llm_cache import (
    LLM_CACHE,
    CachedLLM,
    LlmCallCache,
    wrap_llm,
)
from ai.agents.AiDiagnosisPlatform.assigner.schemas import EngineerProfile, TicketContext


class _CountingLlm:
    def __init__(self, reply="OK", delay=0.0, fail_times=0):
        self.reply = reply
        self.delay = delay
        self.fail_times = fail_times
        self.calls = []

    async def complete(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("boom")
        return self.reply


class TestLlmCallCache:
    def test_same_prompt_hits_cache(self):
        llm, cache = _CountingLlm("A"), LlmCallCache()

        async def go():
            return [await cache.complete(llm, "p", max_tokens=100, temperature=0.0) for _ in range(3)]

        assert asyncio.run(go()) == ["A", "A", "A"]
        assert len(llm.calls) == 1
        assert cache.stats()["hits"] == 2 and cache.stats()["misses"] == 1

    def test_different_prompt_or_max_tokens_miss(self):
        llm, cache = _CountingLlm(), LlmCallCache()

        async def go():
            await cache.complete(llm, "p1", max_tokens=100)
            await cache.complete(llm, "p2", max_tokens=100)
            await cache.complete(llm, "p1", max_tokens=200)

        asyncio.run(go())
        assert len(llm.calls) == 3

    def test_nonzero_temperature_or_disabled_bypasses(self):
        llm, cache = _CountingLlm(), LlmCallCache()

        async def go():
            await cache.complete(llm, "p", temperature=0.7)
            await cache.complete(llm, "p", temperature=0.7)
            cache.configure(enabled=False)
            await cache.complete(llm, "q", temperature=0.0)
            await cache.complete(llm, "q", temperature=0.0)

        asyncio.run(go())
        assert len(llm.calls) == 4

    def test_concurrent_identical_requests_share_one_call(self):
        llm, cache = _CountingLlm("A", delay=0.05), LlmCallCache()

        async def go():
            return await asyncio.gather(*[cache.complete(llm, "same", max_tokens=50) for _ in range(5)])

        assert asyncio.run(go()) == ["A"] * 5
        assert len(llm.calls) == 1

    def test_errors_and_empty_replies_are_not_cached(self):
        cache = LlmCallCache()
        bad = _CountingLlm("A", fail_times=1)

        async def go():
            try:
                await cache.complete(bad, "p")
            except RuntimeError:
                pass
            return await cache.complete(bad, "p")

        assert asyncio.run(go()) == "A"
        assert len(bad.calls) == 2

        empty = _CountingLlm("   ")

        async def go2():
            await cache.complete(empty, "e")
            await cache.complete(empty, "e")

        asyncio.run(go2())
        assert len(empty.calls) == 2

    def test_ttl_expiry_and_lru_eviction(self):
        llm = _CountingLlm()
        cache = LlmCallCache(ttl_seconds=0)

        async def ttl():
            await cache.complete(llm, "p")
            await cache.complete(llm, "p")

        asyncio.run(ttl())
        assert len(llm.calls) == 2

        llm2, small = _CountingLlm(), LlmCallCache(max_entries=2)

        async def lru():
            for p in ("a", "b", "c"):
                await small.complete(llm2, p)
            await small.complete(llm2, "a")  # 最早的 a 已被挤出

        asyncio.run(lru())
        assert len(llm2.calls) == 4

    def test_disk_cache_survives_new_instance(self, tmp_path):
        path = tmp_path / "llm.jsonl"
        first = LlmCallCache()
        assert first.use_disk(path) == 0
        llm = _CountingLlm("中文结果")
        asyncio.run(first.complete(llm, "提示词", max_tokens=100))
        assert len(llm.calls) == 1

        second = LlmCallCache()
        assert second.use_disk(path) == 1
        llm2 = _CountingLlm("不该被调用")
        assert asyncio.run(second.complete(llm2, "提示词", max_tokens=100)) == "中文结果"
        assert llm2.calls == []
        assert second.stats()["disk_hits"] == 1

    def test_wrap_llm_respects_config(self):
        raw = _CountingLlm()
        assert isinstance(wrap_llm(raw, {"llm_cache": True}), CachedLLM)
        assert wrap_llm(raw, {"llm_cache": False}) is raw
        wrapped = wrap_llm(raw, {"llm_cache": True})
        assert wrap_llm(wrapped, {"llm_cache": True}) is wrapped  # 不重复包装
        LLM_CACHE.configure(enabled=True)


def _eng(eid, name):
    return EngineerProfile(
        id=eid,
        name=name,
        department="智能规划研究院",
        job_level=1,
        responsibility_modules={"调度USP": {"监控": ["路径规划"]}},
        duty_text="负责日常排查",
    )


def _sample_catalog():
    return Catalog(
        leaves=[
            SkillLeaf(
                id="s1",
                product="调度统筹",
                iface="路径规划",
                name="单车路径规划",
                keywords=["路径规划"],
                anchor="",
                engineer_ids=["u1", "u2"],
                domain="调度系统",
                description="单车算路",
                path="调度统筹 / 路径规划 / 单车路径规划",
            ),
        ],
        departments=[
            OrgNode(
                id="o1",
                name="智能规划研究院",
                domain="调度系统",
                profile_text="调度",
                member_ids=["u1", "u2"],
            ),
        ],
        names={"u1": "徐浩南", "u2": "贾爽"},
        source="resp_trees",
    )


class _RouterLlm:
    """按提示词类型回复，和调用顺序无关（并行场景下队列式桩不可靠）。"""

    def __init__(self, delay=0.0):
        self.delay = delay
        self.prompts = []

    async def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if self.delay:
            await asyncio.sleep(self.delay)
        if "判断这张单落在哪一个问题领域" in prompt:
            return json.dumps(
                {
                    "domains": [
                        {"name": "调度系统", "weight": 0.9, "reason": "a"},
                        {"name": "车端软件", "weight": 0.8, "reason": "b"},
                    ]
                }
            )
        if "只给下面这些已经提名的技能节点打权重" in prompt or "请从下面本领域的技能树节点" in prompt:
            ids = re.findall(r"- id=(\S+) ", prompt)
            return json.dumps({"leaves": [{"id": ids[0], "weight": 0.9, "reason": "x"}]})
        if "只能从下面这些组织部门里选一个" in prompt:
            ids = re.findall(r"- id=(\S+) ", prompt)
            return json.dumps({"department_id": ids[0], "reason": "x"})
        if '"engineer_id"' in prompt:
            return json.dumps({"engineer_id": "u1", "confidence": 0.8, "reason": "r"})
        return "{}"


def _two_domain_catalog():
    leaves, depts = [], []
    for i, domain in enumerate(["调度系统", "车端软件"], 1):
        leaves.append(
            SkillLeaf(
                id=f"s{i}",
                product=f"产品{i}",
                iface=f"接口{i}",
                name=f"叶子{i}",
                keywords=["规划"],
                anchor="",
                engineer_ids=[f"u{i}"],
                domain=domain,
                description="d",
                path=f"产品{i} / 接口{i} / 叶子{i}",
            )
        )
        for j in (1, 2):  # 每个领域两个部门 → 必须调 choose_department
            depts.append(
                OrgNode(
                    id=f"o{i}{j}",
                    name=f"部门{i}{j}",
                    domain=domain,
                    profile_text="p",
                    member_ids=[f"u{i}"],
                )
            )
    return Catalog(leaves=leaves, departments=depts, names={"u1": "甲", "u2": "乙"}, source="resp_trees")


def _run_parallel_domains(parallel, delay=0.0):
    ticket = {"title": "规划异常", "problem_description": "路径规划卡住"}
    llm = _RouterLlm(delay=delay)
    experiment = DualTreeExperiment(
        _two_domain_catalog(),
        semantic_skill_fallback=True,
        auto_select_single_dept=True,
        parallel_domains=parallel,
    )
    return asyncio.run(experiment.run(ticket, llm))


def test_parallel_matches_serial_result_and_trace():
    serial = _run_parallel_domains(False)
    parallel = _run_parallel_domains(True)
    assert [(p.user_id, p.sides, p.nodes) for p in serial.people] == [
        (p.user_id, p.sides, p.nodes) for p in parallel.people
    ]
    assert [(e.action, e.tree, e.node_id, e.state) for e in serial.events] == [
        (e.action, e.tree, e.node_id, e.state) for e in parallel.events
    ]
    assert {p.user_id for p in parallel.people} == {"u1", "u2"}


class TestAdapterUsesLlmCache:
    def _cfg(self, **perf):
        return SimpleNamespace(dual_tree_perf=perf) if perf else None

    def test_second_run_reuses_all_llm_results(self):
        cat = _sample_catalog()
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]
        llm = _RouterLlm()
        ticket = TicketContext(
            id="t1", title="调度路径异常", problem_description="路径规划卡住", status="new"
        )

        r1 = asyncio.run(run_dual_tree(ticket, engs, llm=llm, catalog=cat))
        calls_first = len(llm.prompts)
        assert calls_first >= 3  # 判域 + 权重 + 裁决

        r2 = asyncio.run(run_dual_tree(ticket, engs, llm=llm, catalog=cat))
        assert len(llm.prompts) == calls_first  # 第二次全部命中缓存，没再打 LLM
        assert r1.engineer_id == r2.engineer_id
        assert r1.confidence_score == r2.confidence_score

    def test_cache_can_be_disabled_by_config(self):
        cat = _sample_catalog()
        engs = [_eng("u1", "徐浩南"), _eng("u2", "贾爽")]
        llm = _RouterLlm()
        ticket = TicketContext(
            id="t2", title="调度路径异常", problem_description="路径规划卡住", status="new"
        )
        cfg = self._cfg(llm_cache=False)

        asyncio.run(run_dual_tree(ticket, engs, llm=llm, catalog=cat, config=cfg))
        first = len(llm.prompts)
        asyncio.run(run_dual_tree(ticket, engs, llm=llm, catalog=cat, config=cfg))
        assert len(llm.prompts) == first * 2


class TestWarmDispatchCaches:
    def test_warm_loads_embed(self, monkeypatch):
        import ai.core as core
        from ai.agents.AiDiagnosisPlatform.assigner import warm_dispatch_caches

        calls = []

        class _Embed:
            async def embed(self, text, **kw):
                calls.append(("embed", text))
                return [0.0]

        async def fake_get_embed():
            return _Embed()

        monkeypatch.setattr(core, "get_embed_client", fake_get_embed)
        asyncio.run(warm_dispatch_caches())
        assert [c[0] for c in calls] == ["embed"]

    def test_warm_failures_are_swallowed(self, monkeypatch):
        import ai.core as core
        from ai.agents.AiDiagnosisPlatform.assigner import warm_dispatch_caches

        async def boom():
            raise RuntimeError("model missing")

        monkeypatch.setattr(core, "get_embed_client", boom)
        asyncio.run(warm_dispatch_caches())  # 不抛异常


class _QueueLlm:
    """按顺序返回预设回复，用来精确控制两步法/合并法每一次调用。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    async def complete(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else "{}"


class TestMergedJudgeWeigh:
    TICKET = {"title": "路径规划异常", "problem_description": "路径规划卡住"}
    MERGED_OK = json.dumps(
        {
            "domains": [{"name": "调度系统", "weight": 0.9, "reason": "算路"}],
            "leaves": [{"id": "s1", "weight": 0.9}],
        }
    )
    TWO_STEP_DOMAIN = json.dumps({"domains": [{"name": "调度系统", "weight": 0.9, "reason": "算路"}]})
    TWO_STEP_WEIGH = json.dumps({"leaves": [{"id": "s1", "weight": 0.9, "reason": "x"}]})

    def _exp(self, merged):
        return DualTreeExperiment(
            _sample_catalog(),
            semantic_skill_fallback=True,
            auto_select_single_dept=True,
            merge_judge_weigh=merged,
        )

    def test_merged_uses_one_call_and_matches_two_step(self):
        merged_llm = _QueueLlm([self.MERGED_OK])
        merged = asyncio.run(self._exp(True).run(dict(self.TICKET), merged_llm))
        two_llm = _QueueLlm([self.TWO_STEP_DOMAIN, self.TWO_STEP_WEIGH])
        two = asyncio.run(self._exp(False).run(dict(self.TICKET), two_llm))

        assert len(merged_llm.prompts) == 1  # 判领域 + 权重只打一次
        assert len(two_llm.prompts) == 2
        assert [(p.user_id, p.sides, p.nodes) for p in merged.people] == [
            (p.user_id, p.sides, p.nodes) for p in two.people
        ]
        assert [(e.action, e.node_id, e.state) for e in merged.events] == [
            (e.action, e.node_id, e.state) for e in two.events
        ]

    def test_small_product_catalog_scored_once_without_text_hits(self):
        llm = _QueueLlm([self.MERGED_OK])
        result = asyncio.run(self._exp(True).run({"title": "请协助定位", "project_name": "USP产品"}, llm))
        assert len(llm.prompts) == 1 and "· id=s1 " in llm.prompts[0]
        assert any("单车路径规划" in p.nodes for p in result.people)

    def test_skill_response_recovers_numeric_ids_without_trusting_unknown_nodes(self):
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import (
            _skill_response, _skill_weights, parse_llm_object,
        )

        raw = '{"leaves":[{"id":"42,"weight":0.9},{"id":"43,"weight":0.8}]}'
        assert parse_llm_object(raw) == {}
        assert _skill_weights(_skill_response(raw), [SimpleNamespace(id="42")]) == {"42": 0.9}
        assert _skill_response('{"leaves":[{"id":"42,"weight":bad}]}') == {}
        assert not _skill_weights({"leaves": 123}, [])

    def test_merged_prompt_lists_nominated_leaves_and_domains(self):
        llm = _QueueLlm([self.MERGED_OK])
        asyncio.run(self._exp(True).run(dict(self.TICKET), llm))
        prompt = llm.prompts[0]
        assert "· id=s1" in prompt and "调度系统" in prompt
        assert '"leaves"' in prompt

    def test_unparsable_merged_reply_falls_back_to_two_step(self):
        llm = _QueueLlm(["not json", self.TWO_STEP_DOMAIN, self.TWO_STEP_WEIGH])
        res = asyncio.run(self._exp(True).run(dict(self.TICKET), llm))
        assert len(llm.prompts) == 3
        assert res.people and res.people[0].user_id == "u1"

    def test_leaves_outside_nominated_are_ignored(self):
        bad = json.dumps(
            {
                "domains": [{"name": "调度系统", "weight": 0.9, "reason": "算路"}],
                "leaves": [{"id": "not-a-leaf", "weight": 1.0}],
            }
        )
        llm = _QueueLlm([bad, json.dumps({"leaves": [{"id": "s1", "weight": 0.7}]})])
        res = asyncio.run(self._exp(True).run(dict(self.TICKET), llm))
        # 名单外的 id 不算权重 → 关键词提名的 s1 没有权重 → 走原有的语义补漏（第二次调用）
        assert len(llm.prompts) == 2
        assert "请从下面本领域的技能树节点" in llm.prompts[1]
        assert all(p.user_id in {"u1", "u2"} for p in res.people)

    def test_adapter_reads_merge_flag_from_perf_config(self):
        from ai.agents.AiDiagnosisPlatform.assigner.dual_tree import adapter
        from ai.agents.AiDiagnosisPlatform.assigner.settings import DUAL_TREE_PERF_DEFAULTS

        assert DUAL_TREE_PERF_DEFAULTS["merge_judge_weigh"] is True
        cfg = SimpleNamespace(dual_tree_perf={"merge_judge_weigh": False})
        assert adapter._perf_params(cfg)["merge_judge_weigh"] is False  # 配置可关回两步法
