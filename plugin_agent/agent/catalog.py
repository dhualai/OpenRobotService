"""接口目录加载、检索与查询（支持按 USP 版本快照与模块加载）。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .catalog_store import latest_version, list_versions, snapshot_path
from .config import CATALOG_PATH, CATALOG_VERSIONS_DIR, default_usp_version


def _normalize_path(path: Optional[str]) -> str:
    """把路径模板里的 {robotId} 之类参数段归一化，便于比对。"""
    if not path:
        return ""
    return re.sub(r"\{[^/{}]+\}", "{}", path.strip()).rstrip("/").lower()


class Catalog:
    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        version: Optional[str] = None,
        module: Optional[str] = None,
        root: Optional[Path] = None,
    ):
        self.versions_dir = Path(root) if root is not None else CATALOG_VERSIONS_DIR
        self.requested_version = (version or "").strip() or None
        self.requested_module = (module or "").strip() or None

        if path is None:
            target_version = self.requested_version
            if target_version is None:
                target_version = default_usp_version() if root is None else latest_version(self.versions_dir)
            if target_version:
                candidate = snapshot_path(self.versions_dir, target_version)
                if candidate.is_file():
                    path = candidate
                elif self.requested_version or root is not None:
                    available = ", ".join(list_versions(self.versions_dir)) or "无"
                    raise FileNotFoundError(
                        f"USP 版本目录快照不存在: {target_version}（已导入版本: {available}）"
                    )
            if path is None:
                path = CATALOG_PATH

        self.path = Path(path)
        self.raw: Dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        self.schema_version: str = str(self.raw.get("schema_version") or "2.0")
        self.catalog_version: str = str(self.raw.get("catalog_version") or self.schema_version)
        self.usp_version: str = str(self.raw.get("usp_version") or self.raw.get("doc_version") or "")
        self.doc_version: str = str(self.raw.get("doc_version") or self.usp_version)
        self.orchestration_doc_version: str = str(self.raw.get("orchestration_doc_version") or "")

        self.all_interfaces: List[Dict[str, Any]] = list(self.raw.get("interfaces") or [])
        for it in self.all_interfaces:
            it.setdefault("status", "active")
            if not it.get("module"):
                it["module"] = it.get("module_name") or it.get("group") or "未分类"
        self.removed_by_id: Dict[str, Dict[str, Any]] = {
            it["id"]: it for it in self.all_interfaces if it.get("status") == "removed"
        }
        self.interfaces: List[Dict[str, Any]] = [
            it for it in self.all_interfaces if it.get("status") != "removed"
        ]
        if self.requested_module:
            available_modules = self._module_names(self.interfaces)
            if self.requested_module not in available_modules:
                raise ValueError(
                    f"模块不存在: {self.requested_module}（可用模块: {', '.join(available_modules) or '无'}）"
                )
            self.interfaces = [
                it for it in self.interfaces
                if (it.get("module") or it.get("module_name") or it.get("group")) == self.requested_module
            ]

        self.by_id: Dict[str, Dict[str, Any]] = {it["id"]: it for it in self.interfaces}
        self.modules: List[Dict[str, Any]] = self._derive_modules(self.interfaces)

        self._by_path: Dict[str, Dict[str, Any]] = {}
        self._by_path_plain: Dict[str, Dict[str, Any]] = {}
        self._compiled_paths = []
        for it in self.interfaces:
            if it.get("path"):
                self._by_path.setdefault(_normalize_path(it["path"]), it)
                self._by_path_plain.setdefault(it["path"].lower().rstrip("/"), it)
                norm = _normalize_path(it["path"])
                regex = "^" + re.escape(norm).replace(re.escape("/{}"), "/[^/]+") + "$"
                self._compiled_paths.append((re.compile(regex), it))

    @staticmethod
    def _module_names(interfaces: List[Dict[str, Any]]) -> List[str]:
        seen: List[str] = []
        for it in interfaces:
            name = it.get("module") or it.get("module_name") or it.get("group") or "未分类"
            if name not in seen:
                seen.append(name)
        return seen

    @staticmethod
    def _derive_modules(interfaces: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        counts: Dict[str, int] = {}
        for it in interfaces:
            name = it.get("module") or it.get("module_name") or it.get("group") or "未分类"
            counts[name] = counts.get(name, 0) + 1
        return [{"name": name, "interfaces": count} for name, count in counts.items()]

    # ---------- version / module ----------
    @classmethod
    def for_version(cls, version: str, *, module: Optional[str] = None, root: Optional[Path] = None) -> "Catalog":
        return cls(version=version, module=module, root=root)

    def for_module(self, module: str) -> "Catalog":
        return Catalog(path=self.path, module=module)

    def available_versions(self) -> List[str]:
        return list_versions(self.versions_dir)

    def module_names(self) -> List[str]:
        return [m["name"] for m in self.modules]

    # ---------- lookup ----------
    def get(self, ref: str) -> Optional[Dict[str, Any]]:
        if not ref:
            return None
        ref = ref.strip()
        if ref in self.by_id:
            return self.by_id[ref]
        low = ref.lower()
        if low in self._by_path_plain:
            return self._by_path_plain[low]
        norm = _normalize_path(ref)
        if norm in self._by_path:
            return self._by_path[norm]
        # "POST /api/wcs/task" 形式
        m = re.match(r"^(GET|POST|PUT|DELETE|PATCH|WS)\s+(.+)$", ref, re.I)
        if m:
            p = m.group(2).strip()
            it = self._by_path_plain.get(p.lower().rstrip("/")) or self._by_path.get(_normalize_path(p))
            if it and it.get("method", "").upper() == m.group(1).upper():
                return it
        for it in self.interfaces:
            if it.get("name") == ref:
                return it
        return None

    def path_candidates(self, path: str) -> List[Dict[str, Any]]:
        """返回与给定具体路径匹配的所有目录接口（不同接口可能同路径）。"""
        low = (path or "").lower().rstrip("/")
        out: List[Dict[str, Any]] = []
        seen = set()
        for it in self.interfaces:
            if not it.get("path") or it.get("method") == "WS":
                continue
            if it["path"].lower().rstrip("/") == low or _normalize_path(it["path"]) == _normalize_path(path):
                if it["id"] not in seen:
                    out.append(it)
                    seen.add(it["id"])
        if out:
            return out
        for regex, entry in self._compiled_paths:
            if regex.match(low) and entry["id"] not in seen:
                out.append(entry)
                seen.add(entry["id"])
        return out

    def path_exists(self, path: str, method: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """判断代码里出现的具体路径是否属于目录中的某接口（支持 {param} 占位）。"""
        candidates = self.path_candidates(path)
        if not candidates:
            return None
        if method:
            for it in candidates:
                if it.get("method", "").upper() == method.upper():
                    return it
        return candidates[0]

    def known_paths(self) -> List[str]:
        return [it["path"] for it in self.interfaces if it.get("path")]

    def path_prefixes(self) -> List[str]:
        """目录中所有以 / 开头路径的一级前缀，供校验器动态扫描代码里的接口字面量。"""
        prefixes = set()
        for it in self.all_interfaces:
            path = it.get("path") or ""
            if path.startswith("/") and len(path) > 1:
                prefixes.add(path.strip("/").split("/", 1)[0].lower())
        return sorted(prefixes)

    # ---------- search ----------
    @staticmethod
    def _tokens(query: str) -> tuple[List[str], List[str], List[str]]:
        q = query.lower()
        words = re.findall(r"[a-z0-9_]{2,}", q)
        cjk_segs = re.findall(r"[\u4e00-\u9fff]+", q)
        grams: List[str] = []
        for seg in cjk_segs:
            if len(seg) > 1:
                grams.extend(seg[i:i + 2] for i in range(len(seg) - 1))
        return words, grams, cjk_segs

    def _score(self, it: Dict[str, Any], query: str, words: List[str], grams: List[str],
               segs: List[str] | None = None) -> float:
        name = it.get("name", "").lower()
        summary = it.get("summary", "").lower()
        desc = (it.get("description") or "").lower()
        ident = it.get("id", "").lower()
        path = (it.get("path") or "").lower()
        group = str(it.get("group") or "").lower()
        module = str(it.get("module") or it.get("module_name") or "").lower()
        notes = " ".join(it.get("notes") or []).lower()
        params_text = " ".join(
            f"{p.get('name', '')} {p.get('description', '')}" for p in (it.get("params") or [])
        ).lower()
        resp_text = " ".join(
            f"{p.get('name', '')} {p.get('description', '')}" for p in (it.get("response_fields") or [])
        ).lower()
        param_names = " ".join(str(p.get("name", "")) for p in (it.get("params") or [])).lower()
        resp_names = " ".join(str(p.get("name", "")) for p in (it.get("response_fields") or [])).lower()
        qlow = query.lower().strip()

        score = 0.0
        if qlow and qlow == name:
            score += 30
        if qlow and qlow in name:
            score += 20
        if qlow and len(qlow) >= 2 and qlow in summary:
            score += 10
        if qlow and len(qlow) >= 2 and qlow in desc:
            score += 6
        if qlow and len(qlow) >= 2 and qlow in path:
            score += 12
        if qlow and len(qlow) >= 2 and qlow in ident:
            score += 8
        if qlow and len(qlow) >= 2 and (qlow in module or qlow in group):
            score += 8
        for w in words:
            if w in ident:
                score += 8
            if w in path:
                score += 6
            if w in name:
                score += 5
            if w in summary:
                score += 3
            if w in desc:
                score += 2
            if w in group or w in module:
                score += 1.5
            if w in param_names or w in resp_names:
                score += 8
            if w in params_text or w in resp_text:
                score += 1
            if w in notes:
                score += 0.5
        for g in grams:
            if g in name:
                score += 6
            if g in summary:
                score += 3
            if g in desc:
                score += 2
            if g in group or g in module or g in notes or g in params_text or g in resp_text:
                score += 1
        for seg in (segs or []):
            if len(seg) < 2:
                continue
            if seg in name:
                score += 15
            if seg in summary:
                score += 7
            if seg in desc:
                score += 4
            if seg in group or seg in module:
                score += 4
        return score

    def search(self, query: str, limit: int = 6, *, module: Optional[str] = None) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        pool = self.interfaces
        if module:
            if module not in self.module_names():
                return []
            pool = [it for it in pool if (it.get("module") or it.get("module_name") or it.get("group")) == module]
        if not query:
            return [
                {
                    "id": it["id"], "name": it["name"], "module": it.get("module"),
                    "method": it["method"], "path": it.get("path"),
                    "summary": it.get("summary", ""), "danger": it.get("danger", False),
                    "since_version": it.get("since_version"), "status": it.get("status", "active"),
                    "source_doc": it.get("source_doc"),
                }
                for it in pool[:limit]
            ]
        words, grams, segs = self._tokens(query)
        scored = [(self._score(it, query, words, grams, segs), idx, it) for idx, it in enumerate(pool)]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for sc, _, it in scored[:max(1, limit)]:
            out.append({
                "id": it["id"], "name": it["name"], "module": it.get("module"),
                "method": it["method"], "path": it.get("path"),
                "summary": it.get("summary", ""), "danger": it.get("danger", False),
                "since_version": it.get("since_version"), "status": it.get("status", "active"),
                "source_doc": it.get("source_doc"),
                "score": round(sc, 1),
            })
        return out

    # ---------- summary for prompt ----------
    def compact_list(self) -> List[Dict[str, Any]]:
        return [
            {
                "id": it["id"], "name": it["name"], "module": it.get("module"),
                "method": it["method"], "path": it.get("path"),
                "direction": it.get("direction"), "source_doc": it.get("source_doc"),
                "since_version": it.get("since_version"), "status": it.get("status", "active"),
                "danger": it.get("danger", False),
            }
            for it in self.interfaces
        ]

    def stats(self) -> Dict[str, Any]:
        return {
            "doc_title": self.raw.get("doc_title"),
            "doc_version": self.doc_version,
            "orchestration_doc_version": self.orchestration_doc_version,
            "usp_version": self.usp_version,
            "schema_version": self.schema_version,
            "catalog_version": self.catalog_version,
            "sources": [
                {"id": s.get("id"), "title": s.get("title"), "version": s.get("version"), "interfaces": s.get("interfaces")}
                for s in self.raw.get("sources", [])
            ],
            "modules": self.modules,
            "module_count": len(self.modules),
            "interfaces": len(self.interfaces),
            "active_interfaces": sum(1 for i in self.interfaces if i.get("status", "active") == "active"),
            "deprecated_interfaces": sum(1 for i in self.interfaces if i.get("status") == "deprecated"),
            "removed_interfaces": len(self.removed_by_id),
            "product_interfaces": sum(1 for i in self.interfaces if i.get("source_doc") == "product_v2.5"),
            "orchestration_interfaces": sum(1 for i in self.interfaces if i.get("source_doc") == "orchestration"),
            "usp_provides": sum(1 for i in self.interfaces if i.get("direction") == "usp_provides"),
            "customer_provides": sum(1 for i in self.interfaces if i.get("direction") == "customer_provides"),
            "danger_count": sum(1 for i in self.interfaces if i.get("danger")),
            "verified_against_pdf": self.raw.get("verification", {}).get("verified_against_pdf"),
        }
