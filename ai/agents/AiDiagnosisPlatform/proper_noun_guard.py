# -*- coding: utf-8 -*-
"""用户原话专有名词保真校验（工单 1615 实锤）。

生产现象（2026-12-21）：用户原话「工单怎么操作，提单给耿洪秀小号」，模型推理
（reasoning_content）里写的也是「耿洪秀小号」，最终回答正文却写成「龚洪秀小号」
（同一回复 3 处）。人员表查询/输入/后处理都没有问题，是模型生成时的形近字写错。

本模块做两层兜底：
  1. 每轮回答开始前用轻量意图模型从「本轮用户原话」抽取必须原样保留的专有名词
     （人名、账号、品牌、车型/型号、产品/项目名、错误码、编号）；抽取词必须
     逐字出现在用户原话里，否则丢弃（反幻觉闸门）。抽取与规划/检索并发，
     不阻塞正常链路；超时/失败静默降级为空列表。
  2. 回答 token 流和最终落库文本经过 ProperNounGuard：遇到与受保护专有名词
     仅差一个字的疑似错写（如 耿→龚），改回用户原话写法。只对长度 ≥3 的
     中文专有名词、长度 ≥4 且同时含字母和数字的型号/编号做模糊纠正；2 字词
     误伤面太大，只靠 prompt 约束原样照抄。
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Iterable, List, Optional, Sequence, Tuple

from ai.core.logging import get_logger

logger = get_logger("AI")

# 给各回答 prompt 复用的统一规则（抽象表述，不放具体姓名/型号示例——
# flash 会把示例逐字抄进输出）。
PROPER_NOUN_PROMPT_RULE = (
    "- 🔴 用户原话中出现的人名、账号、品牌、车型/型号、编号等专有名词，"
    "回答中必须逐字照抄用户原话写法，禁止改写成同音字、形近字或自行纠正替换\n"
)

_TERM_MIN_LEN = 2
_TERM_MAX_LEN = 40
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_ASCII_WORD_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _is_cjk(ch: str) -> bool:
    return bool(ch) and bool(_CJK_RE.match(ch))


def _has_meaningful_char(term: str) -> bool:
    return any(ch.isalnum() or _is_cjk(ch) for ch in term)


def _normalize_terms(terms: Iterable[str]) -> Tuple[str, ...]:
    """去空/去重/排序（长词优先，避免短词抢先匹配长词内部）。"""
    seen = set()
    out: List[str] = []
    for raw in terms or ():
        if not isinstance(raw, str):
            continue
        term = raw.strip().strip("\"'`“”‘’「」『』")
        if not (_TERM_MIN_LEN <= len(term) <= _TERM_MAX_LEN):
            continue
        if not _has_meaningful_char(term):
            continue
        if term in seen:
            continue
        seen.add(term)
        out.append(term)
    out.sort(key=len, reverse=True)
    return tuple(out)


def parse_extracted_terms(raw: str, query: str) -> List[str]:
    """解析 LLM 抽词输出，并用「原话逐字出现」闸门过滤。

    抽取器偶尔会把词改写/补全/纠错（如原话写错字时擅自改成它认为正确的写法），
    不在用户原话里的词一律拒收——保护词只认用户自己说的原文。
    """
    if not raw or not query:
        return []
    text = str(raw).strip()
    m = re.search(r"\[[\s\S]*\]", text)
    if m:
        text = m.group(0)
    candidates: List[str] = []
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("terms") or data.get("proper_nouns") or []
        if isinstance(data, list):
            candidates = [str(x) for x in data if isinstance(x, (str, int))]
    except Exception:
        # 解析失败时退化为逐行/按分隔符拆分，仍走原话闸门
        for part in re.split(r"[\n\r,，;；]+", text):
            val = part.strip().strip("-*• ")
            val = re.sub(r"^\d+[.、]\s*", "", val)
            if val:
                candidates.append(val)
    kept: List[str] = []
    for term in candidates:
        clean = str(term).strip().strip("\"'`“”‘’「」『』")
        if not (_TERM_MIN_LEN <= len(clean) <= _TERM_MAX_LEN):
            continue
        if clean in query and clean not in kept:
            kept.append(clean)
    return sorted(kept, key=len, reverse=True)


async def extract_protected_terms(
    query: str,
    llm_client=None,
    timeout: float = 2.0,
) -> List[str]:
    """从用户原话抽取受保护专有名词；任何失败返回 []（不阻断回答）。"""
    q = (query or "").strip()
    if not q:
        return []
    try:
        client = llm_client
        if client is None:
            from ai.core import get_intent_client
            client = await get_intent_client()
        out = await asyncio.wait_for(
            client.complete(
                prompt=(
                    "从下面这句用户消息中抽取回答时必须逐字保留的专有名词，"
                    "输出 JSON 字符串数组；没有则输出 []。\n"
                    "只抽取：人名、账号或用户名、品牌、车型或设备型号、产品名、"
                    "项目名、错误码、编号。\n"
                    "不要抽取：通用名词、动词、称呼、时间、普通数值、单字。\n"
                    "每个词必须逐字来自用户消息，不改写、不补全、不纠错，长度至少 2 个字符。\n"
                    f"用户消息：{q}"
                ),
                system_prompt="你是专有名词抽取器，只输出 JSON 字符串数组，不要输出解释。",
                max_tokens=120,
                temperature=0.0,
                thinking=False,
            ),
            timeout=timeout,
        )
        terms = parse_extracted_terms(out or "", q)
        if terms:
            logger.info(f"[noun_guard] 抽取保护词: {terms}")
        return terms
    except asyncio.TimeoutError:
        logger.warning("[noun_guard] 专有名词抽取超时，本轮跳过校验")
        return []
    except Exception as e:  # noqa: BLE001 校验失败不能影响正常问答
        logger.warning(f"[noun_guard] 专有名词抽取失败（跳过校验）: {e}")
        return []


def _fuzzy_mode(term: str) -> Optional[str]:
    """返回可做近似纠错的模式；None 表示只参与精确跳过、不做模糊替换。"""
    cjk_count = sum(1 for ch in term if _is_cjk(ch))
    if cjk_count >= 2 and len(term) >= 3:
        return "cjk"
    if (
        len(term) >= 4
        and term.isascii()
        and _ASCII_WORD_RE.match(term)
        and any(ch.isalpha() for ch in term)
        and any(ch.isdigit() for ch in term)
    ):
        return "ascii"
    return None


class ProperNounGuard:
    """流式/全文通用的专有名词纠错器。

    - feed(chunk) 返回当前可安全输出的前缀（尾部保留 max_len 个字符防跨块漏判）
    - flush() 在流结束时吐出剩余字符
    - fix_text(text) 一次性纠正整段文本（幂等）
    """

    def __init__(self, terms: Sequence[str]):
        self.terms = _normalize_terms(terms)
        self._fuzzy: List[Tuple[str, str]] = []
        for term in self.terms:
            mode = _fuzzy_mode(term)
            if mode:
                self._fuzzy.append((term, mode))
        self._max_len = max((len(t) for t in self.terms), default=0) if self._fuzzy else 0
        self._buf = ""
        self._last_char = ""
        self.replacements: List[Tuple[str, str]] = []

    @property
    def active(self) -> bool:
        return bool(self._fuzzy)

    def _variant_ok(self, cand: str, term: str, mode: str, prev_char: str, next_char: str) -> bool:
        if len(cand) != len(term) or cand == term:
            return False
        diff_idx = -1
        for i, (a, b) in enumerate(zip(cand, term)):
            if a != b:
                if diff_idx != -1:
                    return False
                diff_idx = i
        if diff_idx == -1:
            return False
        ca, cb = cand[diff_idx], term[diff_idx]
        if mode == "cjk":
            return _is_cjk(ca) and _is_cjk(cb)
        # ascii 型号/编号：只接受字母/数字之间的单字符写错，且必须按整词边界匹配
        if not (ca.isascii() and ca.isalnum() and cb.isascii() and cb.isalnum()):
            return False
        if prev_char and prev_char.isascii() and (prev_char.isalnum() or prev_char in "_"):
            return False
        if next_char and next_char.isascii() and (next_char.isalnum() or next_char in "_"):
            return False
        return True

    def _match_at(self, buf: str, prev_char: str, final: bool) -> Optional[Tuple[str, int]]:
        """buf 开头若命中受保护词/近似错写，返回 (正确写法, 消耗长度)。"""
        for term in self.terms:
            if buf.startswith(term):
                return term, len(term)
        for term, mode in self._fuzzy:
            L = len(term)
            if len(buf) < L:
                continue
            if not final and len(buf) == L:
                # ASCII 词还需要看后一个字符确认整词边界
                continue
            cand = buf[:L]
            next_char = buf[L] if len(buf) > L else ""
            if self._variant_ok(cand, term, mode, prev_char, next_char):
                self.replacements.append((cand, term))
                return term, L
        return None

    def _drain(self, final: bool) -> str:
        if not self.active:
            self._buf = ""
            return ""
        out: List[str] = []
        while self._buf:
            if not final and len(self._buf) <= self._max_len:
                break
            prev_char = out[-1][-1] if out else self._last_char
            hit = self._match_at(self._buf, prev_char, final)
            if hit:
                corrected, consumed = hit
                out.append(corrected)
                self._buf = self._buf[consumed:]
            else:
                out.append(self._buf[0])
                self._buf = self._buf[1:]
        if out:
            self._last_char = out[-1][-1] if out[-1] else self._last_char
        return "".join(out)

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        if not self.active:
            return chunk
        self._buf += chunk
        return self._drain(final=False)

    def flush(self) -> str:
        if not self.active:
            self._buf = ""
            return ""
        return self._drain(final=True)

    def fix_text(self, text: str) -> str:
        """整段文本纠正（幂等；不改变本流式实例的内部缓冲）。"""
        if not text or not self.active:
            return text
        tmp = ProperNounGuard(self.terms)
        fixed = tmp.feed(text) + tmp.flush()
        self.replacements.extend(tmp.replacements)
        return fixed
