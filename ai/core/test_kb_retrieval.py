"""ai/core/kb_retrieval.py 单测（纯逻辑 + 假检索器，不连 Qdrant、不调 LLM）。

锁住的是「与诊断侧 _retrieve_inner 同口径」的几条规则，以及 task 侧此前缺失的两处：
  - company 域默认排除 vehicle_only（车型专有库不得串进别的车型工单）
  - 同节 cap 按二级标题分组（11-30 生产事故：整篇文档被当成同一节）
"""

import asyncio

import pytest

from ai.core import kb_retrieval as kb
from ai.core.retrieval import RetrievalResult, RetrievalService


def R(id, title="", domain="team", sub="USP/manual", src="a.md",
      dense=0.0, sparse=0.0, content="正文"):
    return RetrievalResult(
        id=id, score=dense or sparse, title=title, content=content,
        vector_score=dense, sparse_score=sparse,
        sub_domain=sub, domain=domain, source_file=src,
    )


# ── sec_key ────────────────────────────────────────────────

class TestSecKey:
    def test_h1_with_middle_dot_is_not_the_section(self):
        """ORS 文档 H1 自带「 · 」：不能按它切出整篇同一节（11-30 事故）。"""
        a = R("1", "摇人吧 · 产品功能文档（知识库版） / 4.5 工单类型 / 表格")
        b = R("2", "摇人吧 · 产品功能文档（知识库版） / 2.1 总览 / 说明")
        assert kb.sec_key(a) != kb.sec_key(b)
        assert kb.sec_key(a)[1] == "4.5 工单类型"

    def test_same_section_different_subitems_share_key(self):
        a = R("1", "手册 / 2.1 机器人上线 > 2.1.1 准备 / 步骤")
        b = R("2", "手册 / 2.1 机器人上线 > 2.1.2 配置 / 步骤")
        assert kb.sec_key(a) == kb.sec_key(b)

    def test_faq_leading_slash_takes_topic(self):
        r = R("1", " / 充电桩 / 无法充电怎么办")
        assert kb.sec_key(r)[1] == "充电桩"

    def test_two_segment_title_keeps_legacy_rule(self):
        assert kb.sec_key(R("1", "1.8 部署USP > 首次安装"))[1] == "1.8 部署USP"
        assert kb.sec_key(R("2", "错误码文档 / 1152"))[1] == "错误码文档"

    def test_key_includes_source_file(self):
        a = R("1", "x / 同名节 / y", src="a.md")
        b = R("2", "x / 同名节 / y", src="b.md")
        assert kb.sec_key(a) != kb.sec_key(b)


# ── pick_final ─────────────────────────────────────────────

class TestPickFinal:
    def test_section_cap_is_two(self):
        ranked = [R(str(i), "H1 / 同一节 / 小节%d" % i) for i in range(5)]
        final, tags, capped = kb.pick_final([], ranked, 6)
        assert [r.id for r in final] == ["0", "1"]
        assert len(capped) == 3

    def test_cap_frees_slot_for_other_sections(self):
        ranked = [R("a1", "H1 / A / 1"), R("a2", "H1 / A / 2"), R("a3", "H1 / A / 3"),
                  R("b1", "H1 / B / 1")]
        final, _, _ = kb.pick_final([], ranked, 3)
        assert [r.id for r in final] == ["a1", "a2", "b1"]

    def test_exact_codes_first_and_not_capped(self):
        exact = [R("c1", "错误码 / 1152", sub="vehicle_errors"),
                 R("c2", "错误码 / 1153", sub="vehicle_errors"),
                 R("c3", "错误码 / 1154", sub="vehicle_errors")]
        ranked = [R("r1", "H1 / A / 1")]
        final, tags, _ = kb.pick_final(exact, ranked, 6)
        assert [r.id for r in final] == ["c1", "c2", "c3", "r1"]
        assert tags == ["码", "码", "码", "精"]

    def test_respects_top_k(self):
        ranked = [R(str(i), f"H1 / S{i} / x") for i in range(10)]
        final, tags, _ = kb.pick_final([], ranked, 4)
        assert len(final) == len(tags) == 4

    def test_dedup_against_exact(self):
        dup = R("same", "错误码 / 1152", sub="vehicle_errors")
        final, _, _ = kb.pick_final([dup], [dup, R("x", "H1 / A / 1")], 6)
        assert [r.id for r in final] == ["same", "x"]


# ── 精排候选池 ─────────────────────────────────────────────

def test_rerank_pool_keeps_one_per_domain_floor():
    """team 域正确章节在合并稠密排序里排第 6：靠域保底也必须进精排池（0904 实锤）。"""
    other = [R(f"c{i}", f"H / S{i} / x", domain="company", dense=0.9 - i * 0.01)
             for i in range(5)]
    team_hit = R("t", "H / 自研车上线 / x", domain="team", dense=0.614)
    pool = kb.build_rerank_pool(other + [team_hit])
    assert "t" in [r.id for r in pool]


def test_rerank_pool_includes_sparse_and_dedups():
    both = R("x", "H / A / 1", dense=0.8, sparse=2.0)
    sp = R("s", "H / B / 1", sparse=1.5)
    pool = kb.build_rerank_pool([both, sp])
    ids = [r.id for r in pool]
    assert ids.count("x") == 1 and "s" in ids


# ── 域配置 / vehicle_only 隔离 ────────────────────────────

class TestNormalizeDomains:
    def test_default_company_excludes_vehicle_only(self):
        q = {d: (k, f) for d, k, f in kb.normalize_domains(None)}
        assert set(q) == {"team", "company", "industry"}
        assert q["team"][1] is None and q["industry"][1] is None
        flt = q["company"][1]
        assert flt is not None
        assert flt.must_not[0].key == "vehicle_only"

    def test_domain_names_get_default_quota(self):
        q = kb.normalize_domains(("team",))
        assert q == [("team", 5, None)]

    def test_explicit_triple_is_kept_verbatim(self):
        sentinel = object()
        q = kb.normalize_domains([("company", 8, sentinel)])
        assert q == [("company", 8, sentinel)]


# ── 假检索器 ───────────────────────────────────────────────

class FakeRetriever:
    """按 (query, domain) 给结果；记录每次调用收到的 filter。"""

    _dom_timeout = 0.2

    def __init__(self, table=None, cheduan=None):
        self.table = table or {}
        self.cheduan = cheduan or []
        self.calls = []

    _extract_error_codes = staticmethod(RetrievalService._extract_error_codes)

    async def retrieve_domain_dual(self, query, domain, top_k=8, query_filter=None):
        self.calls.append((query, domain, query_filter))
        dense, sparse = self.table.get((query, domain), ([], []))
        # 返回新对象，避免测试间共享状态
        return [r for r in dense], [r for r in sparse]

    async def retrieve_cheduan(self, query, top_k=3):
        return list(self.cheduan)

    async def _rerank_results(self, query, results, top_k):
        return list(results)[:top_k]


class TestThreeWay:
    async def test_company_query_carries_vehicle_only_filter(self):
        fr = FakeRetriever()
        await kb.three_way_retrieve(fr, "q")
        by_domain = {d: f for _, d, f in fr.calls}
        assert by_domain["company"] is not None
        assert by_domain["team"] is None and by_domain["industry"] is None

    async def test_marks_domain_on_results(self):
        r = R("1", domain="", dense=0.7)
        fr = FakeRetriever({("q", "team"): ([r], [])})
        out = await kb.three_way_retrieve(fr, "q")
        assert out[0].domain == "team"

    async def test_dedups_across_domains(self):
        a = R("same", dense=0.7)
        fr = FakeRetriever({("q", "team"): ([a], []), ("q", "company"): ([a], [])})
        out = await kb.three_way_retrieve(fr, "q")
        assert [r.id for r in out] == ["same"]

    async def test_one_domain_failing_does_not_drop_others(self):
        ok = R("ok", dense=0.7)

        class Boom(FakeRetriever):
            async def retrieve_domain_dual(self, query, domain, **kw):
                if domain == "company":
                    raise RuntimeError("qdrant down")
                return await super().retrieve_domain_dual(query, domain, **kw)

        fr = Boom({("q", "team"): ([ok], [])})
        out = await kb.three_way_retrieve(fr, "q")
        assert [r.id for r in out] == ["ok"]

    async def test_cold_start_timeout_retries_once(self):
        r = R("1", dense=0.7)
        n = {"team": 0}

        class Slow(FakeRetriever):
            async def retrieve_domain_dual(self, query, domain, **kw):
                if domain == "team":
                    n["team"] += 1
                    if n["team"] == 1:
                        await asyncio.sleep(1)  # 首次超时
                    return [r], []
                return [], []

        out = await kb.three_way_retrieve(Slow(), "q", attempt_timeout=0.05)
        assert n["team"] == 2 and [x.id for x in out] == ["1"]

    async def test_timeout_after_retry_gives_empty_not_error(self):
        class Dead(FakeRetriever):
            async def retrieve_domain_dual(self, query, domain, **kw):
                await asyncio.sleep(1)

        out = await kb.three_way_retrieve(Dead(), "q", attempt_timeout=0.02)
        assert out == []


# ── 改写词 ─────────────────────────────────────────────────

class FakeLLM:
    def __init__(self, out=None, exc=None):
        self.out, self.exc, self.prompts = out, exc, []

    async def complete(self, prompt, **kw):
        self.prompts.append(prompt)
        if self.exc:
            raise self.exc
        return self.out


class TestRewrite:
    async def test_returns_rewritten(self):
        assert await kb.rewrite_query("咋调转弯速度", llm=FakeLLM("调整转弯速度配置")) == "调整转弯速度配置"

    async def test_strips_quotes(self):
        assert await kb.rewrite_query("x", llm=FakeLLM("「调整转弯速度」")) == "调整转弯速度"

    @pytest.mark.parametrize("out", ["", "  ", "原句", "字" * 51])
    async def test_unchanged_or_bad_returns_empty(self, out):
        assert await kb.rewrite_query("原句", llm=FakeLLM(out)) == ""

    async def test_failure_returns_empty(self):
        assert await kb.rewrite_query("x", llm=FakeLLM(exc=RuntimeError("boom"))) == ""

    async def test_context_turns_enter_prompt(self):
        llm = FakeLLM("RXX上线下一步")
        await kb.rewrite_query("然后呢", [
            {"role": "user", "content": "RXX怎么上线"},
            {"role": "assistant", "content": "先连接调度"},
        ], llm=llm)
        assert "用户：RXX怎么上线" in llm.prompts[0] and "助手：先连接调度" in llm.prompts[0]


# ── 入口 ───────────────────────────────────────────────────

class TestRetrieve:
    async def test_empty_query(self):
        res = await kb.retrieve(FakeRetriever(), "  ", rewrite=False)
        assert res.empty and res.text == kb.NO_HIT_TEXT

    async def test_no_hits_returns_no_hit_text(self):
        res = await kb.retrieve(FakeRetriever(), "完全没有的东西", rewrite=False)
        assert res.empty and res.text == kb.NO_HIT_TEXT

    async def test_formats_with_label_and_title(self):
        r = R("1", "手册 / 2.1 上线 / 步骤", sub="USP/manual", dense=0.8, content="第一步连线")
        fr = FakeRetriever({("q", "team"): ([r], [])})
        res = await kb.retrieve(fr, "q", rewrite=False)
        assert "📖 手册 1（手册 / 2.1 上线 / 步骤）：" in res.text
        assert "第一步连线" in res.text and res.count == 1

    async def test_chunk_truncated_at_1500_not_800(self):
        r = R("1", "H / A / x", dense=0.8, content="字" * 3000)
        fr = FakeRetriever({("q", "team"): ([r], [])})
        res = await kb.retrieve(fr, "q", rewrite=False)
        assert "字" * 1500 in res.text and "字" * 1501 not in res.text

    async def test_rewrite_results_are_unioned_with_original(self):
        orig = R("o", "H / A / x", dense=0.8)
        found_by_rw = R("w", "H / B / x", dense=0.7)
        fr = FakeRetriever({
            ("可以调整吗", "team"): ([orig], []),
            ("怎么调整转弯速度", "team"): ([found_by_rw], []),
        })
        res = await kb.retrieve(fr, "可以调整吗", llm=FakeLLM("怎么调整转弯速度"))
        assert res.rewritten == "怎么调整转弯速度"
        assert res.count == 2

    async def test_rewrite_off_never_calls_llm(self):
        llm = FakeLLM("不该被调用")
        res = await kb.retrieve(FakeRetriever(), "q", rewrite=False, llm=llm)
        assert llm.prompts == [] and res.rewritten == ""

    async def test_rewrite_failure_still_returns_original_hits(self):
        r = R("1", "H / A / x", dense=0.8)
        fr = FakeRetriever({("q", "team"): ([r], [])})
        res = await kb.retrieve(fr, "q", llm=FakeLLM(exc=RuntimeError("down")))
        assert res.count == 1 and res.rewritten == ""

    async def test_error_code_without_exact_hit_adds_hint_and_not_denial(self):
        r = R("1", "H / A / x", dense=0.8)
        fr = FakeRetriever({("型号XQ1152有问题1152", "team"): ([r], [])})
        res = await kb.retrieve(fr, "型号XQ1152有问题1152", rewrite=False)
        assert "[1152]" in res.text and "不要告知用户" in res.text
        assert res.count == 1  # 提示不算 chunk

    async def test_error_code_exact_hit_comes_first_without_hint(self):
        exact = R("e", "错误码 / 1152", sub="vehicle_errors", domain="company",
                  content="1152：急停")
        other = R("o", "H / A / x", dense=0.8)
        fr = FakeRetriever({("错误码1152", "team"): ([other], [])}, cheduan=[exact])
        res = await kb.retrieve(fr, "错误码1152", rewrite=False)
        assert res.text.index("急停") < res.text.index("正文")
        assert "提示：从查询中提取的数字" not in res.text

    async def test_section_cap_applies_end_to_end(self):
        # 稠密 top4 全是同一节；另一节只被稀疏路命中，靠稀疏保送进池
        dense = [R(str(i), f"H / 同一节 / {i}", dense=0.9 - i * 0.01) for i in range(5)]
        sparse = [R("other", "H / 另一节 / 1", sparse=1.5)]
        fr = FakeRetriever({("q", "team"): (dense, sparse)})
        res = await kb.retrieve(fr, "q", rewrite=False)
        assert res.count == 3 and len(res.capped) == 2
        assert "另一节" in res.text


# ── RetrievalService.retrieve_ai_kb 对外签名 ───────────────

class TestRetrieveAiKbWrapper:
    async def test_returns_text_and_passes_args(self, monkeypatch):
        seen = {}

        async def fake(retriever, query, **kw):
            seen.update(kw, query=query)
            return kb.KbResult(text="OUT", count=1)

        monkeypatch.setattr(kb, "retrieve", fake)
        monkeypatch.delenv("TASK_KB_QUERY_REWRITE", raising=False)
        out = await RetrievalService.retrieve_ai_kb(object(), "怎么上线", top_k=4)
        assert out == "OUT"
        assert seen["query"] == "怎么上线" and seen["top_k"] == 4 and seen["rewrite"] is True

    async def test_env_switch_turns_rewrite_off(self, monkeypatch):
        seen = {}

        async def fake(retriever, query, **kw):
            seen.update(kw)
            return kb.KbResult(text="OUT")

        monkeypatch.setattr(kb, "retrieve", fake)
        monkeypatch.setenv("TASK_KB_QUERY_REWRITE", "0")
        await RetrievalService.retrieve_ai_kb(object(), "q")
        assert seen["rewrite"] is False
