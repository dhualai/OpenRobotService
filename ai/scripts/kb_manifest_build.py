# -*- coding: utf-8 -*-
"""生成知识库文档清单 kb/_meta/kb_manifest.json。

- 扫描 kb/{team,company,industry}/**/*.md，按 ai/core/kb_taxonomy.py 规则推断
  doc_type / module，填默认 applicable_version / owner
- 如需人工覆盖某篇文档的元数据，写在 kb/_meta/kb_overrides.json：
    {"team/USP/x.md": {"doc_type": "...", "module": "...", "applicable_version": "..."}}
- 入库（kb_markdown.parse → to_chunk）读取清单写进 Qdrant payload；kb_lint 也用清单做校验。

用法：
    python ai/scripts/kb_manifest_build.py [--kb-root D:/Code/OpenRobotService_Data/kb]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ai.core.kb_taxonomy import (  # noqa: E402
    DEFAULT_APPLICABLE_VERSION, DEFAULT_OWNER, SUB_DOMAIN_LABELS,  # noqa: F401
    infer_doc_type, infer_module, load_manifest,
)

DOMAINS = ("team", "company", "industry")
DEFAULT_KB = Path(r"D:/Code/OpenRobotService_Data/kb")


def _frontmatter(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return {}
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    try:
        import yaml
        data = yaml.safe_load(text[3:end])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def build_manifest(kb_root: Path) -> dict:
    existing = load_manifest(kb_root) or {}
    defaults = dict(existing.get("defaults") or {})
    defaults.setdefault("applicable_version", DEFAULT_APPLICABLE_VERSION)
    defaults.setdefault("owner", DEFAULT_OWNER)
    overrides = {}
    ov_path = kb_root / "_meta" / "kb_overrides.json"
    if ov_path.is_file():
        try:
            overrides = json.loads(ov_path.read_text(encoding="utf-8")) or {}
        except Exception:
            overrides = {}

    files: dict[str, dict] = {}
    for dom in DOMAINS:
        d = kb_root / dom
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.md")):
            rel = p.relative_to(kb_root).as_posix()
            sf = p.relative_to(d).as_posix()
            fm = _frontmatter(p) if "diagnosis_cards" in rel or p.name.lower().startswith("kb-") else {}
            doc_type = infer_doc_type(dom, sf, fm)
            module = infer_module(dom, sf, fm)
            entry = {
                "doc_type": doc_type,
                "module": module,
                "applicable_version": defaults["applicable_version"],
                "owner": defaults["owner"],
            }
            if rel in overrides and isinstance(overrides[rel], dict):
                entry.update({k: v for k, v in overrides[rel].items() if k in entry})
            files[rel] = entry
    return {
        "schema": 1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "defaults": defaults,
        "files": files,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb-root", type=Path, default=DEFAULT_KB)
    args = ap.parse_args()
    kb_root = args.kb_root
    manifest = build_manifest(kb_root)
    out = kb_root / "_meta" / "kb_manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=False) + "\n",
                   encoding="utf-8")
    types = Counter(v["doc_type"] for v in manifest["files"].values())
    print(f"manifest -> {out}  files={len(manifest['files'])}")
    for k, n in types.most_common():
        print(f"  {k:22s} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
