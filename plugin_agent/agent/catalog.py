"""接口目录加载、检索与查询。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import CATALOG_PATH


def _normalize_path(path: Optional[str]) -> str:
    """把路径模板里的 {robotId} 之类参数段归一化，便于比对。"""
    if not path:
        return ""
    return re.sub(r"\{[^/{}]+\}", "{}", path.strip()).rstrip("/").lower()


class Catalog:
    def __init__(self, path: Path = CATALOG_PATH):
        self.path = Path(path)
        self.raw: Dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        self.interfaces: List[Dict[str, Any]] = self.raw["interfaces"]
        self.by_id: Dict[str, Dict[str, Any]] = {it["id"]: it for it in self.interfaces}
        self.doc_version: str = self.raw.get("doc_version", "")
        self.orchestration_doc_version: str = self.raw.get("orchestration_doc_version", "")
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
        m = re.match(r"^(GET|POST|PUT|DELETE|WS)\s+(.+)$", ref, re.I)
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
        """返回与给定具体路径匹配的所有目录接口（不同来源文档可能同路径）。"""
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
        group = it.get("group", "").lower()
        notes = " ".join(it.get("notes") or []).lower()
        params_text = " ".join(
            f"{p.get('name', '')} {p.get('description', '')}" for p in (it.get("params") or [])
        ).lower()
        resp_text = " ".join(
            f"{p.get('name', '')} {p.get('description', '')}" for p in (it.get("response_fields") or [])
        ).lower()
        qlow = query.lower().strip()

        score = 0.0
        if qlow and qlow == name:
            score += 30
        if qlow and qlow in name:
            score += 20
        if it.get("source_doc") == "orchestration" and any(
            kw in qlow for kw in ("编排", "上游", "taskflow", "flow", "sourcetaskid", "releasepoint")
        ):
            score += 6
        if qlow and len(qlow) >= 2 and qlow in summary:
            score += 10
        if qlow and len(qlow) >= 2 and qlow in desc:
            score += 6
        if qlow and len(qlow) >= 2 and qlow in path:
            score += 12
        if qlow and len(qlow) >= 2 and qlow in ident:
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
            if w in group:
                score += 1.5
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
            if g in group or g in notes or g in params_text or g in resp_text:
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
            if seg in group:
                score += 3
        return score

    def search(self, query: str, limit: int = 6) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return [
                {
                    "id": it["id"], "doc_section": it["doc_section"], "name": it["name"],
                    "method": it["method"], "path": it.get("path"),
                    "summary": it["summary"], "danger": it.get("danger", False),
                    "source_doc": it.get("source_doc"),
                }
                for it in self.interfaces[:limit]
            ]
        words, grams, segs = self._tokens(query)
        scored = [(self._score(it, query, words, grams, segs), idx, it) for idx, it in enumerate(self.interfaces)]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda x: (-x[0], x[1]))
        out = []
        for sc, _, it in scored[:max(1, limit)]:
            out.append({
                "id": it["id"], "doc_section": it["doc_section"], "name": it["name"],
                "method": it["method"], "path": it.get("path"),
                "summary": it["summary"], "danger": it.get("danger", False),
                "source_doc": it.get("source_doc"),
                "score": round(sc, 1),
            })
        return out

    # ---------- summary for prompt ----------
    def compact_list(self) -> List[Dict[str, Any]]:
        return [
            {"id": it["id"], "name": it["name"], "method": it["method"], "path": it.get("path"),
             "direction": it.get("direction"), "source_doc": it.get("source_doc"),
             "danger": it.get("danger", False)}
            for it in self.interfaces
        ]

    def stats(self) -> Dict[str, Any]:
        return {
            "doc_title": self.raw.get("doc_title"),
            "doc_version": self.doc_version,
            "orchestration_doc_version": self.orchestration_doc_version,
            "sources": [
                {"id": s.get("id"), "title": s.get("title"), "version": s.get("version"), "interfaces": s.get("interfaces")}
                for s in self.raw.get("sources", [])
            ],
            "interfaces": len(self.interfaces),
            "product_interfaces": sum(1 for i in self.interfaces if i.get("source_doc") == "product_v2.5"),
            "orchestration_interfaces": sum(1 for i in self.interfaces if i.get("source_doc") == "orchestration"),
            "usp_provides": sum(1 for i in self.interfaces if i.get("direction") == "usp_provides"),
            "customer_provides": sum(1 for i in self.interfaces if i.get("direction") == "customer_provides"),
            "danger_count": sum(1 for i in self.interfaces if i.get("danger")),
            "verified_against_pdf": self.raw.get("verification", {}).get("verified_against_pdf"),
        }
