"""现场日志回灌给模型之前的脱敏。

口径对齐 `capabilities/tools/project_info.py`：口令、token、密钥、手机号、邮箱不进文本。
刻意**不动**内网 IP / 端口 / 车号 / 任务号：排查网络与调度问题要用，且它们不是凭据。

只做行内替换，保留键名，让模型仍能看出「这里有个 password 字段，值被隐藏了」。
"""
from __future__ import annotations

import re
from typing import Iterable, List, Tuple

_KEY = r"(?:password|passwd|pwd|(?:client[_-]?)?secret|(?:(?:access|refresh|id|auth)[_-]?)?token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential)"

# key=value / key: value / "key": "value"（值取到空白、引号、逗号、分号、右括号为止）
_QUOTED_KV = re.compile(rf"""(?i)(\b{_KEY}[\w-]*["']?\s*[:=]\s*)(["'])([^\r\n]*?)\2""")
_KV = re.compile(rf"(?i)(\b{_KEY}[\w-]*[\"']?\s*[:=]\s*[\"']?)([^\s\"',;}}\]]+)")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_URL_CRED = re.compile(r"(://[^/\s:@]+:)([^/\s@]+)(@)")
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
_PHONE = re.compile(r"(?<![\d.])1[3-9]\d{9}(?![\d.])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

MASK = "***"


def redact_text(text: str) -> Tuple[str, int]:
    """返回 (脱敏后文本, 命中次数)。次数只用于上报「已脱敏 N 处」，不含原值。"""
    if not text:
        return text or "", 0
    n = 0

    def _sub(pattern, repl, s):
        nonlocal n
        s, k = pattern.subn(repl, s)
        n += k
        return s

    out = _sub(_PRIVATE_KEY, "[已隐藏私钥]", text)
    out = _sub(_URL_CRED, rf"\g<1>{MASK}\g<3>", out)
    out = _sub(_BEARER, lambda m: f"{m.group(1)} {MASK}", out)
    out = _sub(_QUOTED_KV, rf"\g<1>\g<2>{MASK}\g<2>", out)
    out = _sub(_KV, rf"\g<1>{MASK}", out)
    out = _sub(_EMAIL, "[邮箱]", out)
    out = _sub(_PHONE, "[手机号]", out)
    return out, n


def redact_entries(entries: Iterable[str]) -> Tuple[List[str], int]:
    clean, total = [], 0
    for e in entries:
        s, k = redact_text(e)
        clean.append(s)
        total += k
    return clean, total
