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
from urllib.parse import quote, urlparse

import httpx

from ai.core.logging import get_logger

logger = get_logger("WEBSEARCH")

MAX_RESULTS = 5
_RESULT_CHARS = 320
_DOMAIN_CAP = 2
_CACHE_TTL = 10 * 60
_CACHE_MAX = 200
_cache: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}

# 查询里的「强实体」：博查对产品名/内部术语经常返回 UPS 电源、CAD 下载、
# 竞品工单系统等噪声。结果至少命中一个强实体才保留；只有弱实体时按弱实体过滤；
# 一个实体都没有的普通问题不做相关性过滤。
_STRONG_TERMS = (
    "AGV", "AMR", "USP", "摇人吧", "跨楼层", "跨层", "自动充电", "自动休息",
    "充电桩", "充电机", "机器人组", "车组", "电梯", "库位", "库区",
    "地图编辑", "任务编排", "流程编排", "外设", "输送线", "三色灯",
    "VDA5050", "XNA", "XTD", "XQE", "XSF", "XQC", "XFL", "XCD",
)
_WEAK_TERMS = (
    "调度", "机器人", "车辆", "底盘", "导航", "激光", "SLAM", "PLC",
    "Modbus", "工单", "知识库", "仿真",
)
_ALNUM_TERM_RE = re.compile(r"[A-Za-z]{2,}\d*|\d+\.\d+(?:\.\d+)?")

# 默认低质域名：B2B 广告、文档下载站、图纸站、题库、竞品内容农场。
# 业务可通过 WEB_SEARCH_BLOCKED_DOMAINS 追加（逗号分隔，子域名也生效）。
_DEFAULT_BLOCKED_DOMAINS = {
    "11467.com", "doc88.com", "docin.com", "mfcad.com", "shuashuati.com",
    "baijiahao.baidu.com", "wenku.baidu.com", "zhidao.baidu.com",
    "taobao.com", "jd.com", "1688.com", "download.csdn.net",
}


def _norm_text(text: str) -> str:
    return re.sub(r"[\s\-_/·]+", "", (text or "").lower())


def _query_anchors(query: str) -> tuple[List[str], List[str]]:
    """从查询里提取强/弱实体；版本号（如 2.10.3）按强实体处理。"""
    q = query or ""
    q_low = q.lower()
    strong = [t for t in _STRONG_TERMS if t.lower() in q_low]
    weak = [t for t in _WEAK_TERMS if t.lower() in q_low]
    for token in _ALNUM_TERM_RE.findall(q):
        token_l = token.lower()
        if token_l not in (s.lower() for s in strong):
            # 纯字母短词（如 AGV）已在强实体里；这里主要是 2.10.3 这类版本号
            if any(ch.isdigit() for ch in token) and "." in token:
                strong.append(token)
            elif len(token) >= 3:
                weak.append(token)
    return list(dict.fromkeys(strong)), list(dict.fromkeys(weak))


def _domain_of(url: str) -> str:
    try:
        return (urlparse(url).netloc or "").lower().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def _norm_url(url: str) -> str:
    try:
        p = urlparse(url)
        host = (p.netloc or "").lower().removeprefix("www.")
        return f"{host}{p.path.rstrip('/')}"
    except Exception:  # noqa: BLE001
        return (url or "").strip().lower()


def _blocked_domains() -> set[str]:
    raw = os.getenv("WEB_SEARCH_BLOCKED_DOMAINS", "")
    extra = {x.strip().lower().removeprefix("www.") for x in raw.split(",") if x.strip()}
    return _DEFAULT_BLOCKED_DOMAINS | extra


def _anchor_hit(anchor: str, hay: str) -> bool:
    """英文缩写/版本号按词边界匹配，避免 USP 命中 USPEX、AGV 命中 MAGV。"""
    a = (anchor or "").strip()
    if not a:
        return False
    if re.fullmatch(r"[A-Za-z0-9.]+", a):
        if "." in a:
            # 版本号：允许 v2.10.3，不允许 12.10.3
            return re.search(r"(?<!\d)" + re.escape(a.lower()) + r"(?!\d)", hay.lower()) is not None
        return re.search(
            r"(?<![A-Za-z0-9])" + re.escape(a.lower()) + r"(?![A-Za-z0-9])",
            hay.lower()) is not None
    return _norm_text(a) in _norm_text(hay)


def _title_duplicate(title: str, kept: List[str]) -> bool:
    """标题去重：同一篇文章被不同站点转载时只留第一条。"""
    nt = _norm_text(title)
    if not nt:
        return False
    for old in kept:
        no = _norm_text(old)
        if not no:
            continue
        if nt == no or (len(nt) >= 8 and (nt in no or no in nt)):
            return True
        if len(nt) >= 10 and len(no) >= 10 and nt[:10] == no[:10]:
            return True
    return False


def _filter_results(query: str, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """去重、同域限额、实体锚点过滤、可配置域名黑名单。"""
    if not results:
        return []
    strong, weak = _query_anchors(query)
    blocked = _blocked_domains()
    out: List[Dict[str, Any]] = []
    seen: set[str] = set()
    domain_count: Dict[str, int] = {}
    kept_titles: List[str] = []
    for r in results:
        url = str(r.get("url") or "").strip()
        title = str(r.get("title") or "")
        if not url:
            continue
        domain = _domain_of(url)
        if domain and any(domain == b or domain.endswith("." + b) for b in blocked):
            continue
        key = _norm_url(url)
        if not key or key in seen:
            continue
        if domain_count.get(domain, 0) >= _DOMAIN_CAP:
            continue
        if _title_duplicate(title, kept_titles):
            continue
        hay = f"{title} {r.get('snippet') or ''} {url}"
        if strong:
            # 查询有 ≥2 个强实体时要求命中至少 2 个，避免「USP电源」只靠 USP 混过
            need = 2 if len(strong) >= 2 else 1
            if sum(1 for a in strong if _anchor_hit(a, hay)) < need:
                continue
        elif weak:
            if not any(_anchor_hit(a, hay) for a in weak):
                continue
        seen.add(key)
        domain_count[domain] = domain_count.get(domain, 0) + 1
        kept_titles.append(title)
        out.append(r)
        if len(out) >= MAX_RESULTS:
            break
    if len(out) != len(results):
        logger.info(
            "[web_search] 过滤结果: %d → %d（strong=%s weak=%s query=%s）",
            len(results), len(out), strong, weak, (query or "")[:40])
    return out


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
        results = _filter_results(q, results)
        # 过滤后为空也缓存：避免同一内部产品问题反复付费搜索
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
