#!/usr/bin/env python3
"""生成 release_manifest.json 与异常报告。

用法：
  CODE_INTEL_HOME=/data/apps/openrobot-code-mirror python ai/scripts/code_intel/build_manifest.py
  python ai/scripts/code_intel/build_manifest.py --repos-dir D:/Code/USP --skip-patch-changes
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai.core.code_intel.manifest_builder import ManifestBuilder, write_manifest_outputs
from ai.core.code_intel.settings import manifest_path, repos_dir, report_path


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build release_manifest.json from local git mirrors")
    ap.add_argument("--repos-dir", default="", help="git 镜像目录（默认 CODE_INTEL_REPOS_DIR / CODE_INTEL_HOME）")
    ap.add_argument("--out", default="", help="输出清单路径（默认 manifest/release_manifest.json）")
    ap.add_argument("--report", default="", help="输出异常报告路径")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--skip-patch-changes", action="store_true",
                    help="跳过补丁 base..patch 提交/文件摘要（本地快速验证用；正式生成不建议）")
    args = ap.parse_args(argv)
    rd = Path(args.repos_dir) if args.repos_dir else repos_dir()
    out = Path(args.out) if args.out else manifest_path()
    rp = Path(args.report) if args.report else report_path()
    print(f"[build_manifest] repos_dir={rd}", flush=True)
    builder = ManifestBuilder(rd, max_workers=args.workers,
                              compute_patch_changes=not args.skip_patch_changes,
                              log=lambda m: print(m, flush=True))
    manifest, report = builder.build()
    write_manifest_outputs(manifest, report, out, rp)
    print(f"[build_manifest] versions={len(manifest)} formal={report.get('formal_version_count')} "
          f"patch={report.get('patch_version_count')} latest={report.get('latest_release')} "
          f"elapsed={report.get('elapsed_s')}s", flush=True)
    print(f"[build_manifest] manifest={out} report={rp}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
