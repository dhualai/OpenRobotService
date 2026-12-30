"""事实索引构建：扫描指定版本各仓库源码快照，抽取结构化事实写入 facts_index.json。"""
from __future__ import annotations

import json
import subprocess
import tarfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from ai.core.logging import get_logger

from .constants import ALL_SEARCH_REPOS
from .exclusions import is_excluded_path, is_source_path, sanitize_secret_text
from .facts import extract_file_facts
from .git_ops import _git_env
from .manifest import ManifestError, ReleaseManifest, RepoVersionError
from .settings import facts_index_path, manifest_path as default_manifest_path, repos_dir as default_repos_dir

logger = get_logger("CODE_INTEL")

_ARCHIVE_PATHSPECS = [
    "*.py", "*.ts", "*.tsx", "*.js", "*.jsx", "*.vue",
    "*.json", "*.yaml", "*.yml", "*.toml", "*.ini", "*.conf",
    "*.properties", "*.sql", "*.xml",
]
_FACT_KEEP_KINDS = {
    "error_code", "error_message", "enum", "default", "config",
    "field", "dto", "mapping", "api", "constant",
}


def _iter_archive_files(repo_dir: Path, commit: str, timeout: float = 30.0):
    """流式遍历 git archive 中源码文件，产出 (path, text)。

    注意：git archive 对「匹配不到任何文件」的 pathspec 会直接 fatal；因此先
    用 ls-tree 列出路径，按实际存在的扩展名构造 pathspec。
    """
    from .git_ops import tree_paths
    try:
        paths = tree_paths(repo_dir, commit, timeout=max(5.0, min(20.0, timeout)))
    except Exception:  # noqa: BLE001
        paths = []
    if not paths:
        return
    lower_paths = [p.lower() for p in paths]
    specs = [
        spec for spec in _ARCHIVE_PATHSPECS
        if spec.startswith("*.") and any(p.endswith(spec[1:]) for p in lower_paths)
    ]
    if not specs:
        return
    cmd = [
        "git", "-c", "core.quotepath=false", "--no-optional-locks",
        "archive", "--format=tar", commit, "--", *specs,
    ]
    proc = subprocess.Popen(
        cmd, cwd=str(repo_dir), env=_git_env(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            for member in tf:
                if not member.isfile():
                    continue
                path = member.name
                if is_excluded_path(path) or not is_source_path(path):
                    continue
                if member.size > 1_000_000:
                    continue
                f = tf.extractfile(member)
                if f is None:
                    continue
                data = f.read()
                if b"\x00" in data[:4096]:
                    continue
                yield path, data.decode("utf-8", errors="replace")
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=min(5.0, timeout))
        except Exception:  # noqa: BLE001
            proc.kill()


def build_facts_for_version(
    manifest: ReleaseManifest,
    repos_root: Path,
    version: str,
    *,
    max_facts_per_repo: int = 3000,
    timeout_per_repo: float = 45.0,
) -> Dict[str, Any]:
    info = manifest.resolve(version)
    norm = info["version"]
    facts_out: List[Dict[str, Any]] = []
    repos_meta: Dict[str, Any] = {}
    errors: List[Dict[str, str]] = []
    for repo in ALL_SEARCH_REPOS:
        repo_dir = repos_root / repo
        if not repo_dir.is_dir():
            sub = repos_root / "repos" / repo
            if sub.is_dir():
                repo_dir = sub
        if not repo_dir.is_dir():
            continue
        try:
            res = manifest.resolve_repo(repo, norm)
        except RepoVersionError as exc:
            errors.append({"repo": repo, "error": exc.reason})
            continue
        except ManifestError as exc:
            errors.append({"repo": repo, "error": str(exc)[:120]})
            continue
        commit = res.get("commit")
        if not commit:
            continue
        count = 0
        try:
            for path, text in _iter_archive_files(repo_dir, commit, timeout=timeout_per_repo):
                try:
                    file_facts = extract_file_facts(text, path)
                except Exception:  # noqa: BLE001
                    continue
                for f in file_facts:
                    if f.get("kind") not in _FACT_KEEP_KINDS:
                        continue
                    item = dict(f)
                    item["repo"] = repo
                    item["version"] = norm
                    item["commit"] = commit
                    if res.get("inherited_from"):
                        item["inherited_from"] = res["inherited_from"]
                    item["internal_only"] = True
                    facts_out.append(item)
                    count += 1
                    if count >= max_facts_per_repo:
                        break
                if count >= max_facts_per_repo:
                    break
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[facts_index] 扫描仓库失败: {repo}@{norm}: {type(exc).__name__}: {exc}")
            errors.append({"repo": repo, "error": type(exc).__name__})
        repos_meta[repo] = {
            "commit": commit,
            "tag": res.get("tag"),
            "facts": count,
            "inherited_from": res.get("inherited_from"),
        }
        logger.info(f"[facts_index] {norm} {repo}: {count} facts")
    return {
        "version": norm,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repos": repos_meta,
        "facts": facts_out,
        "errors": errors,
    }


def build_facts_index(
    *,
    manifest_path: Optional[Path | str] = None,
    repos_dir: Optional[Path | str] = None,
    out_path: Optional[Path | str] = None,
    versions: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    mf = ReleaseManifest.load(Path(manifest_path) if manifest_path else default_manifest_path())
    root = Path(repos_dir) if repos_dir else default_repos_dir()
    out_p = Path(out_path) if out_path else facts_index_path()
    if not versions:
        latest = mf.latest_release()
        versions = [latest] if latest else []
    existing: Dict[str, Any] = {}
    if out_p.exists():
        try:
            old = json.loads(out_p.read_text(encoding="utf-8"))
            if isinstance(old, dict) and isinstance(old.get("versions"), dict):
                existing = old["versions"]
        except Exception:  # noqa: BLE001
            existing = {}
    versions_map = dict(existing)
    t0 = time.perf_counter()
    for ver in versions:
        vdata = build_facts_for_version(mf, root, str(ver))
        versions_map[vdata["version"]] = vdata
    payload = {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "versions": versions_map,
    }
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_p.with_suffix(out_p.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(out_p)
    logger.info(f"[facts_index] 完成: versions={list(versions)} elapsed={time.perf_counter()-t0:.2f}s "
                f"size={out_p.stat().st_size}")
    return payload
