"""联网搜索 provider（1204，博查 Web Search / mock）。

用户打开「联网搜索」开关后，由诊断链路在检索知识库的同时补一次外部搜索，
结果格式化后与知识库内容一起注入 prompt；回答里的引用由 LLM 以 Markdown 链接给出。

provider：
  - bocha：博查 Web Search API（默认，需 BOCHA_API_KEY；¥0.036/次）
  - mock ：开发/联调用，返回固定的示例结果，不联网

开关：AI_WEB_SEARCH_ENABLED=1 才会真正搜索（默认关，灰度用）。
缓存：同一 query 10 分钟内复用，避免连问/重试重复计费。
"""
from __future__ import annotations

import html
import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx

from ai.core.logging import get_logger

logger = get_logger("WEBSEARCH")

MAX_RESULTS = 5
_RESULT_CHARS = 320
_CACHE_TTL = 10 * 60
_CACHE_MAX = 200
_cache: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}


def web_search_enabled() -> bool:
    return os.getenv("AI_WEB_SEARCH_ENABLED", "0").strip().lower() in (
        "1", "true", "yes", "on")


def _provider() -> str:
    p = os.getenv("WEB_SEARCH_PROVIDER", "").strip().lower()
    if p:
        return p
    return "bocha" if os.getenv("BOCHA_API_KEY", "").strip() else "mock"


def _strip_html(raw: str) -> str:
    text = re.sub(r"<[^>]+>", "", html.unescape(raw or ""))
    return re.sub(r"\s+", " ", text).strip()


def _cache_get(key: str) -> Optional[List[Dict[str, Any]]]:
    item = _cache.get(key)
    if not item:
        return None
    ts, value = item
    if time.time() - ts > _CACHE_TTL:
        _cache.pop(key, None)
        return None
    return value


def _cache_put(key: str, value: List[Dict[str, Any]]) -> None:
    if len(_cache) >= _CACHE_MAX:
        # 简单淘汰：删最早写入的一批
        for k in list(_cache)[: max(1, _CACHE_MAX // 4)]:
            _cache.pop(k, None)
    _cache[key] = (time.time(), value)


def _mock_results(query: str, count: int) -> List[Dict[str, Any]]:
    n = max(1, min(count, 2))
    return [{
        "title": f"{query} — 联网搜索示例结果 {i + 1}",
        "url": f"https://example.com/search?q={quote(query)}&n={i + 1}",
        "snippet": (
            f"这是开发/联调用的模拟结果，用于验证联网搜索按钮、"
            f"结果注入与来源链接展示链路（关键词：{query}）。"),
        "site": "example.com",
        "date": "",
    } for i in range(n)]


async def _bocha_results(query: str, count: int, timeout: float) -> List[Dict[str, Any]]:
    key = os.getenv("BOCHA_API_KEY", "").strip()
    if not key:
        logger.warning("[web_search] BOCHA_API_KEY 未配置，跳过联网搜索")
        return []
    url = os.getenv("BOCHA_BASE_URL", "https://api.bochaai.com/v1/web-search")
    payload = {
        "query": query,
        "summary": True,
        "count": max(1, min(count, 10)),
        "freshness": "noLimit",
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[web_search] 博查请求失败: {type(e).__name__}: {e}")
        return []

    pages = (
        ((data.get("data") or {}).get("webPages") or {}).get("value")
        or (data.get("webPages") or {}).get("value")
        or []
    )
    out: List[Dict[str, Any]] = []
    for p in pages[:count]:
        if not isinstance(p, dict):
            continue
        url_ = (p.get("url") or "").strip()
        if not url_:
            continue
        out.append({
            "title": _strip_html(p.get("name") or p.get("title") or url_)[:120],
            "url": url_,
            "snippet": _strip_html(p.get("summary") or p.get("snippet") or "")[:_RESULT_CHARS],
            "site": _strip_html(p.get("siteName") or "")[:60],
            "date": (p.get("datePublished") or p.get("dateLastCrawled") or "")[:40],
        })
    return out


async def search_web(query: str, count: int = MAX_RESULTS,
                     timeout: float = 8.0) -> List[Dict[str, Any]]:
    """联网搜索；失败/未配置返回空列表（调用方降级为不联网，不阻断回答）。"""
    q = (query or "").strip()
    if not q:
        return []
    cached = _cache_get(q)
    if cached is not None:
        return cached
    provider = _provider()
    if provider == "mock":
        results = _mock_results(q, count)
    elif provider == "bocha":
        results = await _bocha_results(q, count, timeout)
    else:
        logger.warning(f"[web_search] 未知 provider: {provider}")
        results = []
    if results:
        _cache_put(q, results)
    return results


def format_web_results(results: List[Dict[str, Any]]) -> str:
    """把搜索结果格式化为 prompt 片段；无结果返回空串。"""
    if not results:
        return ""
    lines = [
        "🌐 网络搜索结果（外部公开资料，仅作补充；与知识库冲突时以知识库为准。"
        "回答中引用到的条目，请在对应内容后给出 Markdown 链接）：",
    ]
    for i, r in enumerate(results, 1):
        part = f"[{i}] {r.get('title') or '未命名'}\nURL: {r.get('url')}\n摘要: {r.get('snippet') or '（无摘要）'}"
        if r.get("site"):
            part += f"\n来源站点: {r['site']}"
        if r.get("date"):
            part += f"\n时间: {r['date']}"
        lines.append(part)
    return "\n\n".join(lines)


def clear_web_search_cache() -> None:
    """单测清理用。"""
    _cache.clear()
