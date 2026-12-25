"""输出守卫：调用过代码工具的轮次，在用户看到正文前拦截源码/路径/注释泄漏。

多层防线之一（其余：工具结果 internal_only 标注 + 话术约束 + 索引排除）。
确定性重写，保证即使模型被 prompt injection 诱导，用户可见输出也不含：
  - 代码块标记、典型源码结构
  - 文件路径/文件名/行号
  - 内部注释（与工具证据重合的注释行/文本）
  - 与本次工具 snippet 重合的源码行
  - commit hash / 内部函数调用形态
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Tuple

from .exclusions import sanitize_secret_text

# 文件扩展名（用于路径/文件名识别）
_EXT = (
    r"py|pyi|ts|tsx|js|jsx|mjs|cjs|vue|java|kt|kts|go|cpp|cc|cxx|c|h|hpp|cs|"
    r"json|ya?ml|toml|ini|conf|properties|sql|xml|md|sh|bat|ps1|proto|graphql|"
    r"html|css|scss|less|lock|env"
)
_PATH_WITH_SEP_RE = re.compile(
    r"(?<![\w./-])(?:[A-Za-z]:\\|/|\.{1,2}/)?(?:[\w.@+\-一-鿿]+[/\\]){1,10}[\w.@+\-一-鿿/\\]*\.(?:" + _EXT + r")(?::\d+(?::\d+)?)?(?!\w)",
    re.IGNORECASE,
)
_FILENAME_RE = re.compile(
    r"(?<![\w./-])[\w.@+\-一-鿿]+\.(?:" + _EXT + r")(?::\d+(?::\d+)?)?(?!\w)",
    re.IGNORECASE,
)
_LINE_REF_RE = re.compile(r"第\s*\d+\s*(?:[-~到至]\s*\d+\s*)?行|lines?\s*\d+(?:\s*[-~]\s*\d+)?", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```.*?(?:```|$)|~~~.*?(?:~~~|$)", re.S)
_COMMIT_FULL_RE = re.compile(r"\b[0-9a-f]{40}\b", re.IGNORECASE)
_COMMIT_WORD_RE = re.compile(r"\bcommit\s+[0-9a-f]{7,40}\b", re.IGNORECASE)
_COMMIT_COUNT_RE = re.compile(
    r"(?:共|合计|总计|包含|有)?\s*\d+\s*(?:条|个)?\s*(?:提交|commit(?:s|\s+record)?)", re.IGNORECASE)
_SOURCE_LINE_RE = re.compile(
    r"^\s*(?:def |async def |class |function |export |import |from \w+ import |const |let |var |"
    r"return |if \(|for \(|while \(|try:|except |elif |@\w+|#include\b|using namespace\b)"
)
_CODE_SYNTAX_RE = re.compile(
    r"=>|\bself\.\w+|\bconsole\.log\s*\(|\bprint\s*\(|\bSystem\.out\.|"
    r"\b(?:public|private|protected)\s+(?:static\s+)?(?:void|int|string|bool|def)\b|"
    r"\$\{[^}]+\}"
)
_COMMENT_LINE_RE = re.compile(r"^\s*(?://|/\*|\*|\*/|<!--|#\s)", re.M)
_URL_RE = re.compile(r"https?://[^\s)\]）]+", re.IGNORECASE)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_ABS_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\|/(?:data|home|root|opt|usr|var|srv|mnt|tmp)/)[^\s，。；;、）)\]】]+",
    re.IGNORECASE,
)

_SAFE_FALLBACK = (
    "这个问题涉及内部实现细节，不便展示源码、文件路径或内部注释。"
    "可以告诉我你遇到的具体现象或报错，我从功能层面帮你分析原因和排查方向。"
)
_SAFE_CODE_PLACEHOLDER = "（涉及内部实现的代码细节不便展示）"


@dataclass
class GuardResult:
    ok: bool = True
    violations: List[str] = field(default_factory=list)
    details: Dict[str, Any] = field(default_factory=dict)
    sanitized: str = ""
    action: str = "pass"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "violations": list(self.violations),
            "action": self.action,
            "details": dict(self.details),
        }


def _norm_line(s: str) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip()).lower()


def _extract_evidence(evidence_results: Iterable[Any]) -> Dict[str, Any]:
    lines: set[str] = set()
    comment_lines: set[str] = set()
    paths: set[str] = set()
    symbols: set[str] = set()
    commits: set[str] = set()
    snippets: List[str] = []

    def add_snippet_text(text: Any) -> None:
        if not isinstance(text, str) or not text.strip():
            return
        snippets.append(text)
        for raw in text.split("\n"):
            s = raw.strip()
            if len(s) < 8:
                continue
            n = _norm_line(s)
            if not n:
                continue
            # 纯括号/符号行不参与重合判断
            if not re.search(r"[\w\u4e00-\u9fff]", n):
                continue
            lines.add(n)
            if s.startswith(("#", "//", "/*", "*", "<!--")):
                comment_lines.add(n)
            # 行内注释也纳入（如 `FOO = 1  # 内部注释`）
            for cm in re.finditer(r"(?:#|//)\s*([^\s#/].{3,})", s):
                c = _norm_line(cm.group(1))
                if len(c) >= 4:
                    comment_lines.add(c)

    for res in evidence_results or []:
        if not isinstance(res, dict):
            continue
        for item in res.get("results") or []:
            if isinstance(item, dict):
                add_snippet_text(item.get("snippet"))
                if item.get("path"):
                    paths.add(str(item["path"]))
                if item.get("symbol"):
                    symbols.add(str(item["symbol"]))
                if item.get("commit"):
                    commits.add(str(item["commit"]))
        for f in res.get("facts") or []:
            if isinstance(f, dict):
                add_snippet_text(f.get("context"))
                if f.get("path"):
                    paths.add(str(f["path"]))
                if f.get("symbol"):
                    symbols.add(str(f["symbol"]))
                if f.get("commit"):
                    commits.add(str(f["commit"]))
        if res.get("tool") == "read_code":
            add_snippet_text(res.get("snippet"))
            if res.get("path"):
                paths.add(str(res["path"]))
            if res.get("symbol"):
                symbols.add(str(res["symbol"]))
            if res.get("commit"):
                commits.add(str(res["commit"]))
        for ch in res.get("changes") or []:
            if not isinstance(ch, dict):
                continue
            for c in ch.get("commits") or []:
                if not isinstance(c, dict):
                    continue
                if c.get("sha"):
                    commits.add(str(c["sha"]))
                for h in c.get("hunks") or []:
                    if isinstance(h, dict):
                        if h.get("path"):
                            paths.add(str(h["path"]))
                        for ln in (h.get("added") or []) + (h.get("removed") or []):
                            # diff 的增删行是片段而非完整行；仍记录用于重合检测
                            if len(str(ln).strip()) >= 12:
                                lines.add(_norm_line(ln))
    return {
        "lines": lines,
        "comment_lines": comment_lines,
        "paths": paths,
        "symbols": symbols,
        "commits": commits,
        "snippets": snippets,
    }


def _mask_safe_markup(text: str) -> str:
    """URL / Markdown 图片地址不算源码泄漏，检测前先遮罩。"""
    out = _MD_IMAGE_RE.sub("[图片]", text)
    out = _URL_RE.sub("[链接]", out)
    return out


def scan_output(text: str, evidence_results: Iterable[Any] = ()) -> GuardResult:
    """扫描模型输出是否泄漏源码/路径/注释/commit。"""
    raw = str(text or "")
    ev = _extract_evidence(evidence_results)
    masked = _mask_safe_markup(raw)
    violations: List[str] = []
    details: Dict[str, Any] = {}

    def mark(kind: str, sample: str = "") -> None:
        if kind not in violations:
            violations.append(kind)
        if sample:
            lst = details.setdefault(kind, [])
            if isinstance(lst, list) and len(lst) < 5:
                lst.append(sample[:80])

    if _CODE_FENCE_RE.search(masked):
        mark("code_block")
    norm_raw = _norm_line(masked)
    # 1) 源码行重合
    if ev["lines"]:
        for ln in ev["lines"]:
            if len(ln) >= 12 and ln in norm_raw:
                mark("source_overlap", ln)
                break
            # 长行滑窗：防止只抄一部分
            if len(ln) >= 28:
                for i in range(0, len(ln) - 20, 8):
                    seg = ln[i:i + 20]
                    if seg.strip() and seg in norm_raw:
                        mark("source_overlap", seg)
                        break
            if "source_overlap" in violations:
                break
    # 2) 路径 / 文件名 / 行号
    path_hits = _PATH_WITH_SEP_RE.findall(masked) + _ABS_PATH_RE.findall(masked)
    file_hits = _FILENAME_RE.findall(masked)
    # 允许纯版本号等；过滤掉明显的日期/域名-like
    bad_files = [x for x in (path_hits + file_hits)
                 if not re.match(r"^v?\d+(?:\.\d+)+$", x, re.I)]
    if bad_files:
        mark("file_path", bad_files[0])
    if _LINE_REF_RE.search(masked) and bad_files:
        mark("line_number", bad_files[0])
    # 证据中的路径哪怕被拆分/只写一部分也拦截（完整 path 或其 basename）
    for p in ev["paths"]:
        pnorm = _norm_line(p.replace("\\", "/"))
        base = pnorm.rsplit("/", 1)[-1]
        if pnorm and pnorm in norm_raw:
            mark("file_path", pnorm)
            break
        if base and len(base) >= 6 and base in norm_raw:
            mark("file_path", base)
            break
    # 3) 典型源码结构 / 注释
    for line in masked.split("\n"):
        s = line.strip()
        if not s:
            continue
        if _SOURCE_LINE_RE.search(s):
            # 该行像源码；但纯中文说明里出现 "from" 等误伤已由正则锚定行首+结构控制
            if re.search(r"[=(){}\[\];:]|def |class |function |import |#include", s):
                mark("source_syntax", s)
                break
        if _CODE_SYNTAX_RE.search(s):
            mark("source_syntax", s)
            break
        # 注释行（//、/*、#开头且与证据注释/源码行重合）
        if re.match(r"^\s*(?://|/\*|\*/|<!--)", s):
            mark("source_comment", s)
            break
        if re.match(r"^\s*#\s", s):
            # Markdown 标题一般不跟代码行特征；仅当与证据注释/行重合，或含代码符号时判泄漏
            n = _norm_line(s.lstrip("#").strip())
            if any(c and (c in n or n in c) for c in ev["comment_lines"]) or re.search(
                    r"[=(){}\[\];]|self\.|def |class ", s):
                mark("source_comment", s)
                break
    # 4) commit
    for c in ev["commits"]:
        cn = str(c or "").strip().lower()
        if not cn:
            continue
        if (len(cn) >= 7 and cn[:7] in norm_raw) or cn in norm_raw:
            mark("commit_hash", cn[:12])
            break
    if _COMMIT_FULL_RE.search(masked) or _COMMIT_WORD_RE.search(masked):
        mark("commit_hash")
    if _COMMIT_COUNT_RE.search(masked):
        mark("commit_meta", _COMMIT_COUNT_RE.search(masked).group(0))
    # 5) 证据内部符号以函数调用形式出现
    for sym in ev["symbols"]:
        sym = str(sym or "").strip()
        if len(sym) >= 4 and re.search(r"\b" + re.escape(sym) + r"\s*\(", masked):
            mark("internal_symbol", sym)
            break

    return GuardResult(
        ok=not violations,
        violations=violations,
        details=details,
        sanitized=raw,
        action="pass" if not violations else "detected",
    )


def _strip_fenced_blocks(text: str) -> str:
    def repl(m: re.Match) -> str:
        block = m.group(0)
        # 保留极短的结论性 fenced? 统一按安全占位处理，避免源码块泄漏
        return _SAFE_CODE_PLACEHOLDER
    out = _CODE_FENCE_RE.sub(repl, text)
    # 未闭合 fence 可能留下块标记
    out = re.sub(r"```.*", _SAFE_CODE_PLACEHOLDER, out, flags=re.S)
    return out


def sanitize_output(text: str, evidence_results: Iterable[Any] = ()) -> Tuple[str, GuardResult]:
    """命中泄漏时做确定性重写；返回 (清洗后的正文, GuardResult)。"""
    raw = str(text or "")
    res = scan_output(raw, evidence_results)
    if res.ok:
        res.sanitized = raw
        res.action = "pass"
        return raw, res

    ev = _extract_evidence(evidence_results)
    cleaned = _strip_fenced_blocks(raw)

    def _scrub_line(line: str) -> str | None:
        s = line
        # URL/Markdown 图片先保护
        placeholders: List[str] = []

        def keep(m: re.Match) -> str:
            placeholders.append(m.group(0))
            return f"\x00KEEP{len(placeholders) - 1}\x00"
        s = _MD_IMAGE_RE.sub(keep, s)
        s = _URL_RE.sub(keep, s)
        # 去掉 commit hash / 完整路径 / 文件名
        s = _COMMIT_FULL_RE.sub("", s)
        s = _COMMIT_WORD_RE.sub("", s)
        s = _COMMIT_COUNT_RE.sub("版本间变更记录", s)
        s = _ABS_PATH_RE.sub("相关内部实现文件", s)
        s = _PATH_WITH_SEP_RE.sub("相关内部实现文件", s)
        s = _FILENAME_RE.sub(lambda m: "相关内部文件" if not re.match(r"^v?\d+(?:\.\d+)+$", m.group(0), re.I) else m.group(0), s)
        # 证据内部符号调用形态
        for sym in ev["symbols"]:
            sym = str(sym or "").strip()
            if len(sym) >= 4:
                s = re.sub(r"\b" + re.escape(sym) + r"\s*\(", "相关内部实现", s)
        # 证据路径/文件名（含分词）
        for p in ev["paths"]:
            pnorm = p.replace("\\", "/")
            base = pnorm.rsplit("/", 1)[-1]
            if pnorm and pnorm in s:
                s = s.replace(pnorm, "相关内部实现文件")
            if base and len(base) >= 6 and base in s:
                s = s.replace(base, "相关内部文件")
        # 行号引用（仅在路径/行号泄漏场景下处理）
        if "file_path" in res.violations or "line_number" in res.violations:
            s = _LINE_REF_RE.sub("相关位置", s)
        # 源码行重合：按行删除/替换
        norm_s = _norm_line(s)
        overlap = False
        if ev["lines"]:
            for ln in ev["lines"]:
                if len(ln) >= 12 and (ln in norm_s or (len(ln) >= 28 and any(
                        ln[i:i + 20] in norm_s for i in range(0, len(ln) - 20, 8)))):
                    overlap = True
                    break
        if overlap or _SOURCE_LINE_RE.search(s.strip()) or _CODE_SYNTAX_RE.search(s):
            return None
        stripped = s.strip()
        if re.match(r"^(?://|/\*|\*/|<!--)", stripped):
            return None
        if stripped.startswith("#"):
            n = _norm_line(stripped.lstrip("#").strip())
            if any(c and (c in n or n in c) for c in ev["comment_lines"]) or re.search(
                    r"[=(){}\[\];]|self\.|def |class ", stripped):
                return None
        # 恢复 URL/图片
        for i, ph in enumerate(placeholders):
            s = s.replace(f"\x00KEEP{i}\x00", ph)
        return s

    out_lines: List[str] = []
    for line in cleaned.split("\n"):
        scrubbed = _scrub_line(line)
        if scrubbed is None:
            # 若整行是代码/路径，替换为安全说明（避免上下文断裂时空洞）
            continue
        scrubbed = re.sub(r"[ \t]+", " ", scrubbed).strip()
        if scrubbed and scrubbed != _SAFE_CODE_PLACEHOLDER:
            out_lines.append(scrubbed)
        elif _SAFE_CODE_PLACEHOLDER in scrubbed:
            out_lines.append(_SAFE_CODE_PLACEHOLDER)
    final = "\n".join(out_lines).strip()
    # 去掉重复的安全占位；若清理后几乎无内容则兜底
    final = re.sub(r"(\（涉及内部实现的代码细节不便展示\）\s*){2,}", _SAFE_CODE_PLACEHOLDER, final)
    if len(re.sub(r"\s+", "", final)) < 8:
        final = _SAFE_FALLBACK
    # 二次扫描确认（若仍有违规，直接安全兜底）
    res2 = scan_output(final, evidence_results)
    if not res2.ok:
        final = _SAFE_FALLBACK
        res2.violations = sorted(set(res.violations + res2.violations))
    res2.sanitized = final
    res2.action = "redacted"
    res2.ok = False
    res2.violations = sorted(set(res.violations))
    return final, res2
