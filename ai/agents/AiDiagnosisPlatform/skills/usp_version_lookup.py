"""USP 版本查询 Skill：当前版本 / 功能首次支持版本 / Bug 修复版本 / 版本更新汇总。

两种用法：
1. `run()`：规划器或前端显式调用，直接返回用户可读的完整回答；
2. `build_reference_block()`：pipeline 每轮诊断时调用，只返回紧凑的
   「版本参考」事实块，注入检索资料，由主 LLM 结合知识库自行组织回答。

功能/Bug 数据来自禅道构建记录（gen_docs.py → build_skill_data.py），只读本地 JSON；
「当前 USP 版本」实时查询后台管理接口（/api/admin/usp/current-version），
不依赖知识库向量检索。
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

from .base import Skill, SkillContext, SkillError, SkillResult

logger = logging.getLogger(__name__)

_DATA_PATH = Path(__file__).resolve().parent / "data" / "usp_version_history.json"
_CURRENT_VERSION_PATH = "/api/admin/usp/current-version"
_LAST_TTL = 30 * 60
_LAST_MATCH: dict[str, tuple[float, dict[str, Any]]] = {}

_VERSION_RE = re.compile(r"[vV]?(\d+)\.(\d+)(?:\.(\d+))?")
_NORM_RE = re.compile(r"[^\w一-鿿]+")

# Skill 直接回答时的匹配门槛
_FEATURE_THRESHOLD = 0.40
_BUG_THRESHOLD = 0.25
# always-on 参考块更保守：只有强匹配才注入，避免普通故障被版本信息带偏
_REF_FEATURE_MIN = 0.55
_REF_BUG_MIN = 0.50

_STAGE_CN = {
    "released": "已发布", "closed": "已关闭", "tested": "测试通过",
    "testing": "测试中", "developed": "已开发", "developing": "开发中",
    "delivering": "交付中", "delivered": "已交付", "projected": "计划中",
    "planned": "规划中", "wait": "待处理", "reviewing": "评审中",
    "changing": "变更中", "draft": "草稿",
}
_RES_CN = {
    "fixed": "已修复", "bydesign": "设计如此", "willnotfix": "不修复",
    "notrepro": "无法复现", "postponed": "延期处理", "duplicate": "重复缺陷",
    "external": "外部原因", "tostory": "转需求",
}


@lru_cache(maxsize=1)
def load_version_data() -> dict[str, Any]:
    if not _DATA_PATH.exists():
        raise SkillError("版本历史数据未就绪，请稍后重试或联系管理员")
    try:
        return json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SkillError("版本历史数据读取失败，请稍后重试") from exc


def _norm(text: Any) -> str:
    return _NORM_RE.sub("", str(text or "").lower())


def _bigrams(text: str) -> set[str]:
    if not text:
        return set()
    if len(text) == 1:
        return {text}
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return 2.0 * len(a & b) / (len(a) + len(b))


def _match_score(query_n: str, title_n: str, aliases_n: list[str]) -> float:
    if not query_n or not title_n:
        return 0.0
    if query_n == title_n:
        return 1.0
    if title_n in query_n or query_n in title_n:
        return 0.96
    alias_hit = 0.0
    for alias in aliases_n:
        if alias and (alias in query_n or query_n in alias):
            alias_hit = max(alias_hit, 0.86)
    title_grams = _bigrams(title_n)
    query_grams = _bigrams(query_n)
    dice = _dice(query_grams, title_grams)
    cover = len(title_grams & query_grams) / len(title_grams) if title_grams else 0.0
    # 别名单独命中不能直接满分：必须结合标题与查询的实际覆盖率，
    # 否则「充电桩」这类通用词会把所有带充电的功能/ Bug 都拉进来。
    return max(alias_hit * (0.55 + 0.45 * cover), 0.55 * dice + 0.45 * cover)


def _parse_version(text: Any) -> tuple[tuple[int, int, int], int] | tuple[None, int]:
    m = _VERSION_RE.search(str(text or ""))
    if not m:
        return None, 0
    parts = (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    precision = 3 if m.group(3) is not None else 2
    return parts, precision


def _is_version_only(text: str) -> bool:
    """判断本轮是不是只回了一个版本号（用于安全复用上一轮匹配）。"""
    stripped = _VERSION_RE.sub("", str(text or ""))
    return len(_norm(stripped)) <= 4


def _planned(meta: dict[str, Any]) -> bool:
    """构建日期晚于今天 = 计划中；按运行时日期算，避免数据快照过期。"""
    d = str(meta.get("date") or "")
    return bool(d and d > date.today().isoformat())


def _compare(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return (a > b) - (a < b)


def _match_entries(entries: list[dict[str, Any]], query: str,
                   threshold: float) -> list[tuple[float, dict[str, Any]]]:
    query_n = _norm(query)
    if not query_n:
        return []
    scored: list[tuple[float, dict[str, Any]]] = []
    for entry in entries:
        aliases = [_norm(a) for a in entry.get("aliases") or []]
        score = _match_score(query_n, _norm(entry.get("title")), aliases)
        if score >= threshold:
            scored.append((score, entry))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("id") or "")))
    return scored[:5]


def _remember(session_id: str, kind: str, entry: dict[str, Any]) -> None:
    if not session_id:
        return
    _LAST_MATCH[session_id] = (time.time(), {"kind": kind, "entry": entry})


def _recall(session_id: str) -> dict[str, Any] | None:
    item = _LAST_MATCH.get(session_id)
    if not item:
        return None
    if time.time() - item[0] > _LAST_TTL:
        _LAST_MATCH.pop(session_id, None)
        return None
    return item[1]


def _stage_note(entry: dict[str, Any]) -> str:
    stage = str(entry.get("stage") or "")
    if not stage or _planned(entry):
        return ""
    if stage in ("released", "closed", "tested"):
        return ""
    return " 禅道记录该需求当前阶段为「%s」，请以现场实测为准。" % _STAGE_CN.get(stage, stage)


def _feature_message(entry: dict[str, Any], user_version: str) -> str:
    return _feature_message_core(entry, user_version) + _stage_note(entry)


def _feature_message_core(entry: dict[str, Any], user_version: str) -> str:
    name = str(entry.get("title") or "")
    version = str(entry.get("version") or "")
    date = str(entry.get("date") or "")
    if _planned(entry):
        return ("「%s」计划在 %s 支持（禅道构建日期 %s），目前还没有正式发布。"
                "如果现场需要该功能，建议先确认产品发布计划。" % (name, version, date))
    if not user_version:
        return ("「%s」是 USP %s 起支持的功能（%s）。请问您现在使用的是哪个 USP 版本？"
                "如果低于 %s，需要升级到 %s 或更高。"
                % (name, version, date, version, version))
    user_parts, precision = _parse_version(user_version)
    target_parts, _ = _parse_version(version)
    if user_parts is None or target_parts is None:
        return "「%s」从 USP %s 开始支持；请确认您的当前版本。" % (name, version)
    if _compare(user_parts, target_parts) >= 0:
        return ("您当前的 %s 已支持「%s」（%s 起支持）。如果功能仍异常，"
                "建议检查相关配置，必要时转工单进一步排查。"
                % (user_version, name, version))
    msg = ("您当前的 %s 不支持「%s」；该功能从 %s 开始支持，需要升级到 %s 或更高版本。"
           % (user_version, name, version, version))
    if precision == 2 and user_parts[:2] == target_parts[:2] and target_parts[2] > 0:
        msg += " 您说的是 %d.%d 系列，具体小版本请以 %s 或更高为准。" % (
            user_parts[0], user_parts[1], version)
    return msg


def _bug_message(entry: dict[str, Any], user_version: str) -> str:
    title = str(entry.get("title") or "")
    version = str(entry.get("version") or "")
    resolution = str(entry.get("resolution") or "")
    if not resolution:
        return ("「%s」关联在 %s 构建中，但禅道未记录解决方式；"
                "如果现场遇到该现象，建议转工单确认。" % (title, version))
    if resolution != "fixed":
        return ("「%s」在禅道中记录为「%s」（不是已修复），关联版本为 %s。"
                "如果现场遇到该现象，建议转工单确认。"
                % (title, _RES_CN.get(resolution, resolution), version))
    if _planned(entry):
        return ("「%s」计划在 %s 修复（禅道构建日期 %s），目前还没有正式发布。"
                % (title, version, entry.get("date") or ""))
    if not user_version:
        return ("「%s」这个 Bug 在 %s 修复。请问您现在使用的是哪个 USP 版本？"
                "如果低于 %s，建议升级到 %s 或更高。" % (title, version, version, version))
    user_parts, _ = _parse_version(user_version)
    target_parts, _ = _parse_version(version)
    if user_parts is None or target_parts is None:
        return "「%s」在 %s 修复；请确认您的当前版本。" % (title, version)
    if _compare(user_parts, target_parts) >= 0:
        return ("该问题在 %s 已修复，您当前的 %s 已包含修复；如果仍复现，"
                "可能不是同一个问题，建议转工单并附上日志。" % (version, user_version))
    return ("这可能是已知问题：「%s」已在 %s 修复；您当前的 %s 低于修复版本，"
            "建议升级到 %s 或更高。" % (title, version, user_version, version))


def _version_summary(data: dict[str, Any], version: str, query: str = "") -> str:
    versions = data.get("versions") or {}
    target = None
    for key in (version, "v" + version.lstrip("vV")):
        if key in versions:
            target = key
            break
    if target is None:
        # 只给了 2.10 这种两位版本 → 列出同系列
        parts, _precision = _parse_version(version)
        if parts is None:
            return ""
        prefix = "v%d.%d." % (parts[0], parts[1])
        keys = [k for k in versions if k.startswith(prefix)]
        if not keys:
            return ""
        keys.sort()
        return ("版本 %s 没有精确记录；同系列有：%s。请确认具体版本号。"
                % (version, "、".join(keys)))
    meta = versions[target]
    feats = meta.get("features") or []
    fixed = [b for b in (meta.get("bugs") or []) if b.get("resolution") == "fixed"]
    # 用户明确只问「修复/问题」或只问「新增/功能」时，只答对应部分。
    want_bug = any(k in query for k in ("修复", "问题", "缺陷", "bug", "Bug"))
    want_feat = any(k in query for k in ("新增", "功能", "更新", "变化"))
    show_features = not (want_bug and not want_feat)
    show_bugs = not (want_feat and not want_bug)

    feature_names = [str(x.get("title") or "") for x in feats[:6]] if show_features else []
    bug_names = [str(x.get("title") or "") for x in fixed[:6]] if show_bugs else []
    if show_features and show_bugs:
        msg = "%s（%s%s）新增 %d 项功能、修复 %d 个问题。" % (
            target, meta.get("date") or "",
            "，计划中" if _planned(meta) else "", len(feats), len(fixed))
    elif show_features:
        msg = "%s（%s%s）新增 %d 项功能。" % (
            target, meta.get("date") or "",
            "，计划中" if _planned(meta) else "", len(feats))
    else:
        msg = "%s（%s%s）修复 %d 个问题。" % (
            target, meta.get("date") or "",
            "，计划中" if _planned(meta) else "", len(fixed))
    if feature_names:
        msg += "新增功能：" + "；".join(feature_names)
        if len(feats) > len(feature_names):
            msg += " 等 %d 项" % len(feats)
        msg += "。"
    if bug_names:
        msg += "主要修复：" + "；".join(bug_names)
        if len(fixed) > len(bug_names):
            msg += " 等 %d 项" % len(fixed)
        msg += "。"
    return msg


@dataclass
class LookupResult:
    query: str
    user_version: str
    kind: str
    generated: str
    feature_hits: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    bug_hits: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    summary: str = ""
    no_match: bool = False
    fallback: bool = False
    version_only: bool = False


def lookup(query: str, version: str = "", kind: str = "auto",
           session_id: str = "",
           context_turns: list[dict[str, Any]] | None = None) -> LookupResult:
    """纯查询：返回匹配结果/版本汇总，不生成用户话术。"""
    data = load_version_data()
    query = str(query or "").strip()
    kind = str(kind or "auto").strip().lower()
    if kind not in ("auto", "feature", "bug", "version"):
        kind = "auto"
    user_version = str(version or "").strip()
    if not user_version:
        m = _VERSION_RE.search(query)
        if m:
            user_version = m.group(0)
    version_only = _is_version_only(query)

    if kind == "version":
        summary = _version_summary(data, user_version or query, query)
        return LookupResult(
            query=query, user_version=user_version, kind=kind,
            generated=data.get("generated", ""), summary=summary,
            no_match=not summary, fallback=not summary,
            version_only=version_only,
        )

    feature_hits: list[tuple[float, dict[str, Any]]] = []
    bug_hits: list[tuple[float, dict[str, Any]]] = []
    if kind in ("auto", "feature"):
        feature_hits = _match_entries(data.get("features") or [], query,
                                      _FEATURE_THRESHOLD)
    if kind in ("auto", "bug"):
        bug_hits = _match_entries(data.get("bugs") or [], query,
                                  _BUG_THRESHOLD)

    # 功能与 Bug 同时命中时，让明显更高分的一侧主导，避免把两条
    # 不相干的记录一起答给用户（如问功能支持却带出一条旧 Bug）。
    if feature_hits and bug_hits:
        top_f = feature_hits[0][0]
        top_b = bug_hits[0][0]
        if top_f >= 0.55 and top_f >= top_b + 0.08:
            bug_hits = []
        elif top_b >= 0.35 and top_b >= top_f + 0.08:
            feature_hits = []

    # 用户只回复版本号 / 本轮没有强匹配：用上一轮缓存或最近对话补功能上下文。
    if (not feature_hits and not bug_hits and user_version and version_only):
        last = _recall(session_id)
        if last:
            if last["kind"] == "feature":
                feature_hits = [(1.0, last["entry"])]
            elif last["kind"] == "bug":
                bug_hits = [(1.0, last["entry"])]
        elif context_turns:
            ctx_query = " ".join(
                str(t.get("content") or "").strip()[:300]
                for t in context_turns[-4:]
                if str(t.get("content") or "").strip())
            if ctx_query:
                feature_hits = _match_entries(data.get("features") or [],
                                              ctx_query, _FEATURE_THRESHOLD)
                bug_hits = _match_entries(data.get("bugs") or [],
                                          ctx_query, _BUG_THRESHOLD)
                if feature_hits and bug_hits:
                    top_f = feature_hits[0][0]
                    top_b = bug_hits[0][0]
                    if top_f >= 0.55 and top_f >= top_b + 0.08:
                        bug_hits = []
                    elif top_b >= 0.35 and top_b >= top_f + 0.08:
                        feature_hits = []

    if not feature_hits and not bug_hits:
        summary = _version_summary(data, user_version or query, query)
        return LookupResult(
            query=query, user_version=user_version, kind=kind,
            generated=data.get("generated", ""), summary=summary,
            no_match=not summary, fallback=not summary,
            version_only=version_only,
        )

    if feature_hits and not user_version:
        _remember(session_id, "feature", feature_hits[0][1])
    if bug_hits and not user_version:
        _remember(session_id, "bug", bug_hits[0][1])

    return LookupResult(
        query=query, user_version=user_version, kind=kind,
        generated=data.get("generated", ""),
        feature_hits=feature_hits, bug_hits=bug_hits,
        no_match=False, fallback=False, version_only=version_only,
    )


def _no_match_message(generated: str) -> str:
    return ("暂未在版本历史中找到明确匹配的功能或 Bug（数据截至 %s）。"
            "这不代表您的版本一定不支持或没有修复；请按常规排查，"
            "必要时转工单确认。" % generated)


def _render_skill_message(res: LookupResult) -> str:
    if res.summary:
        return res.summary
    if res.no_match:
        return _no_match_message(res.generated)

    parts: list[str] = []
    if res.feature_hits:
        parts.append(_feature_message(res.feature_hits[0][1], res.user_version))
    if res.bug_hits:
        parts.append(_bug_message(res.bug_hits[0][1], res.user_version))

    # 多个候选时点一下，避免误匹配被当成唯一结论
    if len(res.feature_hits) > 1 and res.feature_hits[1][0] >= 0.6:
        others = "；".join(str(x[1].get("title") or "") for x in res.feature_hits[1:3])
        parts.append("也可能相关：%s。" % others)
    if len(res.bug_hits) > 1 and res.bug_hits[1][0] >= 0.55:
        others = "；".join(str(x[1].get("title") or "") for x in res.bug_hits[1:3])
        parts.append("相似问题：%s。" % others)
    return " ".join(parts)


def _feature_reference(entry: dict[str, Any], user_version: str) -> str:
    name = str(entry.get("title") or "")
    version = str(entry.get("version") or "")
    date = str(entry.get("date") or "")
    if _planned(entry):
        return "- 功能「%s」计划在 %s 支持（%s），尚未正式发布。" % (name, version, date)
    base = "- 功能「%s」首次支持 %s（%s）。" % (name, version, date)
    stage = str(entry.get("stage") or "")
    if stage and stage not in ("released", "closed", "tested"):
        base += "禅道阶段：%s。" % _STAGE_CN.get(stage, stage)
    if not user_version:
        return base
    user_parts, _ = _parse_version(user_version)
    target_parts, _ = _parse_version(version)
    if user_parts is None or target_parts is None:
        return base
    if _compare(user_parts, target_parts) >= 0:
        return base + " 用户版本 %s 已包含该功能。" % user_version
    return base + " 用户版本 %s 低于首次支持版本 → 不支持，需升级到 %s 或更高。" % (
        user_version, version)


def _bug_reference(entry: dict[str, Any], user_version: str) -> str:
    title = str(entry.get("title") or "")
    version = str(entry.get("version") or "")
    resolution = str(entry.get("resolution") or "")
    severity = str(entry.get("severity") or "")
    if not resolution:
        return "- Bug「%s」关联在 %s 构建，但禅道未记录解决方式。" % (title, version)
    if resolution != "fixed":
        return "- Bug「%s」在禅道记录为「%s」（非已修复），关联版本 %s。" % (
            title, _RES_CN.get(resolution, resolution), version)
    if _planned(entry):
        return "- Bug「%s」计划在 %s 修复（%s），尚未正式发布。" % (
            title, version, entry.get("date") or "")
    sev = "，严重程度 %s" % severity if severity else ""
    base = "- Bug「%s」在 %s 修复（%s%s）。" % (
        title, version, entry.get("date") or "", sev)
    if not user_version:
        return base
    user_parts, _ = _parse_version(user_version)
    target_parts, _ = _parse_version(version)
    if user_parts is None or target_parts is None:
        return base
    if _compare(user_parts, target_parts) >= 0:
        return base + " 用户版本 %s 已包含该修复。" % user_version
    return base + " 用户版本 %s 低于修复版本 → 建议升级到 %s 或更高。" % (
        user_version, version)


def build_reference_block(query: str, session_id: str = "",
                          context_turns: list[dict[str, Any]] | None = None) -> str:
    """给 pipeline 的 always-on 版本参考块；无强匹配返回空串。"""
    res = lookup(query, version="", kind="auto", session_id=session_id,
                 context_turns=context_turns)
    if res.summary:
        return ("【版本参考】（来自禅道构建记录，数据截至 %s；供回答参考，不要直接照抄）\n- %s"
                % (res.generated, res.summary))

    top_f = res.feature_hits[0] if res.feature_hits else None
    top_b = res.bug_hits[0] if res.bug_hits else None
    if top_f and top_f[0] < _REF_FEATURE_MIN:
        top_f = None
    if top_b and top_b[0] < _REF_BUG_MIN:
        top_b = None
    if not top_f and not top_b:
        return ""

    lines = ["【版本参考】（来自禅道构建记录，数据截至 %s；供回答参考，不要直接照抄）"
             % res.generated]
    if top_f:
        lines.append(_feature_reference(top_f[1], res.user_version))
    if top_b:
        lines.append(_bug_reference(top_b[1], res.user_version))
    if not res.user_version:
        lines.append("- 用户未说明当前 USP 版本：先反问版本，再判断是否支持/已修复。")
    if top_b:
        lines.append("- 匹配到的 Bug 只作参考，不要断言就是用户当前遇到的问题。")
    return "\n".join(lines)


async def fetch_current_version(timeout: float = 5.0) -> dict[str, Any] | None:
    """从后台管理取当前 USP 版本；失败返回 None（上层给出可操作的兜底说明）。"""
    try:
        import httpx
        from ai.config import get_ai_config

        cfg = get_ai_config()
        base = (cfg.backend_base_url or "").rstrip("/")
        key = cfg.internal_api_key or ""
        if not base or not key:
            logger.warning("[usp_version] backend_base_url / internal_api_key 未配置")
            return None
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(
                f"{base}{_CURRENT_VERSION_PATH}",
                headers={"X-API-Key": key},
            )
        if resp.status_code != 200:
            logger.warning(
                "[usp_version] 取当前版本失败 status=%s body=%s",
                resp.status_code, resp.text[:200],
            )
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except Exception as exc:  # noqa: BLE001 后台不可用时不能拖垮对话
        logger.warning("[usp_version] 取当前版本异常: %s", exc)
        return None


def _is_current_version_query(query: str) -> bool:
    """判断是否在问当前/最新 USP 版本（仅作显式选择/规划器未分类时的兜底）。"""
    text = _norm(query)
    if not text or _VERSION_RE.search(str(query or "")):
        return False
    if "版本" not in text:
        return False
    if not any(word in text for word in ("当前", "现在", "目前", "最新")):
        return False
    # 问功能/问题/更新内容的版本语义，不归「当前版本」查询。
    if any(word in text for word in (
            "支持", "修复", "新增", "更新", "变化", "功能", "什么时候", "开始")):
        return False
    return True


def _short_date(value: Any) -> str:
    match = re.match(r"\s*(\d{4}-\d{2}-\d{2})", str(value or ""))
    return match.group(1) if match else ""


def _format_version(version: Any) -> str:
    text = str(version or "").strip()
    if not text:
        return ""
    return text if text.lower().startswith("v") else f"v{text}"


def _current_version_message(data: dict[str, Any]) -> str:
    current = _format_version(data.get("current_version_id"))
    if not current:
        return ("后台管理里还没有维护当前 USP 版本，请到后台管理 → USP 调度产品 确认版本列表。")
    release = data.get("release") if isinstance(data.get("release"), dict) else {}
    date_note = ""
    release_date = _short_date(release.get("date"))
    development_start = _short_date(data.get("development_start"))
    if release_date:
        date_note = f"，发布日期 {release_date}"
    elif development_start:
        date_note = f"，本周期开发开始日期 {development_start}"
    message = f"当前 USP 版本是 {current}（后台管理里的当前版本{date_note}）。"
    planned: list[str] = []
    for item in data.get("planned_versions") or []:
        if not isinstance(item, dict):
            continue
        version = _format_version(item.get("version_id"))
        if version and version not in planned:
            planned.append(version)
    if planned:
        message += f"接下来计划中的版本有：{'、'.join(planned[:3])}。"
    message += "如果你问的是现场已部署的版本，还需要在现场环境里确认。"
    return message


async def _run_current_version() -> SkillResult:
    data = await fetch_current_version()
    if data is None:
        return SkillResult(
            message=("暂时无法从后台管理获取当前 USP 版本，请稍后重试，"
                     "或到后台管理 → USP 调度产品 查看当前版本。"),
            data={
                "skill": "usp_version_lookup",
                "kind": "current",
                "available": False,
                "fallback": False,
            },
        )
    return SkillResult(
        message=_current_version_message(data),
        data={
            "skill": "usp_version_lookup",
            "kind": "current",
            "available": True,
            "current_version_id": data.get("current_version_id"),
            "fallback": False,
        },
    )


class UspVersionLookupSkill(Skill):
    name = "usp_version_lookup"
    title = "USP 版本查询"
    description = "查询当前 USP 版本、功能首次支持版本、Bug 修复版本，判断某版本是否支持/已修复"
    priority = 20
    status_label = "查询版本历史中…"
    augment_only = True  # 查询结果交主回复 LLM 组织，不直接模板短路
    scene = "call"
    icon = "history"
    prompt_example = "跨楼层自动休息是哪个版本开始支持的？"

    def available(self, context: SkillContext) -> bool:
        return _DATA_PATH.exists()

    def planner_tool_schema(self) -> dict[str, Any] | None:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "查询 USP 版本信息：当前 USP 版本、某功能从哪个版本开始支持、"
                    "用户当前版本是否支持、某问题在哪个版本修复、某个版本更新了什么。"
                    "当用户明确询问「当前/现在/最新 USP 版本是什么」时，也必须调用本工具，"
                    "kind 传 current，从后台管理读取当前版本。"
                    "当用户描述的是「功能/行为不符合预期」（如车不自动去二楼休息、"
                    "某功能用不了、某按钮没有）并可能由版本不支持或已知 Bug 导致时，"
                    "调用本工具做版本匹配；用户只是问操作步骤/配置方法时不要调用，"
                    "改用 search_kb。出现「哪个版本/支持吗/修复了吗/2.10.0 有没有」"
                    "等版本语义，或用户在回答上一轮的版本追问时，也必须调用。"
                    "需要历史工单经验时用 search_history_tickets。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": (
                                "用户本轮问题描述，保留功能/故障关键词。如果用户只回复"
                                "一个版本号（是在回答上一轮版本追问），把上一轮讨论的"
                                "功能或问题关键词一起带上。"
                            ),
                        },
                        "version": {
                            "type": "string",
                            "description": "用户明确说出的 USP 版本号，如 2.10.0；没提到就不传",
                        },
                        "kind": {
                            "type": "string",
                            "enum": ["auto", "feature", "bug", "version", "current"],
                            "description": (
                                "auto=同时查功能和 Bug（默认）；feature=只问功能支持；"
                                "bug=只问 Bug 修复；version=问某版本更新了哪些功能/修复；"
                                "current=查后台管理维护的当前 USP 版本（问当前/最新 USP 版本时用）"
                            ),
                        },
                    },
                    "required": ["query"],
                },
            },
        }

    async def run(self, context: SkillContext) -> SkillResult:
        args = context.tool_args or {}
        query = str(args.get("query") or context.query or "").strip()
        version_arg = str(args.get("version") or "").strip()
        kind = str(args.get("kind") or "auto").strip().lower()
        if kind == "current" or (kind == "auto" and _is_current_version_query(query)):
            return await _run_current_version()
        res = lookup(query, version_arg, kind, context.session_id)
        if res.fallback and not version_arg and _is_current_version_query(query):
            return await _run_current_version()
        return SkillResult(
            message=_render_skill_message(res),
            data={
                "skill": self.name,
                "kind": res.kind,
                "matched_features": len(res.feature_hits),
                "matched_bugs": len(res.bug_hits),
                "fallback": res.fallback,
            },
        )
