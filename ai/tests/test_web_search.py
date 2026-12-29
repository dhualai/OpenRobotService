"""联网搜索 provider（1204）：mock/博查解析、格式化、缓存与灰度开关。"""

import asyncio

from ai.core import web_search as ws


def _run(coro):
    return asyncio.run(coro)


def setup_function():
    ws.clear_web_search_cache()


def test_enabled_flag(monkeypatch):
    monkeypatch.delenv("AI_WEB_SEARCH_ENABLED", raising=False)
    assert ws.web_search_enabled() is False
    monkeypatch.setenv("AI_WEB_SEARCH_ENABLED", "1")
    assert ws.web_search_enabled() is True
    monkeypatch.setenv("AI_WEB_SEARCH_ENABLED", "off")
    assert ws.web_search_enabled() is False


def test_provider_selection(monkeypatch):
    monkeypatch.delenv("WEB_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("BOCHA_API_KEY", raising=False)
    assert ws._provider() == "mock"
    monkeypatch.setenv("BOCHA_API_KEY", "k")
    assert ws._provider() == "bocha"
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "mock")
    assert ws._provider() == "mock"


def test_mock_results_and_format(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "mock")
    results = _run(ws.search_web("电梯怎么对接"))
    assert results and results[0]["url"].startswith("https://example.com")
    text = ws.format_web_results(results)
    assert "网络搜索结果" in text
    assert "example.com" in text
    assert "电梯怎么对接" in text


def test_bocha_parse_and_strip_html(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("BOCHA_API_KEY", "test-key")

    class FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "data": {
                    "webPages": {
                        "value": [
                            {
                                "name": "<b>标题一</b>",
                                "url": "https://a.com/x",
                                "summary": "摘要 <em>带标签</em>",
                                "siteName": "a.com",
                                "datePublished": "2026-12-01",
                            },
                            {"name": "无链接条目", "summary": "应被过滤"},
                        ]
                    }
                }
            }

    class FakeClient:
        def __init__(self, *a, **k):
            self.last = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            self.last = (url, json, headers)
            return FakeResp()

    monkeypatch.setattr(ws.httpx, "AsyncClient", FakeClient)
    results = _run(ws.search_web("q"))
    assert len(results) == 1
    assert results[0]["title"] == "标题一"
    assert results[0]["snippet"] == "摘要 带标签"
    assert results[0]["url"] == "https://a.com/x"


def test_bocha_failure_returns_empty(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("BOCHA_API_KEY", "test-key")

    class BoomClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            raise RuntimeError("network down")

    monkeypatch.setattr(ws.httpx, "AsyncClient", BoomClient)
    assert _run(ws.search_web("q")) == []


def test_cache_hits(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "mock")
    calls = {"n": 0}
    orig = ws._mock_results

    def counting(query, count):
        calls["n"] += 1
        return orig(query, count)

    monkeypatch.setattr(ws, "_mock_results", counting)
    _run(ws.search_web("同一个问题"))
    _run(ws.search_web("同一个问题"))
    assert calls["n"] == 1


def test_empty_query():
    assert _run(ws.search_web("   ")) == []


def test_filter_drops_noisy_product_results():
    results = [
        {
            "title": "UPS 不间断电源",
            "url": "https://ups.example/a",
            "snippet": "UPS 电源 充电",
            "site": "ups.example",
        },
        {
            "title": "USPEX Release notes",
            "url": "https://uspex-team.org/x",
            "snippet": "USPEX release",
            "site": "uspex-team.org",
        },
        {
            "title": "USP 调度系统",
            "url": "https://b.com/usp",
            "snippet": "USP 跨楼层自动充电",
            "site": "b.com",
        },
    ]
    out = ws._filter_results("USP 跨楼层自动充电", results)
    assert [r["url"] for r in out] == ["https://b.com/usp"]


def test_filter_version_anchor_uses_word_boundary():
    results = [
        {"title": "USB 版本更新说明", "url": "https://a.com/1", "snippet": "12.10.30 版本", "site": "a.com"},
        {"title": "USP 2.10.3 更新", "url": "https://b.com/2", "snippet": "USP 2.10.3 修复", "site": "b.com"},
    ]
    out = ws._filter_results("USP 2.10.3 版本更新", results)
    assert [r["url"] for r in out] == ["https://b.com/2"]


def test_filter_requires_two_strong_anchors():
    results = [
        {"title": "USP电源技术", "url": "https://a.com/1", "snippet": "USP电源 充电", "site": "a.com"},
        {
            "title": "USP 跨楼层自动充电",
            "url": "https://b.com/2",
            "snippet": "跨楼层自动充电",
            "site": "b.com",
        },
    ]
    out = ws._filter_results("USP 跨楼层自动充电", results)
    assert [r["url"] for r in out] == ["https://b.com/2"]


def test_default_blocked_domains():
    results = [
        {"title": "AGV 充电桩", "url": "https://x.11467.com/1", "snippet": "AGV 充电桩", "site": "11467.com"},
        {"title": "AGV 充电桩", "url": "https://m.mfcad.com/2", "snippet": "AGV 充电桩", "site": "mfcad.com"},
        {"title": "AGV 充电桩", "url": "https://ok.com/3", "snippet": "AGV 充电桩", "site": "ok.com"},
    ]
    out = ws._filter_results("AGV 充电桩", results)
    assert [r["url"] for r in out] == ["https://ok.com/3"]


def test_filter_dedupes_similar_titles():
    results = [
        {
            "title": "AGV自动充电系统的安全要求-电子发烧友网",
            "url": "https://a.com/1",
            "snippet": "AGV 充电桩",
            "site": "a.com",
        },
        {
            "title": "AGV自动充电系统的安全要求_电池_过充_保护",
            "url": "https://b.com/2",
            "snippet": "AGV 充电桩",
            "site": "b.com",
        },
    ]
    out = ws._filter_results("AGV 充电桩", results)
    assert len(out) == 1


def test_filter_dedup_and_domain_cap():
    results = [
        {"title": "AGV 充电桩 A", "url": "https://a.com/x?utm=1", "snippet": "AGV 充电桩", "site": "a.com"},
        {"title": "AGV 充电桩 A2", "url": "https://a.com/x#frag", "snippet": "AGV 充电桩", "site": "a.com"},
        {"title": "AGV 充电桩 B", "url": "https://a.com/y", "snippet": "AGV 充电桩", "site": "a.com"},
        {"title": "AGV 充电桩 C", "url": "https://a.com/z", "snippet": "AGV 充电桩", "site": "a.com"},
        {"title": "AGV 充电桩 D", "url": "https://b.com/d", "snippet": "AGV 充电桩", "site": "b.com"},
    ]
    out = ws._filter_results("AGV 充电桩", results)
    urls = [r["url"] for r in out]
    assert "https://a.com/x?utm=1" in urls
    assert "https://a.com/x#frag" not in urls
    assert len(out) == 3  # a.com 最多 2 条 + b.com 1 条


def test_filter_blocked_domains(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_BLOCKED_DOMAINS", "doc88.com,11467.com")
    results = [
        {
            "title": "AGV 充电桩 文档",
            "url": "https://www.doc88.com/a",
            "snippet": "AGV 充电桩",
            "site": "doc88.com",
        },
        {
            "title": "AGV 充电桩 企业",
            "url": "https://x.11467.com/b",
            "snippet": "AGV 充电桩",
            "site": "11467.com",
        },
        {"title": "AGV 充电桩 技术", "url": "https://ok.com/c", "snippet": "AGV 充电桩", "site": "ok.com"},
    ]
    out = ws._filter_results("AGV 充电桩", results)
    assert [r["url"] for r in out] == ["https://ok.com/c"]


def test_filter_no_anchor_keeps_generic_results():
    results = [
        {"title": "今天天气", "url": "https://weather.com/a", "snippet": "晴转多云", "site": "weather.com"},
    ]
    assert len(ws._filter_results("今天天气", results)) == 1


def test_search_web_applies_filter(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("BOCHA_API_KEY", "k")

    async def fake_bocha(query, count, timeout):
        return [
            {
                "title": "UPS 电源",
                "url": "https://ups.example/a",
                "snippet": "UPS 电源",
                "site": "ups.example",
                "date": "",
            },
            {
                "title": "USP 跨楼层",
                "url": "https://b.com/usp",
                "snippet": "USP 跨楼层自动充电",
                "site": "b.com",
                "date": "",
            },
        ]

    monkeypatch.setattr(ws, "_bocha_results", fake_bocha)
    out = _run(ws.search_web("USP 跨楼层自动充电"))
    assert [r["url"] for r in out] == ["https://b.com/usp"]


def test_request_plumbing_accepts_flag():
    from ai.agents.AiDiagnosisPlatform.pipeline import DiagnosisRequest

    req = DiagnosisRequest(session_id="s", query="q", web_search=True)
    assert req.web_search is True
    assert DiagnosisRequest(session_id="s", query="q").web_search is False


def test_parse_llm_keep_variants():
    assert ws._parse_llm_keep('{"keep": [2, 1, 2, 9]}', 3) == [2, 1]
    assert ws._parse_llm_keep('```json\n{"keep": []}\n```', 3) == []
    assert ws._parse_llm_keep('结果如下：{"keep":[3]} 完', 3) == [3]
    assert ws._parse_llm_keep("not-json", 3) is None
    assert ws._parse_llm_keep('{"keep": "x"}', 3) is None


def test_llm_filter_results_keeps_selected(monkeypatch):
    results = [
        {"title": "无关新闻", "url": "https://a.com/1", "snippet": "公交新闻"},
        {"title": "公交车模式说明", "url": "https://b.com/2", "snippet": "公交车模式是……"},
    ]

    class _FakeLLM:
        async def complete(self, *a, **k):
            return '{"keep": [2]}'

    async def _fake_client():
        return _FakeLLM()

    monkeypatch.setattr("ai.core.llm.get_intent_client", _fake_client)
    out = _run(ws._llm_filter_results("什么是公交车模式", results))
    assert [r["url"] for r in out] == ["https://b.com/2"]


def test_llm_filter_results_fail_open(monkeypatch):
    results = [
        {"title": "A", "url": "https://a.com/1", "snippet": "x"},
    ]

    async def _boom():
        raise RuntimeError("llm down")

    monkeypatch.setattr("ai.core.llm.get_intent_client", _boom)
    assert _run(ws._llm_filter_results("q", results)) == results

    class _BadFormatLLM:
        async def complete(self, *a, **k):
            return "无法判断"

    async def _bad_client():
        return _BadFormatLLM()

    monkeypatch.setattr("ai.core.llm.get_intent_client", _bad_client)
    assert _run(ws._llm_filter_results("q", results)) == results


def test_search_web_llm_filter_and_cache(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("BOCHA_API_KEY", "k")

    async def fake_bocha(query, count, timeout):
        return [
            {"title": "今天天气", "url": "https://a.com/1", "snippet": "晴", "site": "a.com", "date": ""},
            {"title": "相关说明", "url": "https://b.com/2", "snippet": "内容", "site": "b.com", "date": ""},
        ]

    calls = {"n": 0}

    async def fake_llm_filter(query, results, timeout=4.0):
        calls["n"] += 1
        return [r for r in results if "b.com" in r["url"]]

    monkeypatch.setattr(ws, "_bocha_results", fake_bocha)
    monkeypatch.setattr(ws, "_llm_filter_results", fake_llm_filter)
    out1 = _run(ws.search_web("今天天气", llm_filter=True))
    out2 = _run(ws.search_web("今天天气", llm_filter=True))
    assert [r["url"] for r in out1] == ["https://b.com/2"]
    assert [r["url"] for r in out2] == ["https://b.com/2"]
    assert calls["n"] == 1  # 命中 LLM 过滤后的缓存


def test_pick_web_search_query_prefers_planner_query():
    from ai.agents.AiDiagnosisPlatform.pipeline import _pick_web_search_query

    plan = [("route", {"intent": "diagnosis"}), ("search_kb", {"query": "公交车模式 是什么意思 功能说明"})]
    assert _pick_web_search_query("公交车模式啥意思", plan) == "公交车模式 是什么意思 功能说明"
    assert _pick_web_search_query("公交车模式啥意思", [("lookup_ticket", {})]) == "公交车模式啥意思"
    assert _pick_web_search_query("  原话  ", None) == "原话"


def test_filter_falls_back_when_anchor_drops_all():
    results = [
        {"title": "仓库货架直线连接教程", "url": "https://a.com/1", "snippet": "批量生成货架连接线的方法"},
        {"title": "地图编辑批量操作", "url": "https://b.com/2", "snippet": "批量生成直线和分支"},
    ]
    out = ws._filter_results("库位怎么批量生成直线", results)
    assert [r["url"] for r in out] == ["https://a.com/1", "https://b.com/2"]


def test_llm_filter_empty_keep_falls_back_to_low_confidence(monkeypatch):
    results = [
        {"title": "AGV 随动功能", "url": "https://a.com/1", "snippet": "顶升盘随动说明"},
        {"title": "其他", "url": "https://b.com/2", "snippet": "x"},
    ]

    class _EmptyLLM:
        async def complete(self, *a, **k):
            return '{"keep": []}'

    async def _fake_client():
        return _EmptyLLM()

    monkeypatch.setattr("ai.core.llm.get_intent_client", _fake_client)
    out = _run(ws._llm_filter_results("随动什么意思", results))
    assert len(out) == 1
    assert out[0]["url"] == "https://a.com/1"
    assert out[0]["low_confidence"] is True
    assert "低置信" in ws.format_web_results(out)


def test_empty_search_result_not_cached(monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("BOCHA_API_KEY", "k")
    calls = {"n": 0}

    async def fake_bocha(query, count, timeout):
        calls["n"] += 1
        if calls["n"] == 1:
            return []
        return [{"title": "相关", "url": "https://b.com/2", "snippet": "内容", "site": "b.com", "date": ""}]

    monkeypatch.setattr(ws, "_bocha_results", fake_bocha)
    assert _run(ws.search_web("随动什么意思")) == []
    out = _run(ws.search_web("随动什么意思"))
    assert calls["n"] == 2
    assert [r["url"] for r in out] == ["https://b.com/2"]


def test_pick_web_search_query_accepts_planner_intent_tuple():
    from ai.agents.AiDiagnosisPlatform.pipeline import _pick_web_search_query

    plan = ("diagnosis", [("search_kb", {"query": "随动 是什么意思 功能说明"})])
    assert _pick_web_search_query("随动什么意思", plan) == "随动 是什么意思 功能说明"
    assert _pick_web_search_query("随动什么意思", ("diagnosis", [])) == "随动什么意思"
