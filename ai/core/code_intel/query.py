"""检索词/标识符抽取与打分辅助（仅用于检索召回，不做意图/路由判断）。"""
from __future__ import annotations

import re
from typing import Iterable, List, Tuple

_ASCII_TOKEN_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_\-./]{1,}"
    r"|[A-Za-z]*\d+(?:\.\d+)+(?:[A-Za-z0-9_\-]*)?"
    r"|\d{2,}"
    r"|[A-Za-z]+\d+[A-Za-z0-9_]*"
    r"|\d+[A-Za-z][A-Za-z0-9_]*"
)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

_CJK_STOP = {
    "怎么", "如何", "什么", "为什么", "哪个", "哪些", "是否", "可以", "能否", "请问",
    "帮我", "我们", "你们", "他们", "这个", "那个", "一下", "看看", "查看", "关于",
    "问题", "情况", "原因", "处理", "需要", "现在", "已经", "出现", "导致", "影响",
    "以及", "或者", "但是", "如果", "然后", "就是", "还是", "不是", "没有", "有没有",
    "多少", "哪里", "在哪", "这里", "那里", "时候", "之后", "以后", "之前", "开始",
}
_EN_STOP = {
    "the", "and", "for", "with", "that", "this", "from", "how", "what", "why",
    "when", "where", "which", "is", "are", "was", "were", "be", "been", "to",
    "of", "in", "on", "at", "by", "or", "an", "as", "it", "its", "do", "does",
    "did", "not", "no", "if", "then", "than", "can", "could", "should", "would",
    "about", "into", "over", "after", "before", "all", "any", "some", "use",
    "using", "used", "get", "set", "value", "values", "default", "code",
}


def extract_terms(query: str, max_terms: int = 10) -> List[str]:
    """从自然语言问题/检索词中抽取用于代码召回的候选词。

    - 保留原始 ASCII 标识符、错误码、数字、字段名（大小写不敏感检索）
    - 保留中文短语整体 + 2/3 字片段（代码注释/文档/中文文案常含中文）
    - 过滤常见疑问/语气停用词（纯检索噪声，不是意图路由）
    """
    q = str(query or "").strip()
    if not q:
        return []
    out: List[str] = []

    def _add(tok: str) -> None:
        t = str(tok or "").strip()
        if not t:
            return
        low = t.lower()
        if low in out:
            return
        if low in _EN_STOP or t in _CJK_STOP:
            return
        # 太短的中文片段/单字母噪声跳过（数字错误码/单字母+数字保留）
        if len(t) == 1 and not t.isdigit():
            return
        out.append(t)

    # 1) ASCII 标识符 / 错误码 / 数字
    for m in _ASCII_TOKEN_RE.finditer(q):
        tok = m.group(0)
        # 去掉首尾符号
        tok = tok.strip("._-/")
        if not tok:
            continue
        low = tok.lower()
        if low in _EN_STOP:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        if re.match(r"^[vV]\d+\.\d+", tok):
            _add(tok[1:])
            _add(tok)
        else:
            _add(tok)
        if len(out) >= max_terms:
            return out[:max_terms]

    # 2) 中文短语：整段 ≤8 字优先；长短语提取 2/3 字片段
    for m in _CJK_RUN_RE.finditer(q):
        run = m.group(0)
        if run in _CJK_STOP:
            continue
        if len(run) <= 8:
            _add(run)
            if len(out) >= max_terms:
                return out[:max_terms]
        # 生成 2-3 字片段（按出现顺序，过滤停用词）
        for size in (2, 3):
            if len(run) < size:
                continue
            for i in range(0, len(run) - size + 1):
                seg = run[i:i + size]
                if seg in _CJK_STOP:
                    continue
                if len(seg) == 2 and seg[0] == seg[1]:
                    continue
                _add(seg)
                if len(out) >= max_terms:
                    return out[:max_terms]
    return out[:max_terms]


def score_text_match(text: str, terms: Iterable[str]) -> Tuple[float, int]:
    """返回 (score, 命中不同词数)。"""
    low = str(text or "").lower()
    if not low:
        return 0.0, 0
    score = 0.0
    matched = 0
    for t in terms or []:
        tl = str(t or "").lower()
        if not tl:
            continue
        if tl in low:
            matched += 1
            # 长词/标识符命中权重更高
            score += 1.0 + min(3.0, len(tl) / 4.0)
    return score, matched


def query_terms_overlap(a: str, b: str) -> float:
    ta, tb = set(extract_terms(a, 12)), set(extract_terms(b, 12))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, min(len(ta), len(tb)))
