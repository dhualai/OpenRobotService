"""插件工作区：模板脚手架 + 受沙箱约束的文件读写。"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Dict, List

from .catalog_store import CATALOG_SCHEMA_VERSION, latest_version
from .config import CATALOG_VERSIONS_DIR, TEMPLATE_DIR

PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,39}$")
_IGNORE_DIRS = {"__pycache__", ".pytest_cache", ".git", "_agent_run", "dist"}


def _is_ignored(path: Path, root: Path) -> bool:
    rel_parts = path.relative_to(root).parts
    return any(part in _IGNORE_DIRS for part in rel_parts if part)


class Workspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ---------- path safety ----------
    def resolve(self, rel: str) -> Path:
        if not rel or not str(rel).strip():
            raise ValueError("路径不能为空")
        p = Path(str(rel).strip())
        if p.is_absolute():
            raise ValueError(f"不允许绝对路径: {rel}")
        full = (self.root / p).resolve()
        if full != self.root and self.root not in full.parents:
            raise ValueError(f"路径越界（只能访问插件目录内）: {rel}")
        return full

    def rel(self, full: Path) -> str:
        return full.relative_to(self.root).as_posix()

    # ---------- scaffold ----------
    def is_scaffolded(self) -> bool:
        return (self.root / "manifest.json").exists()

    def scaffold(self, *, plugin_id: str, name: str, description: str,
                 plugin_type: str, skill_version: str, model: str,
                 template_dir: Path | None = None,
                 usp_version: str | None = None,
                 catalog_version: str = CATALOG_SCHEMA_VERSION) -> List[str]:
        plugin_id = (plugin_id or "").strip()
        if not PLUGIN_ID_RE.match(plugin_id):
            raise ValueError(
                "plugin_id 非法：需小写字母/数字/-/_，3-40 位，以字母或数字开头"
            )
        if plugin_type not in ("service", "hook"):
            raise ValueError("plugin_type 目前只支持 service / hook")
        if self.is_scaffolded():
            raise ValueError("工作区已经生成过 manifest.json，不能重复 scaffold；直接读写文件即可")
        template_dir = Path(template_dir or TEMPLATE_DIR)
        if not template_dir.exists():
            raise ValueError(f"模板目录不存在: {template_dir}")
        existing = [p for p in self.root.rglob("*") if p.is_file() and not _is_ignored(p, self.root)]
        if existing:
            raise ValueError(
                "工作区非空，不能 scaffold；请换空的 --out 目录（现有文件: "
                + ", ".join(self.rel(p) for p in existing[:5]) + "）"
            )
        resolved_usp_version = (usp_version or "").strip() or latest_version(CATALOG_VERSIONS_DIR) or ""
        replacements: Dict[str, str] = {
            "__PLUGIN_ID__": plugin_id,
            "__PLUGIN_NAME__": name.strip() or plugin_id,
            "__PLUGIN_DESCRIPTION__": description.strip(),
            "__PLUGIN_TYPE__": plugin_type,
            "__SKILL_VERSION__": skill_version,
            "__MODEL__": model or "unknown",
            "__USP_VERSION__": resolved_usp_version,
            "__CATALOG_VERSION__": catalog_version,
        }
        shutil.copytree(
            template_dir, self.root, dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
        )
        for p in self.root.rglob("*"):
            if p.is_file() and p.suffix in (".json", ".py", ".md", ".txt"):
                text = p.read_text(encoding="utf-8")
                new = text
                for k, v in replacements.items():
                    new = new.replace(k, v)
                if new != text:
                    p.write_text(new, encoding="utf-8")
        return self.list_files()

    # ---------- files ----------
    def list_files(self) -> List[str]:
        out: List[str] = []
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and not _is_ignored(p, self.root):
                out.append(self.rel(p))
        return out

    def list_entries(self) -> List[dict]:
        entries = []
        for rel in self.list_files():
            full = self.root / rel
            entries.append({"path": rel, "bytes": full.stat().st_size})
        return entries

    def read_file(self, rel: str, max_chars: int = 30000) -> str:
        full = self.resolve(rel)
        if not full.exists() or not full.is_file():
            raise ValueError(f"文件不存在: {rel}")
        text = full.read_text(encoding="utf-8", errors="replace")
        if len(text) > max_chars:
            return text[:max_chars] + f"\n...（已截断，原文 {len(text)} 字符）"
        return text

    def write_file(self, rel: str, content: str) -> int:
        full = self.resolve(rel)
        if full.is_dir():
            raise ValueError(f"目标是目录，不能写文件: {rel}")
        full.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else str(content)
        full.write_text(text, encoding="utf-8")
        return len(text)
