"""人员展示写法与模糊强信号判定。"""

from typing import Any, Optional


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
