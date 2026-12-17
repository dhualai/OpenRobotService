"""人员展示写法、标签与模糊强信号判定。"""

from typing import Any, Dict, List, Optional


TAG_CREATOR = "提单人"
TAG_CONTACT = "项目对接人"
TAG_PREFERRED = "倾向接单人"
TAG_PREV_UNSATISFIED = "原用户不满意的接单人"
TAG_MISASSIGN_CONFIRMED = "转派纠正"
TAG_MISASSIGN_REJECTED = "曾错派"


def llm_person_label(
    eid: Optional[str] = None,
    name: Optional[str] = None,
    *,
    eng: Any = None,
) -> str:
    """给大模型看的人员写法：姓名在前、ID 在后。缺一则用占位，两边都必须出现。"""
    if eng is not None:
        if eid is None:
            eid = getattr(eng, "id", None)
        if name is None:
            name = getattr(eng, "name", None)
    eid_s = str(eid or "").strip() or "?"
    name_s = str(name or "").strip() or "未知"
    return f"姓名:{name_s} ID:{eid_s}"


def score_tag_labels(d: Optional[Dict[str, Any]]) -> List[str]:
    """从分数字典取出身份标签（顺序：提单人 → 对接人 → 原不满意 → 倾向）。"""
    if not d:
        return []
    tags: List[str] = []
    if d.get("is_creator"):
        tags.append(TAG_CREATOR)
    if d.get("contact_assignee"):
        tags.append(TAG_CONTACT)
    if d.get("prev_unsatisfied"):
        tags.append(TAG_PREV_UNSATISFIED)
    if d.get("preferred_assignee"):
        tags.append(TAG_PREFERRED)
    if d.get("misassign_confirmed"):
        tags.append(TAG_MISASSIGN_CONFIRMED)
    if d.get("misassign_rejected"):
        tags.append(TAG_MISASSIGN_REJECTED)
    return tags


def match_vague_strong_signal(ticket, config) -> bool:
    """问题是否命中「模糊强信号」。命中则跳过双树，直接进 Step7。

    只认诊断/提单 metadata_info.dispatch_hint == severe。
    """
    cfg = getattr(config, "vague_strong_signals", None)
    if cfg is None:
        cfg = {}
    if isinstance(cfg, dict):
        enabled = bool(cfg.get("enabled", True))
    else:
        enabled = bool(getattr(cfg, "enabled", True))
    if not enabled:
        return False
    hint = (getattr(ticket, "dispatch_hint", None) or "").strip().lower()
    return hint == "severe"
