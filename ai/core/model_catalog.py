# -*- coding: utf-8 -*-
"""型号目录召回：把查询里的车型/型号（前缀，如 XP1 → XP1201/XP1151…）对到产品目录文件。

背景：产品目录（kb/company/product_catalog/*.md，66 款车型平铺）在 company 域里
只是大量文档中的一份。用户用不完整型号提问（「XP1的通道要求」）时，稠密/稀疏检索
会被手册、工单等噪音淹没（实测 dense top8 无一条产品目录、sparse top8 第一条是
汇总目录 index.md + 工单经验），产品页进不了精排池 → 回答只能拿国标安全规范凑。
这里只做确定性的型号匹配（不做语义猜测），召回交给 Qdrant 的 source_file 定向
过滤 + 原有 rerank。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# 型号 token：2-5 个字母 + 可选连字符 + 1-6 位数字 + 可选尾字母（XP1 / XP1201 /
# XCS101U / XPL201T / XQE122 / XQE-122）。前后不能紧贴字母数字，中文可紧邻。
_MODEL_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,5}-?\d{1,6}[A-Za-z]?)(?![A-Za-z0-9])")

# product_catalog 目录 → (mtime, [文件名 stem...]) 缓存
_CATALOG_CACHE: Dict[str, Tuple[float, List[str]]] = {}


def _norm(value: str) -> str:
    """型号归一化（仅比较用）：去分隔符 + 大写。XTD-H30 → XTDH30。"""
    return re.sub(r"[^A-Za-z0-9]", "", value or "").upper()


def _catalog_dir(kb_root: Optional[Path] = None) -> Path:
    if kb_root is not None:
        return Path(kb_root) / "company" / "product_catalog"
    from ai.config import _KB_DIR
    return _KB_DIR / "company" / "product_catalog"


def list_catalog_models(kb_root: Optional[Path] = None) -> List[str]:
    """列出产品目录里的车型文件名（不含 index）。目录变更自动失效缓存。"""
    d = _catalog_dir(kb_root)
    try:
        mtime = d.stat().st_mtime
    except OSError:
        return []
    key = str(d)
    cached = _CATALOG_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        models = [p.stem for p in sorted(d.glob("*.md")) if p.stem.lower() != "index"]
    except OSError:
        models = []
    _CATALOG_CACHE[key] = (mtime, models)
    return models


def extract_model_tokens(query: str) -> List[str]:
    """从查询里抽型号 token（归一化大写）。没有命中形态时返回空列表。"""
    out: List[str] = []
    for m in _MODEL_TOKEN_RE.finditer(query or ""):
        tok = _norm(m.group(1))
        if tok and tok not in out:
            out.append(tok)
    return out


def match_catalog_models(query: str, kb_root: Optional[Path] = None) -> List[str]:
    """查询 → 命中的产品目录车型文件名（按目录顺序）。

    规则：
    - token 与车型号完全相等 → 只取该车型（XPL201 不会带出 XPL201P/T）。
    - token 只是前缀（XP1 / XCS101）→ 取车型号以它开头的所有车型
      （XP1 → XP1151 / XP1152 / XP1153 / XP1201），最少 3 个字符防误匹配。
    - 兜底：查询文本里直接出现完整车型号（含 XTD-H30 / UHX-01 这类带连字符的）。
    """
    models = list_catalog_models(kb_root)
    if not models:
        return []
    normed = [(_norm(m), m) for m in models]
    result: List[str] = []

    def add(name: str) -> None:
        if name not in result:
            result.append(name)

    for tok in extract_model_tokens(query):
        exact = [raw for n, raw in normed if n == tok]
        if exact:
            for raw in exact:
                add(raw)
            continue
        if len(tok) < 3:
            continue
        for n, raw in normed:
            if len(n) > len(tok) and n.startswith(tok):
                add(raw)

    # 带连字符/特殊写法的完整型号（token 正则抽不出来的，如 XTD-H30）
    qn = _norm(query)
    for n, raw in normed:
        if len(n) >= 4 and n in qn:
            add(raw)
    return result


def catalog_source_files(models: List[str]) -> List[str]:
    """车型文件名 → company 域 payload.source_file 过滤值。"""
    return [f"product_catalog/{m}.md" for m in models]
