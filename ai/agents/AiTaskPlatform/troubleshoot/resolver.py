"""工单性质判定与问题领域定位（调度领域第一版）。

判定原则：
  - 先信工单类型（problem/bug/feature/support），类型是提单人明确选的。
  - 类型为 other 或缺失时，按关键词判；内容是需求口吻且没有任何故障词才判需求。
  - 类型写了 problem/bug，但正文是明确的「希望支持 / 新增需求」口吻且没有故障词，
    回判为需求——提单人选错类型的单子比误判更常见。
  - 拿不准返回 unknown，不猜。

领域定位只用 domains.json 的关键词命中，命中长度越长权重越高。没有调度线索
返回空领域，调用方不注入调度排查流程。
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_DOMAINS_PATH = Path(__file__).with_name("domains.json")

KIND_FAULT = "fault"
KIND_FEATURE = "feature"
KIND_QUESTION = "question"
KIND_UNKNOWN = "unknown"

_KIND_LABEL = {
    KIND_FAULT: "故障",
    KIND_FEATURE: "需求",
    KIND_QUESTION: "咨询",
    KIND_UNKNOWN: "待确认",
}

# 提单类型里能直接定性的
_TYPE_KIND = {
    "problem": KIND_FAULT,
    "bug": KIND_FAULT,
    "feature": KIND_FEATURE,
    "requirement": KIND_FEATURE,
    "support": KIND_QUESTION,
}

_STRONG_FEATURE_WORDS = ("需求", "希望支持", "能否支持", "可否支持", "建议增加", "希望可以")

# 需求描述里常写「没有故障现象 / 无异常」，这些是**否定**，不能当故障信号
_NEGATED_FAULT_PHRASES = (
    "没有故障", "无故障", "不是故障", "并非故障",
    "没有报错", "没有异常", "无异常", "没有出现异常",
)


def _without_negated_faults(blob: str) -> str:
    cleaned = blob
    for phrase in _NEGATED_FAULT_PHRASES:
        cleaned = cleaned.replace(_norm(phrase), "")
    return cleaned

# 服务号平台自身问题的标志词。真实工单里这类单子也会出现「地图/任务/页面」，
# 必须先按「平台问题」识别出来，不能把派单、评论、知识库问题当成调度故障。
_PLATFORM_TERMS = (
    "服务号", "摇人吧", "派单", "提单", "提工单", "评论", "附件上传", "知识库",
    "账号", "权限", "弹窗", "筛选", "字段", "AI回复", "转工单", "工单草稿",
    "工单处理人",
)
_USP_STRONG_TERMS = (
    "车辆", "机器人", "agv", "amr", "车端", "地图", "路径", "库位", "载具",
    "外设", "充电", "电梯", "调度", "规划", "任务执行", "任务下发",
)


# 标题命中这些词就直接按平台问题处理——标题最能代表问题本身，
# 正文常顺带提到地图、车辆等现场信息，不能反过来把平台问题判成调度问题。
_TITLE_PLATFORM_TERMS = (
    "派单", "提单", "评论", "服务号", "摇人吧", "工单处理人", "工单草稿", "转工单",
)


def looks_like_platform(blob: str, title: str = "") -> bool:
    """服务号平台自身问题。

    标题命中平台词直接判定；否则平台词至少两个且没有任何强调度产品词，
    或平台词至少三个（正文提到车辆等词，但问题本身是平台功能）。
    """
    title_blob = _norm(title)
    if title_blob and any(_norm(w) in title_blob for w in _TITLE_PLATFORM_TERMS):
        return True
    platform_hits = sum(1 for t in _PLATFORM_TERMS if _norm(t) in blob)
    usp_hits = sum(1 for t in _USP_STRONG_TERMS if _norm(t) in blob)
    return platform_hits >= 3 or (platform_hits >= 2 and usp_hits == 0)


@lru_cache(maxsize=1)
def _data() -> dict:
    return json.loads(_DOMAINS_PATH.read_text(encoding="utf-8"))


def _norm(text: str) -> str:
    return (text or "").strip().lower()


def kind_label(kind: str) -> str:
    return _KIND_LABEL.get(kind, kind)


def _hits(blob: str, words) -> list[str]:
    return [w for w in words if _norm(w) in blob]


def declared_kind(task_type: str) -> tuple[str, str]:
    """语义排查入口只读提交时的类型，内容归属留给现有规划器。"""
    kind = _TYPE_KIND.get(_norm(task_type), KIND_UNKNOWN)
    return kind, "工单类型=" + kind_label(kind) if kind != KIND_UNKNOWN else "待结合业务对象判断"


def classify_kind(task_type: str, title: str = "", description: str = "") -> tuple[str, str]:
    """返回 (kind, 依据)。kind 取 fault/feature/question/unknown。"""
    data = _data()
    blob = _norm(f"{title} {description}")
    fault_hits = _hits(_without_negated_faults(blob), data["fault_words"])
    feature_hits = _hits(blob, data["feature_words"])
    strong_feature = any(w in blob for w in _STRONG_FEATURE_WORDS)

    t = _norm(task_type)
    typed = _TYPE_KIND.get(t)
    if typed == KIND_FEATURE:
        return KIND_FEATURE, "工单类型=需求"
    if typed == KIND_FAULT:
        # 提单人把需求写成 problem/bug：明确的需求口吻且完全没有故障词才纠正
        if strong_feature and feature_hits and not fault_hits:
            return KIND_FEATURE, "工单类型=故障，但正文是明确的需求口吻且无故障词"
        return KIND_FAULT, f"工单类型={t}"
    if typed == KIND_QUESTION:
        return KIND_QUESTION, "工单类型=咨询"

    if feature_hits and not fault_hits:
        return KIND_FEATURE, f"类型未定，命中需求词「{'、'.join(feature_hits[:3])}」"
    if fault_hits:
        return KIND_FAULT, f"类型未定，命中故障词「{'、'.join(fault_hits[:3])}」"
    return KIND_UNKNOWN, "类型缺失或为其他，正文没有明确的需求或故障词"


def resolve_domain(*texts: str) -> tuple[str, str]:
    """返回 (调度子领域, 依据)。没有调度线索返回 ("", 依据)。"""
    blob = _norm(" ".join(t for t in texts if t))
    if not blob:
        return "", "无可用文本"

    data = _data()
    title = texts[0] if texts else ""
    if looks_like_platform(blob, title):
        return "", "服务号平台自身问题，不属于调度产品"
    if not any(_norm(h) in blob for h in data["dispatch_hints"]):
        return "", "未见调度领域线索"

    best_name, best_score, best_hits = "", 0, []
    for dom in data["domains"]:
        hits = _hits(blob, dom["keywords"])
        score = sum(len(h) for h in hits)  # 命中词越长越特异
        if score > best_score:
            best_name, best_score, best_hits = dom["name"], score, hits

    if not best_name:
        return "未细分", "有调度线索，但不足以细分到子领域"
    return best_name, f"命中「{'、'.join(best_hits[:5])}」"


def evidence_hints(domain: str) -> list[str]:
    """该领域建议的证据源（给上下文展示用，不强制调度）。"""
    for dom in _data()["domains"]:
        if dom["name"] == domain:
            return list(dom.get("evidence") or [])
    return []
