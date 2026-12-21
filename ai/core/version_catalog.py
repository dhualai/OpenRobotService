# -*- coding: utf-8 -*-
"""版本历史定向召回：查询里的版本号（v2.8.3 / 2.9.0 …）→ 对应版本历史文件。

背景：`team/USP/release_notes/版本历史/` 下有 79 篇文档（76 篇一版本一文件 +
速览索引 / 版本号速查 / 功能首次支持版本索引）。用户问「v2.8.3 修复了哪些问题」
时，稠密/稀疏 top4 候选被「USP版本号速查.md」的版本短句占满（它拆成 76 个
一行 chunk，标题就是 `v2.8.3（2026-09-18）`），详细版历史页（单个长 chunk）
进不了精排池，只能答出「新增 10 项、修复 33 个问题」这种汇总句。
这里按版本号确定性匹配 `* vX 功能与问题.md`，带 source_file 过滤做定向召回，
结果放进精排池（是否进 prompt 仍由 reranker 决定）。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional

_VERSION_FILE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}\s+[vV](\d+\.\d+(?:\.\d+)?)(?:\s+\S+)?\s*功能与问题\.md$"
)
_VERSION_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])[vV]?(\d+\.\d+(?:\.\d+)?)(?![A-Za-z0-9])")

_CACHE: Dict[str, tuple] = {}


def _history_dir(kb_root: Optional[Path] = None) -> Path:
    if kb_root is not None:
        return Path(kb_root) / "team" / "USP" / "release_notes" / "版本历史"
    from ai.config import _KB_DIR
    return _KB_DIR / "team" / "USP" / "release_notes" / "版本历史"


def list_release_versions(kb_root: Optional[Path] = None) -> Dict[str, str]:
    """扫描版本历史目录 → {版本号: 域内相对路径(team 域的 source_file)}。"""
    d = _history_dir(kb_root)
    try:
        mtime = d.stat().st_mtime
    except OSError:
        return {}
    key = str(d)
    cached = _CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    out: Dict[str, str] = {}
    try:
        for p in sorted(d.glob("*.md")):
            m = _VERSION_FILE_RE.match(p.name)
            if not m:
                continue
            out[m.group(1)] = f"USP/release_notes/版本历史/{p.name}"
    except OSError:
        out = {}
    _CACHE[key] = (mtime, out)
    return out


def extract_version_tokens(query: str) -> List[str]:
    """从查询中抽版本号 token（保持出现顺序、去重）。"""
    out: List[str] = []
    for m in _VERSION_TOKEN_RE.finditer(query or ""):
        tok = m.group(1)
        if tok and tok not in out:
            out.append(tok)
    return out


def match_release_versions(query: str, kb_root: Optional[Path] = None) -> List[str]:
    """查询 → 命中的版本号（仅返回 KB 版本历史里真实存在的版本）。"""
    versions = list_release_versions(kb_root)
    if not versions:
        return []
    hits: List[str] = []
    for tok in extract_version_tokens(query):
        if tok in versions and tok not in hits:
            hits.append(tok)
    return hits


def version_source_files(versions: List[str], kb_root: Optional[Path] = None) -> List[str]:
    map_ = list_release_versions(kb_root)
    return [map_[v] for v in versions if v in map_]
