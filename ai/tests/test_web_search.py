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
            return {"data": {"webPages": {"value": [
                {"name": "<b>标题一</b>", "url": "https://a.com/x",
                 "summary": "摘要 <em>带标签</em>", "siteName": "a.com",
                 "datePublished": "2026-12-01"},
                {"name": "无链接条目", "summary": "应被过滤"},
            ]}}}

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


def test_request_plumbing_accepts_flag():
    from ai.agents.AiDiagnosisPlatform.pipeline import DiagnosisRequest
    req = DiagnosisRequest(session_id="s", query="q", web_search=True)
    assert req.web_search is True
    assert DiagnosisRequest(session_id="s", query="q").web_search is False
