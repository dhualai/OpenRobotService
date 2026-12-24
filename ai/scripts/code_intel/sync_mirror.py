#!/usr/bin/env python3
"""增量同步本地代码镜像 + 重生成清单/事实索引（服务器运维用）。

- 只对已存在的镜像仓库执行 `git fetch --tags --prune origin`（不打印远程地址/凭据）
- 首次克隆请使用内部只读凭据配置（token 仅放服务器环境，不要写入仓库/日志）
- 同步后自动 build_manifest + build_facts_index（最新正式版）
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ai.core.code_intel.constants import ALL_SEARCH_REPOS
from ai.core.code_intel.facts_index import build_facts_index
from ai.core.code_intel.manifest_builder import ManifestBuilder, write_manifest_outputs
from ai.core.code_intel.settings import facts_index_path, manifest_path, repos_dir, report_path


def _run_fetch(repo_dir: Path, timeout: float = 120.0) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_dir), "fetch", "--tags", "--prune", "origin"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False,
        )
        if proc.returncode == 0:
            return True, "ok"
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
        return False, (err[-1] if err else f"exit {proc.returncode}")[:160]
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fetch code mirrors and rebuild manifest/index")
    ap.add_argument("--repos-dir", default="", help="镜像目录（含各仓库克隆）")
    ap.add_argument("--no-fetch", action="store_true", help="不拉取，仅重建清单/索引")
    ap.add_argument("--no-facts", action="store_true", help="不重建事实索引")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args(argv)
    rd = Path(args.repos_dir) if args.repos_dir else repos_dir()
    t0 = time.perf_counter()
    ok, fail = 0, []
    if not args.no_fetch:
        for repo in ALL_SEARCH_REPOS:
            repo_dir = rd / repo if (rd / repo).is_dir() else rd / "repos" / repo
            if not repo_dir.is_dir():
                fail.append((repo, "missing"))
                continue
            success, msg = _run_fetch(repo_dir)
            if success:
                ok += 1
            else:
                fail.append((repo, msg))
        print(f"[sync] fetch ok={ok} fail={len(fail)} " + (
            "failures=" + ", ".join(f"{r}:{m}" for r, m in fail[:6]) if fail else ""), flush=True)
    manifest, report = ManifestBuilder(rd, max_workers=args.workers).build()
    out = manifest_path()
    write_manifest_outputs(manifest, report, out, report_path())
    print(f"[sync] manifest versions={len(manifest)} latest={report.get('latest_release')} -> {out}", flush=True)
    if not args.no_facts and report.get("latest_release"):
        payload = build_facts_index(
            manifest_path=out, repos_dir=rd, out_path=facts_index_path(),
            versions=[report["latest_release"]],
        )
        print(f"[sync] facts_index versions={list(payload['versions'])} -> {facts_index_path()}", flush=True)
    print(f"[sync] elapsed={time.perf_counter()-t0:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
