#!/usr/bin/env python3
"""构建版本化事实索引 facts_index.json（默认最新正式版，可指定多个版本）。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai.core.code_intel.facts_index import build_facts_index
from ai.core.code_intel.settings import facts_index_path, manifest_path, repos_dir


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build code facts index for selected release versions")
    ap.add_argument("--manifest", default="", help="release_manifest.json 路径")
    ap.add_argument("--repos-dir", default="", help="git 镜像目录")
    ap.add_argument("--out", default="", help="facts_index.json 输出路径")
    ap.add_argument("--versions", default="", help="逗号分隔版本号；默认最新正式版")
    args = ap.parse_args(argv)
    versions = [x.strip() for x in args.versions.split(",") if x.strip()] or None
    payload = build_facts_index(
        manifest_path=Path(args.manifest) if args.manifest else manifest_path(),
        repos_dir=Path(args.repos_dir) if args.repos_dir else repos_dir(),
        out_path=Path(args.out) if args.out else facts_index_path(),
        versions=versions,
    )
    for ver, vdata in payload["versions"].items():
        print(f"[facts_index] version={ver} facts={len(vdata.get('facts') or [])} "
              f"repos={len(vdata.get('repos') or {})}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
