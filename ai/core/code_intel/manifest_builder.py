"""release_manifest.json 自动生成器。

输入：本地只读代码镜像目录（每个仓库一个 git 克隆，保留完整历史和 tag）。
输出：版本清单 dict + 异常报告 dict。不访问网络、不读取/打印凭据。

规则（方案 3.3）：
- 正式版 vX.Y.Z：优先精确 tag；无 tag 回退到 <= 该版本的最近 tag，记录 fallback_from。
- 补丁版 vX.Y.Z.N：有补丁 tag 的仓库取补丁 tag，其余继承 vX.Y.Z；
  自动汇总 base..patch 的提交与文件变化（标记 inferred）。
- Core：从各平台 requirements.txt 的 USP-Core==x.y.z 读取，映射到 Core 仓库
  setup.py 版本变更提交。
- 算法包：从 usp-services/requirements.txt 的 usp_algorithm_*==x.y.z 读取，
  映射到算法仓库 version/version.py / pyproject.toml 版本变更提交。
"""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .constants import (
    ALGORITHM_PACKAGE_TO_REPO,
    ALGORITHM_REPOS,
    ALGORITHM_REPO_TO_PACKAGE,
    CORE_REPO,
    DELIVERY_REPOS,
    canonical_repo,
)
from .exclusions import is_excluded_path
from .git_ops import GitError, cat_files_batch, git_bytes, list_tags, repo_is_git, run_git, show_file, tree_paths
from .manifest import _version_key, normalize_version

_FORMAL_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_PATCH_TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)\.(\d+)$")
_CORE_REQ_RE = re.compile(r"(?im)^\s*USP[-_]Core\s*==\s*([^\s#;]+)")
_ALG_REQ_RE = re.compile(r"(?im)^\s*(usp_algorithm_[a-z0-9_]+)\s*==\s*([^\s#;]+)")
_VERSION_ASSIGN_RE = re.compile(r"""^\s*version\s*=\s*['"]([^'"]+)['"]""")
_VERSION_TOML_RE = re.compile(r"""^\s*version\s*=\s*['"]([^'"]+)['"]""")
_PY_SETUP_VERSION_RE = re.compile(r"""^\s*version\s*=\s*['"]([^'"]+)['"]""")


def _parse_tag(tag: str) -> Optional[Tuple[str, bool]]:
    m = _FORMAL_TAG_RE.match(tag)
    if m:
        return f"{int(m.group(1))}.{int(m.group(2))}.{int(m.group(3))}", False
    m = _PATCH_TAG_RE.match(tag)
    if m:
        return (f"{int(m.group(1))}.{int(m.group(2))}.{int(m.group(3))}.{int(m.group(4))}", True)
    return None


def _version_from_patch_text(diff_text: str) -> List[Tuple[str, str]]:
    """解析 `git log -p --format=%x1e%H -- <file>` 输出 → [(sha, version)]（新→旧）。

    注意：不能使用 str.splitlines()——它会把 \x1e 当成行分隔符吃掉记录头。
    """
    out: List[Tuple[str, str]] = []
    cur_sha = ""
    for line in str(diff_text or "").split("\n"):
        if line.startswith("\x1e"):
            cur_sha = line[1:].strip().split("\t")[0].strip()
            continue
        if not cur_sha or not line.startswith("+"):
            continue
        body = line[1:]
        if body.startswith("++"):
            continue
        m = _VERSION_ASSIGN_RE.match(body) or _PY_SETUP_VERSION_RE.match(body) or _VERSION_TOML_RE.match(body)
        if m:
            ver = m.group(1).strip().lstrip("vV")
            if re.match(r"^\d+\.\d+(?:\.\d+)*$", ver):
                out.append((cur_sha, ver))
    return out


def _version_file_candidates(repo: str) -> List[str]:
    if repo == CORE_REPO:
        return ["setup.py"]
    return ["version/version.py", "pyproject.toml", "setup.py", "setup.cfg"]


def build_version_commit_map(repo_dir: Path, repo: str, timeout: float = 30.0) -> Tuple[Dict[str, str], str]:
    """扫描包仓库版本文件变更历史 → {package_version: commit}。"""
    mapping: Dict[str, str] = {}
    candidates = _version_file_candidates(repo)
    # 优先使用 HEAD 存在的版本文件（版本历史文件可能改过路径）
    chosen = None
    for cand in candidates:
        try:
            if show_file(repo_dir, "HEAD", cand, timeout=15.0) is not None:
                chosen = cand
                break
        except Exception:  # noqa: BLE001
            continue
    if not chosen:
        return {}, ""
    try:
        # -p 一次拿全历史，避免逐个 commit git show（Core 180 个提交）
        diff_text = run_git(
            repo_dir,
            ["log", "--all", "-p", "--format=%x1e%H", "--", chosen],
            timeout=max(15.0, timeout),
            max_output_chars=4_000_000,
        )
    except GitError:
        diff_text = ""
    for sha, ver in _version_from_patch_text(diff_text):
        # 新→旧遍历：setdefault 保留最新提交
        mapping.setdefault(ver, sha)
    # 兜底：HEAD 当前版本
    head_ver = _parse_version_from_file(show_file(repo_dir, "HEAD", chosen, timeout=15.0) or "")
    if head_ver and head_ver not in mapping:
        try:
            sha = run_git(repo_dir, ["rev-parse", "HEAD"], timeout=15.0).strip()
            if sha:
                mapping[head_ver] = sha
        except GitError:
            pass
    return mapping, chosen


def _parse_version_from_file(text: str) -> Optional[str]:
    for line in (text or "").splitlines():
        m = _VERSION_ASSIGN_RE.match(line) or _VERSION_TOML_RE.match(line)
        if m:
            ver = m.group(1).strip().lstrip("vV")
            if re.match(r"^\d+\.\d+(?:\.\d+)*$", ver):
                return ver
    return None


def _read_requirements(repo_dir: Path, rev: str, timeout: float = 4.0) -> str:
    txt = show_file(repo_dir, rev, "requirements.txt", timeout=timeout)
    if txt is None:
        # 少数仓库可能在 requirements/base.txt
        for alt in ("requirements/base.txt", "requirements/prod.txt"):
            txt = show_file(repo_dir, rev, alt, timeout=timeout)
            if txt is not None:
                break
    return txt or ""


def _req_text_from_batch(contents: Optional[bytes]) -> str:
    if not contents:
        return ""
    return contents.decode("utf-8", errors="replace")


def _extract_core_version(req_text: str) -> Optional[str]:
    m = _CORE_REQ_RE.search(req_text or "")
    return m.group(1).strip().lstrip("vV") if m else None


def _extract_algorithm_versions(req_text: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for m in _ALG_REQ_RE.finditer(req_text or ""):
        pkg = m.group(1).lower()
        out[pkg] = m.group(2).strip().lstrip("vV")
    return out


def _resolve_tag_for_version(
    version_to_commit: Dict[str, str],
    version: str,
    allow_fallback: bool = True,
) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """version_to_commit 为正式版本号→commit。返回 (tag, commit, fallback_from)。

    精确 tag 存在时 fallback_from=None；无精确 tag 时回退到 <= 版本的最近
    正式版本 tag，fallback_from=请求版本号（便于解析时说明「本仓库无该 tag」）。
    """
    if version in version_to_commit:
        return f"v{version}", version_to_commit[version], None
    if not allow_fallback:
        return None, None, None
    target_key = _version_key(version)
    candidates: List[Tuple[Tuple[int, int, int, int], str]] = []
    for ver, commit in version_to_commit.items():
        if _version_key(ver) <= target_key:
            candidates.append((_version_key(ver), ver))
    if not candidates:
        return None, None, None
    candidates.sort(key=lambda x: x[0])
    ver = candidates[-1][1]
    return f"v{ver}", version_to_commit[ver], version


def _parse_name_status_changes(
    repo_dir: Path,
    base_ref: str,
    patch_ref: str,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """base..patch 的提交与文件变化摘要（过滤排除路径）。"""
    if not base_ref or not patch_ref or base_ref == patch_ref:
        return {"commits": [], "files_changed": [], "commit_count": 0, "file_count": 0}
    commits: List[Dict[str, str]] = []
    files_set: set[str] = set()
    raw = ""
    for extra in (["--no-merges"], []):
        try:
            raw = run_git(
                repo_dir,
                [
                    "log", *extra, "--format=%x1e%H%x09%an%x09%aI%x09%s",
                    "--name-only", f"{base_ref}..{patch_ref}",
                ],
                timeout=timeout,
                max_output_chars=1_500_000,
            )
        except GitError:
            raw = ""
        records = [r for r in raw.split("\x1e") if r.strip()]
        if records:
            break
    for rec in raw.split("\x1e"):
        if not rec.strip():
            continue
        lines = [ln for ln in rec.splitlines() if ln.strip()]
        if not lines:
            continue
        header = lines[0].split("\t", 3)
        if len(header) < 4:
            continue
        sha, author, date_s, subject = header[0].strip(), header[1].strip(), header[2].strip(), header[3].strip()
        if sha and subject:
            commits.append({
                "sha": sha[:12],
                "subject": subject[:160],
                "author": author[:60],
                "date": date_s[:19],
            })
        for ln in lines[1:]:
            path = ln.strip()
            if path and not is_excluded_path(path):
                files_set.add(path)
    files = sorted(files_set)
    return {
        "commits": commits[:30],
        "commit_count": len(commits),
        "files_changed": files[:40],
        "file_count": len(files),
    }


def find_repo_dirs(repos_dir: Path) -> Dict[str, Path]:
    """在镜像目录中定位纳入范围的仓库（repos/ 下或直接平铺）。"""
    out: Dict[str, Path] = {}
    if not repos_dir.is_dir():
        return out
    candidates = [repos_dir]
    sub = repos_dir / "repos"
    if sub.is_dir():
        candidates.insert(0, sub)
    expected = list(DELIVERY_REPOS) + [CORE_REPO] + ALGORITHM_REPOS
    by_lower = {name.lower(): name for name in expected}
    for root in candidates:
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or not repo_is_git(child):
                continue
            canon = by_lower.get(child.name.lower())
            if canon and canon not in out:
                out[canon] = child
    return out


class ManifestBuilder:
    def __init__(
        self,
        repos_dir: Path | str,
        *,
        max_workers: int = 6,
        compute_patch_changes: bool = True,
        log: Optional[Any] = None,
    ):
        self.repos_dir = Path(repos_dir)
        self.max_workers = max(1, int(max_workers))
        self.compute_patch_changes = bool(compute_patch_changes)
        self.log = log

    def _log(self, msg: str) -> None:
        if self.log is not None:
            try:
                self.log(msg)
            except Exception:  # noqa: BLE001
                pass

    def build(self) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        t0 = time.perf_counter()
        repo_dirs = find_repo_dirs(self.repos_dir)
        missing_repos = [r for r in (DELIVERY_REPOS + [CORE_REPO] + ALGORITHM_REPOS) if r not in repo_dirs]
        report: Dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "repos_dir": str(self.repos_dir),
            "missing_repos": missing_repos,
            "missing_tags": [],
            "fallbacks": [],
            "skipped_patches": [],
            "core_version_misses": [],
            "algorithm_version_misses": [],
            "unmapped_algorithm_packages": [],
            "no_tag_repos": [],
            "patch_distribution": {},
            "tag_counts": {},
        }

        tags_by_repo: Dict[str, Dict[str, str]] = {}
        for repo, path in repo_dirs.items():
            try:
                tags_by_repo[repo] = list_tags(path, timeout=25.0)
            except GitError:
                tags_by_repo[repo] = {}
        # 包仓库版本映射（并发）
        pkg_commit_maps: Dict[str, Dict[str, str]] = {}
        pkg_version_files: Dict[str, str] = {}
        pkg_repos = {r: repo_dirs[r] for r in ([CORE_REPO] + ALGORITHM_REPOS) if r in repo_dirs}
        with ThreadPoolExecutor(max_workers=min(self.max_workers, max(1, len(pkg_repos)))) as ex:
            futs = {
                ex.submit(build_version_commit_map, path, repo): repo
                for repo, path in pkg_repos.items()
            }
            for fut in as_completed(futs):
                repo = futs[fut]
                try:
                    m, f = fut.result()
                except Exception:  # noqa: BLE001
                    m, f = {}, ""
                pkg_commit_maps[repo] = m
                pkg_version_files[repo] = f
                if not m:
                    report["no_tag_repos"].append(repo)
        for repo in [CORE_REPO] + ALGORITHM_REPOS:
            if repo in repo_dirs and not pkg_commit_maps.get(repo):
                report["no_tag_repos"].append(repo)

        # 交付仓库正式/补丁 tag 统计
        formal_versions_set: set[str] = set()
        patch_versions_set: set[str] = set()
        formal_tags_by_repo: Dict[str, Dict[str, str]] = {}
        patch_tags_by_repo: Dict[str, Dict[str, str]] = {}
        for repo in DELIVERY_REPOS:
            tags = tags_by_repo.get(repo, {})
            f_tags: Dict[str, str] = {}
            p_tags: Dict[str, str] = {}
            for tag, commit in tags.items():
                parsed = _parse_tag(tag)
                if not parsed:
                    continue
                ver, is_patch = parsed
                if is_patch:
                    p_tags[ver] = commit
                    patch_versions_set.add(ver)
                else:
                    f_tags[ver] = commit
                    formal_versions_set.add(ver)
            formal_tags_by_repo[repo] = f_tags
            patch_tags_by_repo[repo] = p_tags
            report["tag_counts"][repo] = {"formal": len(f_tags), "patch": len(p_tags)}
            if p_tags:
                report["patch_distribution"][repo] = len(p_tags)
            if not tags or (not f_tags and not p_tags):
                report["no_tag_repos"].append(repo)

        formal_versions = sorted(formal_versions_set, key=_version_key)
        # 补丁版本：基础版本必须存在于正式版本集合（否则记录跳过）
        patch_versions: List[str] = []
        for pv in sorted(patch_versions_set, key=_version_key):
            base = ".".join(pv.split(".")[:3])
            if base not in formal_versions_set:
                report["skipped_patches"].append({"version": pv, "reason": f"基础版本 {base} 不在正式版本列表"})
                continue
            patch_versions.append(pv)

        manifest: Dict[str, Any] = {}
        req_cache: Dict[Tuple[str, str], str] = {}

        def _req_text(repo: str, tag: str) -> str:
            return req_cache.get((repo, tag), "")

        # 预解析正式版本每个仓库的 tag（不依赖 requirements），并收集需要读取
        # requirements 的 (repo, tag) 列表做并发读取，避免 800+ 次串行 git show。
        formal_resolutions: Dict[str, Dict[str, Tuple[str, str, Optional[str]]]] = {}
        req_pairs: set[Tuple[str, str]] = set()
        for ver in formal_versions:
            res_map: Dict[str, Tuple[str, str, Optional[str]]] = {}
            for repo in DELIVERY_REPOS:
                if repo not in repo_dirs:
                    continue
                f_tags = formal_tags_by_repo.get(repo, {})
                tag, commit, fallback_from = _resolve_tag_for_version(f_tags, ver, allow_fallback=True)
                if tag and commit:
                    res_map[repo] = (tag, commit, fallback_from)
                    req_pairs.add((repo, tag))
            formal_resolutions[ver] = res_map
        for pv in patch_versions:
            patch_tag = f"v{pv}"
            for repo in DELIVERY_REPOS:
                if repo in repo_dirs and patch_tag in (tags_by_repo.get(repo) or {}):
                    req_pairs.add((repo, patch_tag))

        # 按仓库分组用单个 git cat-file --batch 批量读取所有 tag 的 requirements.txt
        specs_by_repo: Dict[str, List[Tuple[Tuple[str, str], str]]] = {}
        for repo, tag in req_pairs:
            if repo not in repo_dirs:
                continue
            specs_by_repo.setdefault(repo, [])
            specs_by_repo[repo].append(((repo, tag), f"{tag}:requirements.txt"))
            specs_by_repo[repo].append(((repo, tag), f"{tag}:requirements/base.txt"))
            specs_by_repo[repo].append(((repo, tag), f"{tag}:requirements/prod.txt"))

        def _fetch_repo_reqs(item):
            repo, pairs = item
            repo_dir = repo_dirs.get(repo)
            if not repo_dir:
                return {}
            specs = [spec for _, spec in pairs]
            try:
                got = cat_files_batch(repo_dir, specs, timeout=60.0)
            except Exception:  # noqa: BLE001
                return {}
            out: Dict[Tuple[str, str], str] = {}
            for pair, spec in pairs:
                if pair in out:
                    continue
                txt = _req_text_from_batch(got.get(spec))
                if txt:
                    out[pair] = txt
            return out

        if specs_by_repo:
            # Windows 本地/受限环境下过多并发 git 进程会互相抢 I/O 导致超时；
            # Linux 服务器 git 很快，4 并发也足够（每个仓库一次批量 cat-file）。
            with ThreadPoolExecutor(max_workers=min(4, max(1, len(specs_by_repo)))) as ex:
                for part in ex.map(_fetch_repo_reqs, list(specs_by_repo.items())):
                    req_cache.update(part)
        for pair in req_pairs:
            req_cache.setdefault(pair, "")

        def _core_fields(repo: str, tag: str, repo_entry: Dict[str, Any], version: str) -> None:
            txt = _req_text(repo, tag)
            if not txt:
                return
            core_ver = _extract_core_version(txt)
            if not core_ver:
                return
            repo_entry["core"] = core_ver
            core_commit = pkg_commit_maps.get(CORE_REPO, {}).get(core_ver)
            if core_commit:
                repo_entry["core_commit"] = core_commit
            else:
                report["core_version_misses"].append({
                    "version": version, "repo": repo, "core_version": core_ver,
                })

        unmapped_pkgs: set[str] = set()

        def _algorithm_fields(tag: str, repo_entry: Dict[str, Any], version: str) -> None:
            txt = _req_text("usp-services", tag)
            if not txt:
                return
            algos = _extract_algorithm_versions(txt)
            if not algos:
                return
            repo_entry["algorithm_packages"] = dict(sorted(algos.items()))
            commits: Dict[str, str] = {}
            for pkg, ver in algos.items():
                repo = ALGORITHM_PACKAGE_TO_REPO.get(pkg)
                if not repo:
                    unmapped_pkgs.add(pkg)
                    continue
                sha = pkg_commit_maps.get(repo, {}).get(ver)
                if sha:
                    commits[repo] = sha
                else:
                    report["algorithm_version_misses"].append({
                        "version": version, "package": pkg, "package_version": ver,
                        "repo": repo,
                    })
            if commits:
                repo_entry["algorithm_commits"] = commits

        # 1) 正式版本
        for ver in formal_versions:
            repos_out: Dict[str, Any] = {}
            res_map = formal_resolutions.get(ver) or {}
            for repo in DELIVERY_REPOS:
                if repo not in repo_dirs:
                    continue
                resolved = res_map.get(repo)
                if not resolved:
                    report["missing_tags"].append({
                        "version": ver, "repo": repo, "reason": "no_tag_and_no_fallback",
                    })
                    continue
                tag, commit, fallback_from = resolved
                entry: Dict[str, Any] = {"tag": tag, "commit": commit}
                if fallback_from:
                    entry["fallback_from"] = fallback_from
                    report["fallbacks"].append({
                        "version": ver, "repo": repo, "tag": tag, "fallback_from": fallback_from,
                    })
                    report["missing_tags"].append({
                        "version": ver, "repo": repo, "reason": "missing_exact_tag",
                        "fallback_tag": tag,
                    })
                _core_fields(repo, tag, entry, ver)
                if repo == "usp-services":
                    _algorithm_fields(tag, entry, ver)
                repos_out[repo] = entry
            manifest[ver] = {"type": "release", "repos": repos_out}

        # 2) 补丁版本：先并发计算 base..patch 的提交/文件变化
        patch_change_jobs: List[Tuple[str, str, str, str]] = []
        for pv in (patch_versions if self.compute_patch_changes else []):
            base = ".".join(pv.split(".")[:3])
            base_repos = (manifest.get(base) or {}).get("repos") or {}
            patch_tag = f"v{pv}"
            for repo in DELIVERY_REPOS:
                if repo not in repo_dirs:
                    continue
                tags = tags_by_repo.get(repo) or {}
                if patch_tag not in tags:
                    continue
                patch_commit = tags[patch_tag]
                base_commit = (base_repos.get(repo) or {}).get("commit")
                if base_commit and patch_commit and base_commit != patch_commit:
                    patch_change_jobs.append((pv, repo, base_commit, patch_commit))

        def _fetch_patch_changes(job: Tuple[str, str, str, str]):
            pv, repo, base_commit, patch_commit = job
            repo_dir = repo_dirs.get(repo)
            if not repo_dir:
                return (pv, repo), {}
            try:
                return (pv, repo), _parse_name_status_changes(repo_dir, base_commit, patch_commit)
            except Exception:  # noqa: BLE001
                return (pv, repo), {}

        patch_changes_cache: Dict[Tuple[str, str], Dict[str, Any]] = {}
        if patch_change_jobs:
            with ThreadPoolExecutor(max_workers=min(self.max_workers, max(1, len(patch_change_jobs)))) as ex:
                for key, changes in ex.map(_fetch_patch_changes, patch_change_jobs):
                    if changes:
                        patch_changes_cache[key] = changes

        for pv in patch_versions:
            base = ".".join(pv.split(".")[:3])
            base_rec = manifest.get(base) or {}
            base_repos = base_rec.get("repos") or {}
            repos_out: Dict[str, Any] = {}
            changed_summaries: List[str] = []
            for repo in DELIVERY_REPOS:
                repo_dir = repo_dirs.get(repo)
                if not repo_dir:
                    continue
                patch_tag = f"v{pv}"
                tags = tags_by_repo.get(repo) or {}
                if patch_tag in tags:
                    commit = tags[patch_tag]
                    entry: Dict[str, Any] = {"tag": patch_tag, "commit": commit}
                    _core_fields(repo, patch_tag, entry, pv)
                    if repo == "usp-services":
                        _algorithm_fields(patch_tag, entry, pv)
                    changes = patch_changes_cache.get((pv, repo)) or {}
                    if changes.get("commit_count") or changes.get("file_count"):
                        entry["changes"] = changes
                        subjects = [c.get("subject", "") for c in changes.get("commits", []) if c.get("subject")]
                        if subjects:
                            brief = "、".join(subjects[:2])
                            if len(subjects) > 2:
                                brief += f" 等 {len(subjects)} 项"
                            changed_summaries.append(f"{repo}（{brief[:120]}）")
                        elif changes.get("commit_count"):
                            changed_summaries.append(f"{repo}（{changes['commit_count']} 个提交）")
                    repos_out[repo] = entry
                else:
                    if repo in base_repos:
                        repos_out[repo] = {"inherited_from": base}
                    else:
                        repos_out[repo] = {"inherited_from": base}
            summary = f"根据 v{base}..v{pv} 提交自动推断"
            if changed_summaries:
                summary += "：" + "；".join(changed_summaries)
            if len(summary) > 600:
                summary = summary[:599] + "…"
            manifest[pv] = {
                "type": "patch",
                "based_on": base,
                "inferred": True,
                "inferred_summary": summary,
                "repos": repos_out,
            }

        report["unmapped_algorithm_packages"] = sorted(unmapped_pkgs)
        report["formal_version_count"] = len(formal_versions)
        report["patch_version_count"] = len(patch_versions)
        report["latest_release"] = formal_versions[-1] if formal_versions else None
        report["versions"] = {
            "formal": formal_versions,
            "patch": patch_versions,
        }
        report["package_versions"] = {
            repo: {
                "file": pkg_version_files.get(repo, ""),
                "mapped_versions": len(pkg_commit_maps.get(repo, {})),
            }
            for repo in ([CORE_REPO] + ALGORITHM_REPOS)
        }
        report["elapsed_s"] = round(time.perf_counter() - t0, 2)
        return manifest, report


def _parse_tag_map(version_to_commit: Dict[str, str]) -> Dict[str, str]:
    return dict(version_to_commit)


def write_manifest_outputs(
    manifest: Dict[str, Any],
    report: Dict[str, Any],
    out_path: Path | str,
    report_path: Optional[Path | str] = None,
) -> Tuple[Path, Optional[Path]]:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out)
    rp = None
    if report_path:
        rp = Path(report_path)
        rp.parent.mkdir(parents=True, exist_ok=True)
        tmp2 = rp.with_suffix(rp.suffix + ".tmp")
        tmp2.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp2.replace(rp)
        md = rp.with_suffix(".md")
        md.write_text(render_report_markdown(report), encoding="utf-8")
    return out, rp


def render_report_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# 版本清单异常报告",
        "",
        f"- 生成时间：{report.get('generated_at', '')}",
        f"- 最新正式版：{report.get('latest_release')}",
        f"- 正式版本数：{report.get('formal_version_count', 0)}，补丁版本数：{report.get('patch_version_count', 0)}",
        f"- 耗时：{report.get('elapsed_s', 0)}s",
        f"- 镜像目录：{report.get('repos_dir', '')}",
        "",
        "## 缺失仓库",
    ]
    missing_repos = report.get("missing_repos") or []
    lines.append("- " + ("、".join(missing_repos) if missing_repos else "无"))
    lines += ["", "## 无 tag 仓库（Core/算法包按版本文件映射）"]
    no_tag = report.get("no_tag_repos") or []
    lines.append("- " + ("、".join(no_tag) if no_tag else "无"))
    lines += ["", "## 补丁 tag 分布"]
    dist = report.get("patch_distribution") or {}
    if dist:
        for repo, cnt in sorted(dist.items(), key=lambda x: -x[1]):
            lines.append(f"- {repo}: {cnt}")
    else:
        lines.append("- 无")
    lines += ["", "## 缺失 tag / 回退明细", ""]
    missing_tags = report.get("missing_tags") or []
    if missing_tags:
        lines.append(f"共 {len(missing_tags)} 条（按版本聚合，仅显示缺失精确 tag 的记录）：")
        for item in missing_tags[:200]:
            fb = item.get("fallback_tag") or "-"
            lines.append(f"- v{item.get('version')} / {item.get('repo')}: {item.get('reason')}（fallback={fb}）")
        if len(missing_tags) > 200:
            lines.append(f"- ... 其余 {len(missing_tags) - 200} 条见 JSON")
    else:
        lines.append("- 无")
    lines += ["", "## Core 版本映射缺失"]
    misses = report.get("core_version_misses") or []
    if misses:
        for item in misses[:100]:
            lines.append(f"- v{item.get('version')} / {item.get('repo')} → Core {item.get('core_version')} 无对应提交")
        if len(misses) > 100:
            lines.append(f"- ... 其余 {len(misses) - 100} 条见 JSON")
    else:
        lines.append("- 无")
    lines += ["", "## 算法包版本映射缺失"]
    amisses = report.get("algorithm_version_misses") or []
    if amisses:
        for item in amisses[:100]:
            lines.append(f"- v{item.get('version')} / {item.get('package')}=={item.get('package_version')} 无对应提交")
        if len(amisses) > 100:
            lines.append(f"- ... 其余 {len(amisses) - 100} 条见 JSON")
    else:
        lines.append("- 无")
    lines += ["", "## 未纳管算法包（requirements 中出现但不在镜像 5 个仓库内）"]
    unmapped = report.get("unmapped_algorithm_packages") or []
    lines.append("- " + ("、".join(unmapped) if unmapped else "无"))
    lines += ["", "## 跳过的补丁版本"]
    skipped = report.get("skipped_patches") or []
    if skipped:
        for item in skipped[:100]:
            lines.append(f"- v{item.get('version')}: {item.get('reason')}")
    else:
        lines.append("- 无")
    return "\n".join(lines) + "\n"
