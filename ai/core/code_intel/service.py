"""代码智识只读检索服务：版本解析 + search_code / read_code / lookup_fact /
search_version_diff 的同步实现。

所有工具返回 dict 均带 ``internal_only: True``：内容只进模型内部上下文，
最终面向用户输出必须经过输出守卫（output_guard.py）清洗/拦截。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed, wait as futures_wait
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ai.core.logging import get_logger

from .constants import (
    ALL_SEARCH_REPOS,
    ALGORITHM_REPO_TO_PACKAGE,
    CORE_REPO,
    DELIVERY_REPOS,
    canonical_repo,
    is_algorithm_repo,
    is_delivery_repo,
)
from .exclusions import is_excluded_path, is_source_path, sanitize_secret_text
from .facts import (
    extract_facts_around_lines,
    extract_file_facts,
    fact_matches_terms,
    filter_facts_by_domain,
)
from .git_ops import (
    GitError,
    GitTimeout,
    grep_commit,
    repo_is_git,
    resolve_commit,
    run_git,
    show_file,
    tree_paths,
)
from .manifest import (
    ManifestError,
    ReleaseManifest,
    RepoVersionError,
    UnknownVersionError,
    get_manifest,
    normalize_version,
)
from .query import extract_terms, score_text_match
from .settings import (
    cache_ttl_s,
    code_intel_home,
    facts_index_path as default_facts_index_path,
    manifest_path as default_manifest_path,
    max_diff_results,
    max_fact_results,
    max_search_results,
    repos_dir as default_repos_dir,
    tool_timeout_s,
)

logger = get_logger("CODE_INTEL")

# git grep 的源码/配置/文档 pathspec（排除二进制/前端资源等）
SOURCE_PATHSPECS = [
    "*.py", "*.ts", "*.tsx", "*.js", "*.jsx", "*.vue",
    "*.java", "*.go", "*.cpp", "*.cc", "*.cxx", "*.c", "*.h", "*.hpp",
    "*.cs", "*.kt", "*.kts", "*.json", "*.yaml", "*.yml", "*.toml",
    "*.ini", "*.conf", "*.properties", "*.sql", "*.xml", "*.md",
    "*.sh", "*.proto", "*.graphql", "*.gql", "*.html", "*.css", "*.scss",
]
DIFF_PATHSPECS = SOURCE_PATHSPECS

_PY_SYMBOL_RE = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(|^\s*class\s+([A-Za-z_]\w*)\b")
_TS_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|interface|enum|type)\s+([A-Za-z_$][\w$]*)|"
    r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\(|function)"
)


class CodeIntelUnavailable(RuntimeError):
    pass


class _TTLCache:
    def __init__(self, max_entries: int = 256):
        self._data: "OrderedDict[str, Tuple[float, Any]]" = OrderedDict()
        self._lock = threading.RLock()
        self._max = max_entries

    def get(self, key: str) -> Any:
        ttl = cache_ttl_s()
        now = time.time()
        with self._lock:
            hit = self._data.get(key)
            if not hit:
                return None
            ts, val = hit
            if now - ts > ttl:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return val

    def set(self, key: str, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.time(), value)
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


_CACHE = _TTLCache(256)
_FILE_CACHE: "OrderedDict[Tuple[str, str, str], str]" = OrderedDict()
_FILE_CACHE_LOCK = threading.RLock()
_FILE_CACHE_MAX = 128
_MANIFEST_DATA_CACHE: Dict[str, Tuple[float, Any]] = {}
_MANIFEST_DATA_LOCK = threading.RLock()


def _load_facts_index(path: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    p = path or default_facts_index_path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return None
    key = str(p.resolve())
    with _MANIFEST_DATA_LOCK:
        hit = _MANIFEST_DATA_CACHE.get(key)
        if hit and hit[0] == mtime:
            return hit[1] if isinstance(hit[1], dict) else None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    with _MANIFEST_DATA_LOCK:
        _MANIFEST_DATA_CACHE[key] = (mtime, data)
    return data if isinstance(data, dict) else None


def _load_release_notes() -> Dict[str, Any]:
    """读取打包的版本历史数据（公开的版本说明，非源码）。"""
    p = Path(__file__).resolve().parents[2] / "agents" / "AiDiagnosisPlatform" / "skills" / "data" / "usp_version_history.json"
    try:
        mtime = p.stat().st_mtime
    except OSError:
        return {}
    key = "release_notes"
    with _MANIFEST_DATA_LOCK:
        hit = _MANIFEST_DATA_CACHE.get(key)
        if hit and hit[0] == mtime:
            return hit[1] if isinstance(hit[1], dict) else {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    with _MANIFEST_DATA_LOCK:
        _MANIFEST_DATA_CACHE[key] = (mtime, data)
    return data if isinstance(data, dict) else {}


def _cache_key(*parts: Any) -> str:
    return "|".join(str(p) for p in parts)


class CodeIntelService:
    """代码智识服务（同步；pipeline 侧用 asyncio.to_thread 调用）。"""

    def __init__(
        self,
        *,
        repos_dir: Optional[Path | str] = None,
        manifest_path: Optional[Path | str] = None,
        facts_index_path: Optional[Path | str] = None,
    ):
        self._repos_dir_override = Path(repos_dir) if repos_dir else None
        self._manifest_path_override = Path(manifest_path) if manifest_path else None
        self._facts_index_override = Path(facts_index_path) if facts_index_path else None

    # ── 路径/清单 ──────────────────────────────────────────
    @property
    def repos_dir(self) -> Path:
        return self._repos_dir_override or default_repos_dir()

    @property
    def manifest_path(self) -> Path:
        return self._manifest_path_override or default_manifest_path()

    def manifest(self) -> ReleaseManifest:
        return get_manifest(self.manifest_path)

    def repo_dir(self, repo: str) -> Optional[Path]:
        canon = canonical_repo(repo)
        if not canon:
            return None
        root = self.repos_dir
        candidates = [root / canon, root / "repos" / canon]
        for c in candidates:
            if c.is_dir() and repo_is_git(c):
                return c
        # 大小写不敏感兜底
        try:
            for child in root.iterdir():
                if child.is_dir() and child.name.lower() == canon.lower() and repo_is_git(child):
                    return child
            sub = root / "repos"
            if sub.is_dir():
                for child in sub.iterdir():
                    if child.is_dir() and child.name.lower() == canon.lower() and repo_is_git(child):
                        return child
        except OSError:
            pass
        return None

    def available(self) -> bool:
        """服务是否就绪：manifest 存在且有版本 + 至少一个仓库镜像存在。"""
        try:
            mf = self.manifest()
            if not mf.has_versions():
                return False
        except Exception:  # noqa: BLE001
            return False
        if not self.repos_dir.is_dir():
            return False
        for repo in ALL_SEARCH_REPOS:
            if self.repo_dir(repo):
                return True
        return False

    # ── 版本/目标解析 ──────────────────────────────────────
    def _version_info(self, version: Optional[str] = None) -> Dict[str, Any]:
        return self.manifest().resolve(version)

    def _resolve_targets(
        self,
        version: Optional[str],
        repo: Optional[str] = None,
        platform: Optional[str] = None,
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]], List[Dict[str, str]], Optional[str]]:
        """返回 (version_info, targets, errors, fatal_error_code)。"""
        mf = self.manifest()
        try:
            info = mf.resolve(version)
        except UnknownVersionError as exc:
            latest = mf.list_versions()[-8:]
            return {}, [], [{
                "error": "unknown_version",
                "message": f"未识别版本 {exc.version}；可选版本示例：{', '.join(latest)}",
            }], "unknown_version"
        except ManifestError as exc:
            return {}, [], [{"error": "manifest_error", "message": str(exc)}], "manifest_error"

        req_repo = (repo or "").strip()
        canon = canonical_repo(req_repo) if req_repo else None
        if req_repo and not canon:
            return info, [], [{
                "error": "unknown_repo",
                "message": f"未知仓库 {req_repo}；可用仓库：{', '.join(ALL_SEARCH_REPOS)}",
            }], "unknown_repo"

        repo_list = [canon] if canon else list(ALL_SEARCH_REPOS)
        targets: List[Dict[str, Any]] = []
        errors: List[Dict[str, str]] = []
        for r in repo_list:
            repo_path = self.repo_dir(r)
            if not repo_path:
                errors.append({"repo": r, "error": "repo_missing", "message": "镜像中无该仓库"})
                continue
            try:
                res = mf.resolve_repo(r, info["version"], platform=platform)
            except RepoVersionError as exc:
                errors.append({"repo": r, "error": exc.reason, "message": str(exc)})
                continue
            except ManifestError as exc:
                errors.append({"repo": r, "error": "resolve_error", "message": str(exc)})
                continue
            t = dict(res)
            t["repo_dir"] = str(repo_path)
            t["manifest_version"] = info["version"]
            targets.append(t)
        if canon and not targets:
            return info, [], errors, "repo_version_unavailable"
        return info, targets, errors, None

    def _cache_key_for(self, tool: str, **kwargs: Any) -> str:
        # 把 manifest mtime 纳入 key：新版本同步后缓存自动失效
        try:
            mt = self.manifest_path.stat().st_mtime_ns
        except OSError:
            mt = 0
        return _cache_key(tool, mt, json.dumps(kwargs, ensure_ascii=False, sort_keys=True, default=str))

    # ── 文件读取（带缓存） ─────────────────────────────────
    def _read_text_cached(
        self,
        repo_dir: str,
        commit: str,
        path: str,
        timeout: float = 4.0,
    ) -> Optional[str]:
        key = (repo_dir, commit, path)
        with _FILE_CACHE_LOCK:
            hit = _FILE_CACHE.get(key)
            if hit is not None:
                _FILE_CACHE.move_to_end(key)
                return hit
        txt = show_file(repo_dir, commit, path, timeout=timeout)
        if txt is not None:
            with _FILE_CACHE_LOCK:
                _FILE_CACHE[key] = txt
                _FILE_CACHE.move_to_end(key)
                while len(_FILE_CACHE) > _FILE_CACHE_MAX:
                    _FILE_CACHE.popitem(last=False)
        return txt

    # ── 并行执行辅助 ──────────────────────────────────────
    @staticmethod
    def _run_parallel(
        jobs: Sequence[Any],
        fn,
        deadline: float,
        max_workers: int = 8,
    ) -> List[Any]:
        if not jobs:
            return []
        out: List[Any] = []
        workers = max(1, min(int(max_workers), len(jobs)))
        ex = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="codeintel")
        try:
            futs = [ex.submit(fn, job) for job in jobs]
            remaining = max(0.05, deadline - time.monotonic())
            done, pending = futures_wait(futs, timeout=remaining)
            for fut in done:
                try:
                    out.append(fut.result())
                except Exception:  # noqa: BLE001
                    continue
            for fut in pending:
                fut.cancel()
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
        return out

    # ── search_code ───────────────────────────────────────
    def search_code(
        self,
        query: str,
        *,
        repo: Optional[str] = None,
        version: Optional[str] = None,
        path_hint: Optional[str] = None,
        limit: Optional[int] = None,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            return {"tool": "search_code", "internal_only": True, "error": "empty_query",
                    "message": "query 不能为空", "results": []}
        ck = self._cache_key_for("search_code", query=q, repo=repo, version=version,
                                 path_hint=path_hint, limit=limit)
        cached = _CACHE.get(ck)
        if cached is not None:
            return dict(cached, cached=True)
        t_start = time.monotonic()
        budget = float(timeout_s if timeout_s is not None else tool_timeout_s())
        deadline = t_start + max(0.5, budget - 0.25)
        limit_n = int(limit or max_search_results())
        limit_n = max(1, min(10, limit_n))
        terms = extract_terms(q, 10) or [q[:60]]
        info, targets, errors, fatal = self._resolve_targets(version, repo)
        if fatal:
            return {
                "tool": "search_code", "internal_only": True,
                "error": fatal, "errors": errors,
                "version": info.get("version"), "results": [],
            }
        hint = str(path_hint or "").strip().lower()
        if ".." in hint or hint.startswith("/") or "\\" in hint:
            hint = ""

        def _search_one(t: Dict[str, Any]) -> Dict[str, Any]:
            repo_name = t["repo"]
            repo_path = t["repo_dir"]
            commit = t["commit"]
            rem = max(0.2, min(2.2, deadline - time.monotonic()))
            try:
                hits = grep_commit(
                    repo_path, commit, terms,
                    pathspecs=SOURCE_PATHSPECS,
                    timeout=rem,
                    max_output_chars=260_000,
                )
            except GitTimeout:
                return {"repo": repo_name, "hits": [], "error": "timeout"}
            except Exception as exc:  # noqa: BLE001
                return {"repo": repo_name, "hits": [], "error": str(exc)[:120]}
            filtered = []
            for path, line_no, line_text in hits:
                if not is_source_path(path):
                    continue
                if hint and hint not in path.lower():
                    continue
                filtered.append((path, line_no, line_text))
                if len(filtered) >= 160:
                    break
            return {"repo": repo_name, "target": t, "hits": filtered}

        raw_results = self._run_parallel(targets, _search_one, deadline, max_workers=8)
        all_candidates: List[Dict[str, Any]] = []
        search_errors: List[Dict[str, str]] = list(errors)
        searched_repos = 0
        for item in raw_results:
            if item.get("error"):
                search_errors.append({"repo": item.get("repo"), "error": item.get("error")})
            if item.get("hits"):
                searched_repos += 1
            t = item.get("target") or {}
            repo_name = item.get("repo") or t.get("repo")
            if not t:
                continue
            hits = item.get("hits") or []
            if not hits:
                continue
            # 按文件聚合，单文件最多取 2 个候选行
            per_file: Dict[str, List[Tuple[int, str]]] = {}
            for path, line_no, line_text in hits:
                per_file.setdefault(path, []).append((line_no, line_text))
            for path, rows in per_file.items():
                rows.sort(key=lambda x: x[0])
                chosen_rows: List[Tuple[int, str, float]] = []
                for line_no, line_text in rows:
                    sc, matched = score_text_match(line_text, terms)
                    psc, pmatched = score_text_match(path, terms)
                    sc += psc * 2.0
                    # 源码行优先于文档/配置；测试/样例/脚本降权
                    lowp = path.lower()
                    if lowp.endswith(".md"):
                        sc *= 0.55
                    elif lowp.endswith((".json", ".yaml", ".yml", ".xml")):
                        sc *= 0.8
                    if "test" in lowp or "sample" in lowp or "demo" in lowp or lowp.startswith("script/"):
                        sc *= 0.55
                    if hint and hint in lowp:
                        sc *= 1.5
                    # 定义/赋值/错误码行提权
                    if re.search(r"\b(def|class|function|enum|interface|const)\b|=", line_text) or re.search(r"\d{4,}", line_text):
                        sc += 1.2
                    if sc > 0:
                        chosen_rows.append((line_no, line_text, sc))
                chosen_rows.sort(key=lambda x: -x[2])
                for line_no, line_text, sc in chosen_rows[:2]:
                    all_candidates.append({
                        "target": t, "repo": repo_name, "path": path,
                        "hit_line": line_no, "hit_text": line_text, "score": sc,
                    })

        all_candidates.sort(key=lambda x: -x["score"])
        # 构造上下文片段：同文件去重，最多 top N
        results: List[Dict[str, Any]] = []
        seen_file_lines: set = set()
        for cand in all_candidates:
            if len(results) >= limit_n:
                break
            if time.monotonic() >= deadline:
                break
            file_key = (cand["repo"], cand["target"]["commit"], cand["path"], cand["hit_line"])
            if file_key in seen_file_lines:
                continue
            t = cand["target"]
            rem = max(0.2, min(1.8, deadline - time.monotonic()))
            src = self._read_text_cached(t["repo_dir"], t["commit"], cand["path"], timeout=rem)
            if src is None:
                continue
            lines = src.split("\n")
            snippet, start, end, symbol = _build_snippet(lines, cand["hit_line"], cand["path"])
            if not snippet:
                continue
            seen_file_lines.add(file_key)
            results.append({
                "repo": cand["repo"],
                "version": info["version"],
                "effective_version": t.get("effective_version"),
                "commit": t["commit"],
                "tag": t.get("tag"),
                "inherited_from": t.get("inherited_from"),
                "fallback_from": t.get("fallback_from"),
                "path": cand["path"],
                "start_line": start,
                "end_line": end,
                "symbol": symbol,
                "snippet": sanitize_secret_text(snippet),
                "matched_terms": [x for x in terms if x.lower() in (cand["hit_text"] + " " + cand["path"]).lower()],
                "internal_only": True,
            })

        # 对 resolve 失败/超时的仓库生成简短 notes（不暴露内部路径文本给用户，仅模型可见）
        notes: List[str] = []
        if info.get("assumed_latest"):
            notes.append(f"未指定版本，默认按最新正式版 {info['version']} 查询")
        if info.get("type") == "patch":
            notes.append(f"{info['version']} 为补丁版本（基于 {info.get('based_on')}），补丁未打 tag 的仓库继承基础版本")
        inherited_repos = sorted({r["repo"] for r in results if r.get("inherited_from")})
        if inherited_repos:
            notes.append(f"以下仓库该补丁未单独打 tag，使用基础版本代码：{', '.join(inherited_repos)}")
        if not results:
            notes.append("未在该版本的代码中找到与查询匹配的证据，不要编造实现细节")

        out = {
            "tool": "search_code",
            "internal_only": True,
            "version": info["version"],
            "requested_version": info.get("requested_version"),
            "version_type": info.get("type"),
            "based_on": info.get("based_on"),
            "assumed_latest": info.get("assumed_latest", False),
            "query": q,
            "terms": terms,
            "results": results,
            "searched_repos": len(targets),
            "errors": search_errors[:12],
            "notes": notes,
            "elapsed_ms": round((time.monotonic() - t_start) * 1000),
        }
        _CACHE.set(ck, out)
        return out

    # ── read_code（内部辅助） ─────────────────────────────
    def read_code(
        self,
        version: str,
        repo: str,
        path: str,
        start_line: int = 1,
        end_line: Optional[int] = None,
        *,
        max_lines: int = 120,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        repo_c = canonical_repo(repo)
        if not repo_c:
            return {"tool": "read_code", "internal_only": True, "error": "unknown_repo",
                    "message": f"未知仓库 {repo}"}
        raw_path = str(path or "").strip().replace("\\", "/")
        while raw_path.startswith("./"):
            raw_path = raw_path[2:]
        if not raw_path or raw_path.startswith("/") or ".." in raw_path.split("/") or "\x00" in raw_path:
            return {"tool": "read_code", "internal_only": True, "error": "invalid_path",
                    "message": "路径不合法"}
        if is_excluded_path(raw_path) or not is_source_path(raw_path):
            return {"tool": "read_code", "internal_only": True, "error": "excluded_path",
                    "message": "该文件不在可检索范围内"}
        info, targets, errors, fatal = self._resolve_targets(version, repo_c)
        if fatal or not targets:
            return {"tool": "read_code", "internal_only": True, "error": fatal or "repo_unavailable",
                    "message": "；".join(e.get("message", "") for e in errors[:2])}
        t = targets[0]
        try:
            start = max(1, int(start_line or 1))
            end = int(end_line) if end_line is not None else start + 40
        except (TypeError, ValueError):
            return {"tool": "read_code", "internal_only": True, "error": "invalid_lines",
                    "message": "行号不合法"}
        if end < start:
            start, end = end, start
        start = max(1, start)
        if end - start + 1 > max_lines:
            end = start + max_lines - 1
        budget = float(timeout_s if timeout_s is not None else tool_timeout_s())
        src = self._read_text_cached(t["repo_dir"], t["commit"], raw_path, timeout=max(0.5, budget - 0.2))
        if src is None:
            return {"tool": "read_code", "internal_only": True, "error": "file_not_found",
                    "message": "该版本下不存在此文件或不可读"}
        lines = src.split("\n")
        total = len(lines)
        if start > total:
            return {"tool": "read_code", "internal_only": True, "error": "line_out_of_range",
                    "message": f"起始行超出文件总行数 {total}"}
        end = min(end, total)
        snippet = "\n".join(lines[start - 1:end])
        truncated = len(snippet) > 6000
        if truncated:
            snippet = snippet[:6000]
        symbol = _find_enclosing_symbol(lines, start)
        return {
            "tool": "read_code",
            "internal_only": True,
            "version": info["version"],
            "effective_version": t.get("effective_version"),
            "repo": repo_c,
            "commit": t["commit"],
            "path": raw_path,
            "start_line": start,
            "end_line": end,
            "total_lines": total,
            "symbol": symbol,
            "snippet": sanitize_secret_text(snippet),
            "truncated": truncated,
        }

    # ── lookup_fact ───────────────────────────────────────
    def lookup_fact(
        self,
        domain: str = "",
        key: str = "",
        *,
        version: Optional[str] = None,
        repo: Optional[str] = None,
        limit: Optional[int] = None,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        k = str(key or "").strip()
        if not k:
            return {"tool": "lookup_fact", "internal_only": True, "error": "empty_key",
                    "message": "key 不能为空", "facts": []}
        dom = str(domain or "").strip()
        ck = self._cache_key_for("lookup_fact", domain=dom, key=k, version=version, repo=repo, limit=limit)
        cached = _CACHE.get(ck)
        if cached is not None:
            return dict(cached, cached=True)
        t_start = time.monotonic()
        budget = float(timeout_s if timeout_s is not None else tool_timeout_s())
        deadline = t_start + max(0.5, budget - 0.25)
        limit_n = max(1, min(30, int(limit or max_fact_results())))
        terms = extract_terms(k, 10) or [k[:60]]
        info, targets, errors, fatal = self._resolve_targets(version, repo)
        if fatal:
            return {"tool": "lookup_fact", "internal_only": True, "error": fatal,
                    "errors": errors, "version": info.get("version"), "facts": []}

        facts: List[Dict[str, Any]] = []
        source_used = ""
        domain_relaxed = False

        # 1) 预构建事实索引（若存在且包含该版本）
        idx = _load_facts_index(self._facts_index_override)
        if idx:
            vdata = (idx.get("versions") or {}).get(info["version"])
            idx_facts = []
            if isinstance(vdata, dict):
                idx_facts = vdata.get("facts") or []
            elif isinstance(vdata, list):
                idx_facts = vdata
            if idx_facts:
                raw_idx: List[Dict[str, Any]] = []
                for f in idx_facts:
                    if not isinstance(f, dict):
                        continue
                    if repo and canonical_repo(repo) and f.get("repo") != canonical_repo(repo):
                        continue
                    if not fact_matches_terms(f, terms):
                        continue
                    raw_idx.append(dict(f))
                if raw_idx:
                    _filtered = filter_facts_by_domain(raw_idx, dom) if dom else raw_idx
                    if _filtered:
                        facts = _filtered
                    else:
                        # domain 是模型给的提示，猜错时放宽而不是直接返回空
                        facts = raw_idx
                        domain_relaxed = True
                    source_used = "facts_index"

        # 2) 按需源码扫描（索引无命中/无索引/版本不在索引里）
        if not facts:
            def _scan_one(t: Dict[str, Any]) -> List[Dict[str, Any]]:
                repo_name = t["repo"]
                repo_path = t["repo_dir"]
                commit = t["commit"]
                rem = max(0.2, min(2.4, deadline - time.monotonic()))
                try:
                    hits = grep_commit(
                        repo_path, commit, terms,
                        pathspecs=SOURCE_PATHSPECS,
                        timeout=rem,
                        max_output_chars=260_000,
                    )
                except Exception:  # noqa: BLE001
                    return []
                per_file: Dict[str, List[int]] = {}
                for path, line_no, line_text in hits:
                    if not is_source_path(path):
                        continue
                    per_file.setdefault(path, []).append(line_no)
                    if len(per_file) >= 80:
                        break
                out: List[Dict[str, Any]] = []
                for path, line_nos in per_file.items():
                    if time.monotonic() >= deadline:
                        break
                    rem2 = max(0.2, min(1.5, deadline - time.monotonic()))
                    src = self._read_text_cached(repo_path, commit, path, timeout=rem2)
                    if src is None:
                        continue
                    low = path.lower()
                    if low.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".vue")):
                        file_facts = extract_file_facts(src, path)
                        matched = [f for f in file_facts if fact_matches_terms(f, terms)]
                    else:
                        file_facts = extract_facts_around_lines(src, path, line_nos[:10])
                        matched = [f for f in file_facts if fact_matches_terms(f, terms)]
                        if not matched:
                            matched = file_facts[:4]
                    if not matched and low.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".vue")):
                        # 命中行附近做行级兜底（例如复杂表达式/装饰器）
                        around = extract_facts_around_lines(src, path, line_nos[:10])
                        matched = [f for f in around if fact_matches_terms(f, terms)]
                    for f in matched[:25]:
                        f = dict(f)
                        f["repo"] = repo_name
                        f["version"] = info["version"]
                        f["commit"] = commit
                        f["inherited_from"] = t.get("inherited_from")
                        f["source"] = "source_scan"
                        f["internal_only"] = True
                        out.append(f)
                    if len(out) >= 120:
                        break
                return out

            raw = self._run_parallel(targets, _scan_one, deadline, max_workers=8)
            for part in raw:
                facts.extend(part)
            source_used = "source_scan"

        # 只保留确实与检索词相关的（预置索引可能宽泛匹配）
        if terms:
            filtered = [f for f in facts if fact_matches_terms(f, terms)]
            if filtered:
                facts = filtered
        # 过滤/打分/去重（domain 过滤后为空时放宽，避免模型 domain 猜错拿空）
        if dom:
            _dom_filtered = filter_facts_by_domain(facts, dom)
            if _dom_filtered:
                facts = _dom_filtered
            elif facts:
                domain_relaxed = True

        def _score(f: Dict[str, Any]) -> float:
            sc = 0.0
            kl = str(f.get("key", "")).lower()
            nl = str(f.get("name", "")).lower()
            for t in terms:
                tl = str(t).lower()
                if kl == tl:
                    sc += 8.0
                elif kl and (tl in kl or kl in tl):
                    sc += 4.0
                if nl.endswith("." + tl) or nl == tl:
                    sc += 4.0
                if tl in str(f.get("label", "")).lower():
                    sc += 1.5
                if tl in str(f.get("value", "")).lower():
                    sc += 1.0
            path = str(f.get("path", "")).lower()
            if path.endswith((".md", ".txt")):
                sc *= 0.55
            elif path.endswith((".json", ".yaml", ".yml")):
                sc *= 0.8
            if "test" in path or "sample" in path:
                sc *= 0.55
            if f.get("kind") in ("error_code", "enum", "default", "field", "api"):
                sc += 1.0
            return sc

        # 去重（相同 repo/path/line/key/value），同时按文件限制 2 条，保证多样性
        deduped: List[Dict[str, Any]] = []
        seen = set()
        per_file_count: Dict[Tuple[str, str], int] = {}
        facts.sort(key=lambda x: -_score(x))
        for f in facts:
            sig = (f.get("repo"), f.get("path"), f.get("line"), f.get("kind"), f.get("key"), f.get("value"))
            if sig in seen:
                continue
            seen.add(sig)
            fk = (str(f.get("repo")), str(f.get("path")))
            if per_file_count.get(fk, 0) >= 3:
                continue
            per_file_count[fk] = per_file_count.get(fk, 0) + 1
            f["score"] = round(_score(f), 2)
            deduped.append(f)
            if len(deduped) >= limit_n:
                break
        # 为每条事实附上精简上下文（内部）
        for f in deduped:
            repo_name = f.get("repo")
            if not repo_name or not f.get("path"):
                continue
            tmatch = next((t for t in targets if t["repo"] == repo_name), None)
            if not tmatch:
                continue
            rem = max(0.2, min(1.2, deadline - time.monotonic()))
            src = self._read_text_cached(tmatch["repo_dir"], f.get("commit") or tmatch["commit"],
                                         f["path"], timeout=rem)
            if src:
                lines = src.split("\n")
                ln = int(f.get("line") or 0)
                if 1 <= ln <= len(lines):
                    f["context"] = sanitize_secret_text(
                        "\n".join(lines[max(0, ln - 2):min(len(lines), ln + 1)])[:600]
                    )

        notes: List[str] = []
        if info.get("assumed_latest"):
            notes.append(f"未指定版本，默认按最新正式版 {info['version']} 查询")
        if info.get("type") == "patch":
            notes.append(f"{info['version']} 为补丁版本（基于 {info.get('based_on')}）")
        if domain_relaxed:
            notes.append(f"domain={dom} 下无匹配，已放宽返回其他类型事实")
        if not deduped:
            notes.append("未找到匹配事实；请勿编造字段/错误码/默认值")

        out = {
            "tool": "lookup_fact",
            "internal_only": True,
            "version": info["version"],
            "requested_version": info.get("requested_version"),
            "version_type": info.get("type"),
            "based_on": info.get("based_on"),
            "assumed_latest": info.get("assumed_latest", False),
            "domain": dom,
            "key": k,
            "terms": terms,
            "source": source_used,
            "facts": deduped,
            "errors": errors[:10],
            "notes": notes,
            "elapsed_ms": round((time.monotonic() - t_start) * 1000),
        }
        _CACHE.set(ck, out)
        return out

    # ── search_version_diff ───────────────────────────────
    def search_version_diff(
        self,
        from_version: Optional[str] = None,
        to_version: Optional[str] = None,
        query: str = "",
        *,
        repo: Optional[str] = None,
        limit: Optional[int] = None,
        timeout_s: Optional[float] = None,
    ) -> Dict[str, Any]:
        q = str(query or "").strip()
        mf = self.manifest()
        to_norm = normalize_version(to_version)
        from_norm = normalize_version(from_version)
        # to_version 支持缺省时把 from_version 当 to（单版本提问如「2.10.1.1修了什么」）
        if not to_norm and from_norm:
            to_norm, from_norm = from_norm, None
        if not to_norm:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": "missing_version", "message": "需要提供 from_version 和 to_version"}
        try:
            to_info = mf.resolve(to_norm)
        except UnknownVersionError as exc:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": "unknown_version",
                    "message": f"未识别版本 {exc.version}；示例：{', '.join(mf.list_versions()[-8:])}"}
        # from 缺省：补丁版本取 based_on；正式版取上一正式版
        if not from_norm:
            based = to_info.get("based_on")
            if to_info.get("type") == "patch" and based:
                from_norm = str(based)
            else:
                prev = mf.previous_release(to_norm)
                if prev:
                    from_norm = prev
        if not from_norm:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": "missing_from_version", "message": "无法推断起始版本，请提供 from_version"}
        try:
            from_info = mf.resolve(from_norm)
        except UnknownVersionError as exc:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": "unknown_from_version", "message": f"未识别起始版本 {exc.version}"}
        from_v, to_v = from_info["version"], to_info["version"]
        if from_v == to_v:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": "same_version", "message": "from_version 与 to_version 相同"}
        ck = self._cache_key_for("search_version_diff", from_version=from_v, to_version=to_v,
                                 query=q, repo=repo, limit=limit)
        cached = _CACHE.get(ck)
        if cached is not None:
            return dict(cached, cached=True)
        t_start = time.monotonic()
        budget = float(timeout_s if timeout_s is not None else tool_timeout_s())
        deadline = t_start + max(0.6, budget - 0.25)
        limit_n = max(1, min(12, int(limit or max_diff_results())))
        terms = extract_terms(q, 10) if q else []
        is_patch_target = bool(to_info.get("type") == "patch" or to_info.get("inferred"))

        from_info_v, from_targets, from_errors, fatal_from = self._resolve_targets(from_v, repo)
        to_info_v, to_targets, to_errors, fatal_to = self._resolve_targets(to_v, repo)
        if fatal_from or fatal_to:
            return {"tool": "search_version_diff", "internal_only": True,
                    "error": fatal_from or fatal_to,
                    "errors": (from_errors + to_errors)[:8],
                    "from_version": from_v, "to_version": to_v}

        from_map = {t["repo"]: t for t in from_targets}
        to_map = {t["repo"]: t for t in to_targets}
        common_repos = [r for r in ALL_SEARCH_REPOS if r in from_map and r in to_map]

        def _diff_one_repo(repo_name: str) -> Dict[str, Any]:
            ft, tt = from_map[repo_name], to_map[repo_name]
            fc, tc = ft["commit"], tt["commit"]
            base_out = {
                "repo": repo_name,
                "from_commit": fc,
                "to_commit": tc,
                "from_version": from_v,
                "to_version": to_v,
                "from_effective_version": ft.get("effective_version"),
                "to_effective_version": tt.get("effective_version"),
                "from_inherited_from": ft.get("inherited_from"),
                "to_inherited_from": tt.get("inherited_from"),
                "from_fallback_from": ft.get("fallback_from"),
                "to_fallback_from": tt.get("fallback_from"),
            }
            if fc == tc:
                return dict(base_out, unchanged=True, commits=[], commit_count=0)
            repo_dir = tt["repo_dir"]
            rem = max(0.25, min(2.6, deadline - time.monotonic()))
            try:
                raw = run_git(
                    repo_dir,
                    [
                        "log", "--no-merges", "--name-only",
                        "--format=%x1e%H%x09%an%x09%aI%x09%s",
                        f"{fc}..{tc}",
                    ],
                    timeout=rem,
                    max_output_chars=1_200_000,
                )
            except GitTimeout:
                return dict(base_out, error="timeout", commits=[], commit_count=0)
            except Exception as exc:  # noqa: BLE001
                return dict(base_out, error=str(exc)[:120], commits=[], commit_count=0)
            commits: List[Dict[str, Any]] = []
            for rec in raw.split("\x1e"):
                if not rec.strip():
                    continue
                lines = rec.split("\n")
                if not lines:
                    continue
                header = lines[0].split("\t", 3)
                if len(header) < 4:
                    continue
                sha, author, date_s, subject = header[0].strip(), header[1].strip(), header[2].strip(), header[3].strip()
                if not subject or subject.lower().startswith(("merge branch", "merge remote", "merge pull")):
                    continue
                files = []
                for ln in lines[1:]:
                    p = ln.strip()
                    if p and not is_excluded_path(p):
                        files.append(p)
                files = files[:40]
                text_for_score = subject + " " + " ".join(files)
                sc, matched = score_text_match(text_for_score, terms) if terms else (0.0, 0)
                # 路径精确命中提权
                for t in terms:
                    if any(t.lower() in f.lower() for f in files):
                        sc += 1.5
                if is_patch_target:
                    sc += 0.5
                commits.append({
                    "sha": sha,
                    "short_sha": sha[:12],
                    "author": author[:60],
                    "date": date_s[:19],
                    "subject": subject[:220],
                    "files_count": len(files),
                    "files": files[:12],
                    "score": round(sc, 2),
                    "matched_terms": matched,
                })
            commits.sort(key=lambda c: (-c["score"], c.get("date", "")), reverse=False)
            # 同分时新日期靠前：再做一次稳定排序
            commits.sort(key=lambda c: c.get("date", ""), reverse=True)
            commits.sort(key=lambda c: -c["score"])
            return dict(base_out, unchanged=False, commits=commits, commit_count=len(commits))

        raw_changes = self._run_parallel(common_repos, _diff_one_repo, deadline, max_workers=8)
        changes: List[Dict[str, Any]] = []
        total_commits = 0
        matched_any = False
        for ch in raw_changes:
            if ch.get("unchanged") or ch.get("error"):
                if ch.get("error"):
                    changes.append(ch)
                continue
            total_commits += ch.get("commit_count", 0)
            commits = ch.get("commits") or []
            if terms:
                matched = [c for c in commits if c.get("score", 0) > 0]
                if matched:
                    matched_any = True
                if is_patch_target:
                    # 补丁摘要：即使 query 未命中提交文案，也要汇总可见变更
                    merged = list(matched)
                    for c in commits:
                        if c not in merged:
                            merged.append(c)
                    selected = merged
                else:
                    selected = matched
            else:
                selected = commits
                matched_any = matched_any or bool(commits)
            # 每仓库最多 3~4 个提交，防止大区间 diff 爆炸
            selected = selected[:4 if is_patch_target else 3]
            for c in selected:
                rem = max(0.2, min(1.5, deadline - time.monotonic()))
                hunks = _commit_hunks(repo_dir_for_repo(tt := to_map[ch["repo"]]), c["sha"], terms, rem)
                c["hunks"] = hunks
                c["fields"] = _extract_changed_tokens(hunks)
                c["files"] = [f for f in (c.get("files") or []) if not is_excluded_path(f)][:6]
                c.pop("files_count", None)
                c.pop("score", None)
                c.pop("matched_terms", None)
            if selected:
                changes.append({
                    "repo": ch["repo"],
                    "from_commit": ch["from_commit"],
                    "to_commit": ch["to_commit"],
                    "from_effective_version": ch.get("from_effective_version"),
                    "to_effective_version": ch.get("to_effective_version"),
                    "from_inherited_from": ch.get("from_inherited_from"),
                    "to_inherited_from": ch.get("to_inherited_from"),
                    "from_fallback_from": ch.get("from_fallback_from"),
                    "to_fallback_from": ch.get("to_fallback_from"),
                    "commit_count": ch.get("commit_count", 0),
                    "commits": selected,
                })
        changes.sort(key=lambda x: -x.get("commit_count", 0))
        changes = changes[:max(limit_n, 4)]

        if is_patch_target:
            matched_any = matched_any or bool(changes)

        # 关联版本历史（公开的版本说明，按 query 做相关性排序）
        notes_doc = _release_notes_for(to_v, q, terms)
        out = {
            "tool": "search_version_diff",
            "internal_only": True,
            "from_version": from_v,
            "from_assumed_latest": False,
            "to_version": to_v,
            "to_assumed_latest": to_info.get("assumed_latest", False),
            "type": to_info.get("type"),
            "based_on": to_info.get("based_on"),
            "inferred": bool(to_info.get("inferred")),
            "inferred_summary": to_info.get("inferred_summary", ""),
            "query": q,
            "terms": terms,
            "matched": bool(matched_any),
            "total_commits": total_commits,
            "commits_scanned": total_commits,
            "changed_repos": [c["repo"] for c in changes],
            "changes": changes,
            "release_notes": notes_doc,
            "notes": _diff_notes(from_v, to_v, to_info, bool(changes), matched_any, terms),
            "elapsed_ms": round((time.monotonic() - t_start) * 1000),
        }
        _CACHE.set(ck, out)
        return out


def repo_dir_for_repo(target: Dict[str, Any]) -> str:
    return str(target.get("repo_dir", ""))


def _diff_notes(
    from_v: str,
    to_v: str,
    to_info: Dict[str, Any],
    has_changes: bool,
    matched: bool,
    terms: List[str],
) -> List[str]:
    notes: List[str] = []
    if to_info.get("type") == "patch":
        notes.append(
            f"{to_v} 为补丁版本（基于 {to_info.get('based_on')}），以下变更为根据提交记录自动推断，"
            "不代表官方发布原因"
        )
    if to_info.get("inferred_summary"):
        notes.append(str(to_info["inferred_summary"])[:600])
    if not has_changes:
        notes.append("两个版本在纳入范围内的代码仓库中未发现差异")
    elif terms and not matched:
        notes.append("未发现与查询直接相关的代码变更；不要强行归因，可结合版本说明/配置/环境排查")
    return notes


def _release_notes_for(version: str, query: str, terms: List[str]) -> Dict[str, Any]:
    data = _load_release_notes()
    versions = data.get("versions") if isinstance(data, dict) else None
    if not isinstance(versions, dict):
        return {"version": version, "available": False, "features": [], "bugs": []}
    key = f"v{version}"
    entry = versions.get(key) or versions.get(version)
    if not isinstance(entry, dict):
        return {"version": version, "available": False, "features": [], "bugs": []}
    feats = [x for x in (entry.get("features") or []) if isinstance(x, dict)]
    bugs = [x for x in (entry.get("bugs") or []) if isinstance(x, dict)]

    def _rank(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        def sc(it):
            title = str(it.get("title") or "")
            s, m = score_text_match(title, terms) if terms else (0.0, 0)
            if not terms or m:
                s += 0.5
            return s
        items = sorted(items, key=lambda x: -sc(x))
        if terms:
            picked = [x for x in items if sc(x) > 0.5]
            if picked:
                items = picked
        out = []
        for x in items[:10]:
            out.append({
                "id": str(x.get("id") or ""),
                "title": str(x.get("title") or "")[:120],
                "stage": x.get("stage"),
                "resolution": x.get("resolution"),
            })
        return out

    return {
        "version": version,
        "available": True,
        "date": entry.get("date", ""),
        "features": _rank(feats),
        "bugs": _rank(bugs),
        "feature_count": len(feats),
        "bug_count": len(bugs),
    }


def _find_enclosing_symbol(lines: List[str], line_no: int) -> str:
    if not lines:
        return ""
    idx = min(len(lines) - 1, max(0, int(line_no) - 1))
    for i in range(idx, -1, -1):
        m = _PY_SYMBOL_RE.match(lines[i]) or _TS_SYMBOL_RE.match(lines[i])
        if m:
            name = next((g for g in m.groups() if g), "")
            if name:
                return name
    return ""


def _build_snippet(lines: List[str], hit_line: int, path: str) -> Tuple[str, int, int, str]:
    """围绕命中行构造局部片段（≤34 行/1100 字），带函数/类边界。"""
    if not lines:
        return "", 0, 0, ""
    idx = max(1, min(len(lines), int(hit_line)))
    low = (path or "").lower()
    symbol = ""
    def_line = None
    max_up = 80 if low.endswith((".py", ".ts", ".tsx", ".js", ".jsx", ".vue")) else 15
    for i in range(idx - 1, max(-1, idx - 1 - max_up), -1):
        m = _PY_SYMBOL_RE.match(lines[i]) or _TS_SYMBOL_RE.match(lines[i])
        if m:
            symbol = next((g for g in m.groups() if g), "")
            def_line = i + 1
            break
    start = idx - 4
    if def_line and idx - def_line <= 40:
        # 包含装饰器行
        start = max(1, def_line - 2)
    start = max(1, min(start, idx))
    max_lines = 32
    end = min(len(lines), max(idx + 10, start + 18))
    if end - start + 1 > max_lines:
        # 优先保证命中行在窗口内
        if idx - start >= max_lines - 6:
            start = max(1, idx - 12)
        end = min(len(lines), start + max_lines - 1)
        start = max(1, end - max_lines + 1)
    snippet = "\n".join(lines[start - 1:end])
    if len(snippet) > 1100:
        # 截取命中行附近
        snippet = snippet[:1100]
    return snippet, start, end, symbol


_DIFF_FILE_RE = re.compile(r"^diff --git a/(.+?) b/(.+?)$")
_HUNK_RE = re.compile(r"^@@\s+[^@]+@@")


def _commit_hunks(repo_dir: str, sha: str, terms: List[str], timeout: float = 1.5) -> List[Dict[str, Any]]:
    """提取单个提交的受限 hunk 摘要（内部证据）。"""
    if not repo_dir or not sha:
        return []
    try:
        raw = run_git(
            repo_dir,
            ["show", "--format=", "--no-color", "--no-ext-diff", "--no-textconv",
             "--unified=1", sha, "--", *DIFF_PATHSPECS],
            timeout=max(0.25, timeout),
            max_output_chars=140_000,
        )
    except Exception:  # noqa: BLE001
        return []
    hunks: List[Dict[str, Any]] = []
    cur_path = ""
    cur_header = ""
    cur_added: List[str] = []
    cur_removed: List[str] = []

    def flush():
        nonlocal cur_added, cur_removed, cur_header, cur_path
        if cur_path and (cur_added or cur_removed):
            # 相关性过滤：有 query terms 时优先保留命中词 hunk；最多 3 hunk/文件
            combined = " ".join(cur_added + cur_removed)
            hit = True
            if terms:
                _s, m = score_text_match(cur_path + " " + combined, terms)
                hit = m > 0
            if hit:
                hunks.append({
                    "path": cur_path,
                    "header": cur_header[:120],
                    "added": [sanitize_secret_text(x)[:180] for x in cur_added[:6]],
                    "removed": [sanitize_secret_text(x)[:180] for x in cur_removed[:4]],
                })
        cur_added, cur_removed, cur_header = [], [], ""

    for line in raw.split("\n"):
        m = _DIFF_FILE_RE.match(line)
        if m:
            flush()
            cur_path = m.group(2).strip()
            if is_excluded_path(cur_path) or not is_source_path(cur_path):
                cur_path = ""
            continue
        if not cur_path:
            continue
        if _HUNK_RE.match(line):
            flush()
            cur_header = line.strip()
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            if len(cur_added) < 8:
                cur_added.append(line[1:].strip())
        elif line.startswith("-"):
            if len(cur_removed) < 6:
                cur_removed.append(line[1:].strip())
        if len(hunks) >= 12:
            break
    flush()
    return hunks[:12]


_TOKEN_PATTERNS = [
    re.compile(r"\b(?:def|class|function|const|enum|interface)\s+([A-Za-z_]\w*)"),
    re.compile(r"['\"]?([A-Za-z_]\w*)['\"]?\s*[:=]\s*"),
    re.compile(r"\b([A-Za-z_]\w*)\s*\("),
]
_NUM_CODE_RE = re.compile(r"\b\d{4,5}\b")


def _extract_changed_tokens(hunks: List[Dict[str, Any]]) -> List[str]:
    tokens: List[str] = []
    seen = set()

    def add(tok: str) -> None:
        if tok and tok not in seen and len(tok) >= 2:
            seen.add(tok)
            tokens.append(tok)

    for h in hunks:
        for line in (h.get("added") or []) + (h.get("removed") or []):
            for m in _NUM_CODE_RE.finditer(line):
                add(m.group(0))
            for rx in _TOKEN_PATTERNS:
                for m in rx.finditer(line):
                    g = m.group(1)
                    if g and g not in ("self", "cls", "true", "false", "null", "None", "return", "if", "else", "for", "while"):
                        add(g)
            if len(tokens) >= 18:
                break
        if len(tokens) >= 18:
            break
    return tokens[:18]


# 单例缓存：路径变化（测试/环境切换）时重建
_SERVICE_LOCK = threading.RLock()
_SERVICE_CACHE: Dict[Tuple[str, str, str], "CodeIntelService"] = {}


def get_code_intel_service(
    *,
    repos_dir: Optional[Path | str] = None,
    manifest_path: Optional[Path | str] = None,
    facts_index_path: Optional[Path | str] = None,
) -> CodeIntelService:
    rd = str(Path(repos_dir).resolve()) if repos_dir else str(default_repos_dir().resolve())
    mp = str(Path(manifest_path).resolve()) if manifest_path else str(default_manifest_path().resolve())
    fi = (
        str(Path(facts_index_path).resolve())
        if facts_index_path else str(default_facts_index_path().resolve())
    )
    key = (rd, mp, fi)
    with _SERVICE_LOCK:
        svc = _SERVICE_CACHE.get(key)
        if svc is None:
            svc = CodeIntelService(
                repos_dir=rd, manifest_path=mp, facts_index_path=fi,
            )
            _SERVICE_CACHE[key] = svc
        return svc


def clear_runtime_caches() -> None:
    _CACHE.clear()
    with _FILE_CACHE_LOCK:
        _FILE_CACHE.clear()
    with _MANIFEST_DATA_LOCK:
        _MANIFEST_DATA_CACHE.clear()
