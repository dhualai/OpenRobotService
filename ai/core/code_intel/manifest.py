"""release_manifest.json 加载、版本归一与解析。

顶层结构（与方案 3.4 一致）：{ "2.7.3": {...}, "2.10.1.1": {...}, ... }
每个版本记录：
  - type: release | patch
  - repos: { <仓库名>: <条目> }
    * release 条目：{tag, commit, core?, core_commit?, fallback_from?,
                    algorithm_packages?, algorithm_commits?}
    * patch 条目：{tag, commit, core?, core_commit?, changes?, ...} 或
                  {inherited_from: <base_version>}
  - patch 额外：based_on, inferred=True, inferred_summary
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .constants import (
    ALGORITHM_PACKAGE_TO_REPO,
    ALGORITHM_REPO_TO_PACKAGE,
    CORE_REPO,
    DELIVERY_REPOS,
    ALL_SEARCH_REPOS,
    canonical_repo,
)
from .settings import manifest_path

_VERSION_RE = re.compile(r"^[vV]?\s*(\d+)\.(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


class ManifestError(RuntimeError):
    pass


class UnknownVersionError(ManifestError):
    def __init__(self, version: str, available: Optional[List[str]] = None):
        self.version = version
        self.available = available or []
        super().__init__(f"未知版本: {version}")


class RepoVersionError(ManifestError):
    def __init__(self, repo: str, version: str, reason: str = "missing"):
        self.repo = repo
        self.version = version
        self.reason = reason
        super().__init__(f"版本 {version} 中无法解析仓库 {repo}: {reason}")


def normalize_version(raw: Any) -> Optional[str]:
    """归一版本号为无前导 v 的字符串；支持 2.7.3 / v2.7.3 / 2.10.1.1。

    两位版本（如 2.7）若给两位则保留为 2.7.0 语义？这里严格要求三段或四段；
    两位版本输入返回 None（避免误判）。
    """
    if raw is None:
        return None
    text = str(raw).strip()
    m = _VERSION_RE.match(text)
    if not m:
        return None
    major, minor, patch, quad = m.groups()
    if patch is None:
        return None
    if quad is not None:
        return f"{int(major)}.{int(minor)}.{int(patch)}.{int(quad)}"
    return f"{int(major)}.{int(minor)}.{int(patch)}"


def _version_key(version: str) -> Tuple[int, int, int, int]:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:\.(\d+))?$", version or "")
    if not m:
        return (0, 0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4) or 0))


def is_patch_version(version: str) -> bool:
    return str(version or "").count(".") == 3


class ReleaseManifest:
    def __init__(self, data: Dict[str, Any], path: Optional[Path] = None):
        self._data = {str(k): v for k, v in (data or {}).items() if isinstance(v, dict)}
        self.path = path

    @classmethod
    def load(cls, path: Optional[Path | str] = None) -> "ReleaseManifest":
        p = Path(path) if path else manifest_path()
        if not p.exists():
            raise ManifestError(f"版本清单不存在: {p}")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ManifestError(f"版本清单读取失败: {exc}") from exc
        if not isinstance(data, dict):
            raise ManifestError("版本清单格式错误")
        # 忽略可能的元数据键
        data = {k: v for k, v in data.items() if not k.startswith("_")}
        return cls(data, p)

    @property
    def data(self) -> Dict[str, Any]:
        return self._data

    def has_versions(self) -> bool:
        return bool(self._data)

    def list_versions(self, type_filter: Optional[str] = None) -> List[str]:
        out = []
        for ver, rec in self._data.items():
            if not isinstance(rec, dict):
                continue
            if type_filter and rec.get("type") != type_filter:
                continue
            if normalize_version(ver) is None:
                continue
            out.append(ver)
        return sorted(out, key=_version_key)

    def latest_release(self) -> Optional[str]:
        versions = self.list_versions("release")
        return versions[-1] if versions else None

    def previous_release(self, version: str) -> Optional[str]:
        norm = normalize_version(version)
        if not norm:
            return None
        releases = self.list_versions("release")
        prev = None
        for v in releases:
            if _version_key(v) < _version_key(norm):
                prev = v
            else:
                break
        return prev

    def _lookup_version(self, version: Optional[str]) -> Tuple[str, bool]:
        """返回 (canonical_version, assumed_latest)。"""
        if version is None or not str(version).strip():
            latest = self.latest_release()
            if not latest:
                raise ManifestError("版本清单为空，无法确定最新版本")
            return latest, True
        norm = normalize_version(version)
        if not norm:
            raise UnknownVersionError(str(version), self.list_versions())
        if norm in self._data:
            return norm, False
        # 兼容 2.10（两位）→ 取该系列最高正式版/补丁版
        raw = str(version).strip().lstrip("vV")
        prefix = raw + "."
        matches = [v for v in self.list_versions() if v.startswith(prefix)]
        if len(raw.split(".")) == 2 and matches:
            return sorted(matches, key=_version_key)[-1], False
        # 兼容传入 1.6.5 这类 Core 包版本？不作为 USP 版本解析
        raise UnknownVersionError(norm, self.list_versions())

    def record(self, version: Optional[str] = None) -> Tuple[str, Dict[str, Any], bool]:
        norm, assumed = self._lookup_version(version)
        rec = self._data.get(norm)
        if not isinstance(rec, dict):
            raise UnknownVersionError(str(version), self.list_versions())
        return norm, rec, assumed

    def resolve(self, version: Optional[str] = None) -> Dict[str, Any]:
        """解析版本元信息（不含具体仓库）：版本前提/补丁推断信息。"""
        norm, rec, assumed = self.record(version)
        out: Dict[str, Any] = {
            "version": norm,
            "requested_version": norm,
            "type": rec.get("type") or ("patch" if is_patch_version(norm) else "release"),
            "assumed_latest": assumed,
            "inferred": bool(rec.get("inferred", False)),
            "based_on": rec.get("based_on"),
        }
        if rec.get("inferred_summary"):
            out["inferred_summary"] = rec["inferred_summary"]
        return out

    def _delivery_entry(
        self,
        version: str,
        repo: str,
        _seen: Optional[set] = None,
    ) -> Dict[str, Any]:
        """解析单个交付平台仓库在某版本下的有效条目（处理补丁继承）。"""
        seen = _seen or set()
        if (version, repo) in seen:
            raise RepoVersionError(repo, version, "inherited_loop")
        seen.add((version, repo))
        norm, rec, assumed = self.record(version)
        repos = rec.get("repos") or {}
        entry = repos.get(repo)
        if not isinstance(entry, dict):
            raise RepoVersionError(repo, version, "missing_repo")
        if entry.get("inherited_from"):
            base = str(entry["inherited_from"])
            base_eff = self._delivery_entry(base, repo, seen)
            out = dict(base_eff)
            out.update({
                "requested_version": norm,
                "effective_version": base_eff.get("effective_version", base),
                "inherited_from": base,
                "assumed_latest": bool(assumed or base_eff.get("assumed_latest")),
            })
            # 补丁继承若父版本记录带 fallback_from，保留父级 fallback 说明
            return out
        if not entry.get("commit"):
            raise RepoVersionError(repo, version, "missing_commit")
        out = {
            "repo": repo,
            "requested_version": norm,
            "effective_version": norm,
            "tag": entry.get("tag"),
            "commit": entry.get("commit"),
            "assumed_latest": assumed,
        }
        for k in ("core", "core_commit", "fallback_from", "changes",
                  "algorithm_packages", "algorithm_commits"):
            if entry.get(k) is not None:
                out[k] = entry[k]
        return out

    def resolve_repo(
        self,
        repo: str,
        version: Optional[str] = None,
        platform: Optional[str] = None,
    ) -> Dict[str, Any]:
        """解析某仓库在指定版本下的 commit/tag/依赖版本。

        - 交付仓库：精确 tag/回退 tag（fallback_from）/补丁继承（inherited_from）
        - Core：从各平台 requirements 的 core 版本映射 core_commit；默认优先 Base
        - 算法仓库：从 usp-services 的 algorithm_packages/algorithm_commits 映射
        """
        canon = canonical_repo(repo)
        if not canon:
            raise RepoVersionError(str(repo), str(version or ""), "unknown_repo")
        norm, rec, assumed = self.record(version)
        if canon in DELIVERY_REPOS:
            res = self._delivery_entry(norm, canon)
            res.setdefault("version_type", rec.get("type", "release"))
            res.setdefault("based_on", rec.get("based_on"))
            res.setdefault("inferred", bool(rec.get("inferred", False)))
            return res
        if canon in ALGORITHM_REPO_TO_PACKAGE:
            pkg = ALGORITHM_REPO_TO_PACKAGE[canon]
            svc = self._delivery_entry(norm, "usp-services")
            pkgs = self._effective_usp_packages(norm, svc)
            alg_versions = pkgs.get("packages") or {}
            alg_commits = pkgs.get("commits") or {}
            pkg_ver = alg_versions.get(pkg)
            if not pkg_ver:
                raise RepoVersionError(canon, norm, "algorithm_package_missing")
            commit = alg_commits.get(canon) or alg_commits.get(pkg)
            if not commit:
                raise RepoVersionError(canon, norm, f"algorithm_commit_missing:{pkg_ver}")
            out = {
                "repo": canon,
                "package": pkg,
                "package_version": pkg_ver,
                "requested_version": norm,
                "effective_version": svc.get("effective_version", norm),
                "tag": None,
                "commit": commit,
                "via_repo": "usp-services",
                "assumed_latest": assumed,
            }
            if svc.get("inherited_from"):
                out["inherited_from"] = svc["inherited_from"]
            return out
        if canon == CORE_REPO:
            variants: Dict[str, Dict[str, str]] = {}
            for r in DELIVERY_REPOS:
                try:
                    ent = self._delivery_entry(norm, r)
                except RepoVersionError:
                    continue
                cv = ent.get("core")
                cc = ent.get("core_commit")
                if cv:
                    variants[r] = {"version": str(cv), "commit": cc or "", "tag": ent.get("tag")}
            if not variants:
                raise RepoVersionError(CORE_REPO, norm, "core_dependency_missing")
            chosen_platform = None
            if platform:
                cp = canonical_repo(platform)
                if cp in variants:
                    chosen_platform = cp
            if not chosen_platform:
                chosen_platform = "Base" if "Base" in variants else next(iter(variants))
            chosen = variants[chosen_platform]
            if not chosen.get("commit"):
                raise RepoVersionError(CORE_REPO, norm, f"core_commit_missing:{chosen.get('version')}")
            distinct = {(v.get("version"), v.get("commit")) for v in variants.values()}
            out = {
                "repo": CORE_REPO,
                "package_version": chosen["version"],
                "requested_version": norm,
                "effective_version": norm,
                "tag": None,
                "commit": chosen["commit"],
                "via_repo": chosen_platform,
                "assumed_latest": assumed,
            }
            if len(distinct) > 1:
                out["variants"] = variants
            return out
        raise RepoVersionError(str(repo), norm, "unsupported_repo")

    def _effective_usp_packages(self, version: str, svc_entry: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """获取 usp-services 在版本下的算法包映射（补丁继承父版本）。"""
        if svc_entry is None:
            svc_entry = self._delivery_entry(version, "usp-services")
        # 如果当前是补丁继承，_delivery_entry 已合并 base 的 packages？不一定：
        # _delivery_entry 只在 base 条目上拷贝 core 等，不含 algorithm_packages；
        # 这里按 effective_version 再查一次。
        if svc_entry.get("inherited_from"):
            eff = str(svc_entry.get("effective_version") or svc_entry["inherited_from"])
            return self._effective_usp_packages(eff)
        norm, rec, _ = self.record(version)
        entry = (rec.get("repos") or {}).get("usp-services") or {}
        if entry.get("inherited_from"):
            return self._effective_usp_packages(str(entry["inherited_from"]))
        return {
            "packages": dict(entry.get("algorithm_packages") or {}),
            "commits": dict(entry.get("algorithm_commits") or {}),
        }

    def algorithm_packages_for(self, version: Optional[str] = None) -> Dict[str, Any]:
        norm, rec, assumed = self.record(version)
        eff = self._effective_usp_packages(norm)
        return {
            "version": norm,
            "assumed_latest": assumed,
            "packages": eff.get("packages", {}),
            "commits": eff.get("commits", {}),
        }


# 缓存：按 manifest 路径 + mtime 复用，避免每个工具调用重复读大 JSON
_CACHE_LOCK = threading.RLock()
_MANIFEST_CACHE: Dict[str, Tuple[float, ReleaseManifest]] = {}


def get_manifest(path: Optional[Path | str] = None) -> ReleaseManifest:
    p = Path(path) if path else manifest_path()
    try:
        mtime = p.stat().st_mtime
    except OSError as exc:
        raise ManifestError(f"版本清单不存在: {p}") from exc
    key = str(p.resolve())
    with _CACHE_LOCK:
        hit = _MANIFEST_CACHE.get(key)
        if hit and hit[0] == mtime:
            return hit[1]
    manifest = ReleaseManifest.load(p)
    with _CACHE_LOCK:
        _MANIFEST_CACHE[key] = (mtime, manifest)
    return manifest


def manifest_available(path: Optional[Path | str] = None) -> bool:
    p = Path(path) if path else manifest_path()
    return p.is_file()


def repos_dir_available(repos_dir: Optional[Path | str] = None) -> bool:
    from .settings import repos_dir as default_repos_dir
    d = Path(repos_dir) if repos_dir else default_repos_dir()
    return d.is_dir()
