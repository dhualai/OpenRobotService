"""Skill 读取（SKILL.md + references 作为统一事实源）。"""
from __future__ import annotations

from pathlib import Path
from typing import List

from .config import SKILL_DIR, skill_version

SKILL_FILE = SKILL_DIR / "SKILL.md"
REFERENCES_DIR = SKILL_DIR / "references"


def load_skill_text() -> str:
    return SKILL_FILE.read_text(encoding="utf-8")


def list_references() -> List[str]:
    if not REFERENCES_DIR.exists():
        return []
    return sorted(p.name for p in REFERENCES_DIR.glob("*.md"))


def read_reference(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        raise ValueError("缺少 reference 名称")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("非法的 reference 名称")
    if not raw.endswith(".md"):
        raw += ".md"
    p = REFERENCES_DIR / raw
    if not p.exists():
        raise ValueError(f"reference 不存在: {raw}（可用: {', '.join(list_references())}）")
    return p.read_text(encoding="utf-8")


def current_version() -> str:
    return skill_version()
