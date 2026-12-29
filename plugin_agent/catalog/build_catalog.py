"""从两份《USP 接口文档》PDF 生成机器可读的接口目录。

  - 产品接口文档 V2.5（47 页）：curated_interfaces.json
  - 对外接口文档·编排版（38 页）：curated_interfaces_orchestration.json

用法：
  python plugin_agent/catalog/build_catalog.py \
    --pdf "C:/Users/.../USP 产品接口文档.pdf" \
    --pdf-orchestration "C:/Users/.../USP接口文档-编排版.pdf"

产出：plugin_agent/catalog/usp_interface_catalog.json

说明：
- curated JSON 是对照 PDF 人工整理的结构化接口元数据（接口/字段/示例/注意事项/错误码/危险标记）。
- 本脚本用 PDF 原文做机械校验：每个接口的 method/path 必须能在对应页找到；
  同时扫描 PDF 中出现的所有 /api、/storagePlatform、/mapPlatform、/monitorPlatform、/TaskFlow 路径，
  确保没有漏登记的接口。校验失败时退出码非 0（--no-pdf 时仅校验 curated JSON 结构）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
PRODUCT_CURATED = HERE / "curated_interfaces.json"
ORCH_CURATED = HERE / "curated_interfaces_orchestration.json"
OUT = HERE / "usp_interface_catalog.json"

PATH_RE = re.compile(r"/(?:api|storageplatform|mapplatform|monitorplatform|taskflow)/[a-z0-9_/{}\-]+")

logging.getLogger("pdfminer").setLevel(logging.ERROR)
logging.getLogger("pdfplumber").setLevel(logging.ERROR)


def _squash(text: str) -> str:
    """去空白、转小写、折叠连续重复字符（PDF 内部分文字是叠字渲染，如 uurrll）。"""
    t = re.sub(r"\s+", "", text or "").lower()
    return re.sub(r"(.)\1+", r"\1", t)


def _is_doubled(tok: str) -> bool:
    core = tok.strip("\"'，。；：,.;:()[]{}")
    return (
        len(core) >= 2
        and len(core) % 2 == 0
        and all(core[i] == core[i + 1] for i in range(0, len(core) - 1, 2))
    )


def _dedouble_token(tok: str) -> str:
    """PDF 表格中部分单元格整串字符成对重复（uurrll //aappii//...），按对还原。"""
    core = tok.strip("\"'，。；：,.;:()[]{}")
    if len(core) >= 4 and len(core) % 2 == 0 and all(core[i] == core[i + 1] for i in range(0, len(core) - 1, 2)):
        return core[0::2]
    return core


def _join_wrapped_path_lines(page_text: str) -> str:
    """合并被 PDF 换行截断的叠字 URL 行（quick--rree / sstt → quick-rest）。"""
    out: List[str] = []
    for ln in (page_text or "").split("\n"):
        stripped = ln.strip()
        first = stripped.split(" ", 1)[0] if stripped else ""
        if out and first and first.isalpha() and _is_doubled(first) and "uurrll" in out[-1].lower():
            out[-1] = out[-1].rstrip() + first
            rest = stripped[len(first):].strip()
            if rest:
                out.append(rest)
            continue
        out.append(ln)
    return "\n".join(out)


def _scan_paths(page_text: str) -> set[str]:
    """按 token 扫描页面文本中出现的 USP 网关路径（避免整页 squash 把行号粘进路径）。"""
    found: set[str] = set()
    for tok in re.split(r"\s+", _join_wrapped_path_lines(page_text)):
        t = _dedouble_token(tok).replace("//", "/")
        m = PATH_RE.search(t.lower())
        if m:
            p = m.group(0).rstrip(".,;:)]}").rstrip("/")
            if p:
                found.add(p)
    return found


def _page_texts(pdf_path: str) -> List[str]:
    import pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        return [(pg.extract_text() or "") for pg in pdf.pages]


def _revision_history(pdf_path: str) -> List[dict]:
    import pdfplumber

    out: List[dict] = []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            pg = pdf.pages[0]
            for tb in pg.extract_tables() or []:
                for row in tb:
                    cells = [(c or "").replace("\n", " ").strip() for c in row]
                    if len(cells) < 2:
                        continue
                    ver, change = cells[0], cells[1]
                    if re.fullmatch(r"V\d+(\.\d+)*", ver):
                        out.append({"version": ver, "change": change})
    except Exception:  # noqa: BLE001
        return out
    return out


def _validate_curated(interfaces: List[dict], source_id: str, errors: List[str]) -> None:
    seen_sections: set[str] = set()
    for it in interfaces:
        for key in ("id", "doc_section", "name", "group", "direction", "method",
                    "summary", "params", "notes", "danger", "doc_pages"):
            if key not in it:
                errors.append(f"[{source_id}] {it.get('id', '?')}: 缺少字段 {key}")
        if it.get("doc_section") in seen_sections:
            errors.append(f"[{source_id}] 重复 doc_section: {it.get('doc_section')}")
        seen_sections.add(it.get("doc_section"))
        if it.get("direction") not in ("usp_provides", "customer_provides"):
            errors.append(f"[{source_id}] {it.get('id')}: direction 非法")
        method = it.get("method")
        if it.get("direction") == "usp_provides" and method not in ("WS",) and not it.get("path"):
            errors.append(f"[{source_id}] {it.get('id')}: usp_provides 接口缺少 path")
        if it.get("danger") and not it.get("danger_note"):
            errors.append(f"[{source_id}] {it.get('id')}: danger=true 但缺少 danger_note")


def _verify_family(source_id: str, interfaces: List[dict], pdf_path: Optional[str]) -> Tuple[dict, List[str], List[dict]]:
    """对照 PDF 校验一个来源家族的接口。返回 (verification, errors, revision_history)。"""
    verification: Dict[str, Any] = {
        "verified_against_pdf": False,
        "pdf_pages": None,
        "checked_at": None,
        "interfaces_count": len(interfaces),
        "errors": [],
        "uncurated_endpoints_found": [],
        "missing_from_pdf": [],
    }
    errors: List[str] = []
    revision_history: List[dict] = []

    if not pdf_path:
        return verification, errors, revision_history
    if not Path(pdf_path).exists():
        errors.append(f"[{source_id}] PDF 不存在: {pdf_path}")
        verification["errors"] = list(errors)
        return verification, errors, revision_history

    pages = _page_texts(pdf_path)
    all_sq = _squash("\n".join(pages))
    revision_history = _revision_history(pdf_path)
    verification["pdf_pages"] = len(pages)
    verification["checked_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")

    curated_norm: set[str] = set()
    curated_pats: List[re.Pattern] = []
    for it in interfaces:
        path = it.get("path")
        if path and it.get("method") != "WS":
            curated_norm.add(path.lower().rstrip("/"))
            segs = path.lower().rstrip("/").split("/")
            curated_pats.append(re.compile(
                "^" + "/".join("[^/]+" if (s.startswith("{") and s.endswith("}")) else re.escape(s) for s in segs) + "$"
            ))
    for it in interfaces:
        pages_sq = _squash("\n".join(pages[p - 1] for p in it.get("doc_pages", []) if 0 < p <= len(pages)))
        path = it.get("path")
        if path:
            # WS 路径只与全文比对（页面示例可能省略 host 模板）
            sqp = _squash(path)
            if it.get("method") == "WS":
                if sqp not in all_sq:
                    verification["missing_from_pdf"].append(
                        {"id": it["id"], "path": path, "reason": "WS path 未在全文找到"}
                    )
            else:
                if sqp not in pages_sq and sqp not in all_sq:
                    verification["missing_from_pdf"].append(
                        {"id": it["id"], "path": path, "reason": "path 未出现在对应页/全文文本中"}
                    )
        if it.get("direction") == "usp_provides":
            m = (it.get("method") or "").lower()
            if m == "ws":
                if "websocket" not in all_sq:
                    verification["missing_from_pdf"].append({"id": it["id"], "reason": "未找到 websocket 说明"})
            elif m and m not in pages_sq:
                verification["missing_from_pdf"].append(
                    {"id": it["id"], "method": it["method"], "reason": "method 未出现在对应页文本中"}
                )

    found: set[str] = set()
    for pg_text in pages:
        found |= _scan_paths(pg_text)
    for p in sorted(found):
        if p in curated_norm:
            continue
        if any(pat.match(p) for pat in curated_pats):
            continue
        verification["uncurated_endpoints_found"].append(p)

    verification["errors"] = [
        f"[{source_id}] {m.get('reason')}: {m.get('path') or m.get('method') or ''} ({m.get('id')})"
        for m in verification["missing_from_pdf"]
    ] + [f"[{source_id}] 文档中发现未登记路径: {p}" for p in verification["uncurated_endpoints_found"]]
    errors.extend(verification["errors"])
    verification["verified_against_pdf"] = not verification["errors"]
    return verification, errors, revision_history


def build(product_pdf: Optional[str], orch_pdf: Optional[str]) -> Tuple[dict, List[str]]:
    product = json.loads(PRODUCT_CURATED.read_text(encoding="utf-8"))
    orch = json.loads(ORCH_CURATED.read_text(encoding="utf-8"))

    product_ifaces = [dict(it, source_doc="product_v2.5") for it in product["interfaces"]]
    orch_ifaces = [dict(it, source_doc="orchestration") for it in orch["interfaces"]]

    errors: List[str] = []
    _validate_curated(product_ifaces, "product_v2.5", errors)
    _validate_curated(orch_ifaces, "orchestration", errors)
    all_ids = [it["id"] for it in product_ifaces + orch_ifaces]
    dups = sorted({x for x in all_ids if all_ids.count(x) > 1})
    for d in dups:
        errors.append(f"重复接口 id: {d}")

    product_ver, e1, rev_history = _verify_family("product_v2.5", product_ifaces, product_pdf)
    orch_ver, e2, _ = _verify_family("orchestration", orch_ifaces, orch_pdf)
    errors.extend(e1 + e2)

    def _src(doc: dict, source_id: str, ifaces: List[dict], ver: dict) -> dict:
        return {
            "id": source_id,
            "title": doc["doc"]["title"],
            "version": doc["doc"]["version"],
            "format": doc["doc"].get("source_format"),
            "interfaces": len(ifaces),
            "verification": ver,
        }

    sources = [
        _src(product, "product_v2.5", product_ifaces, product_ver),
        _src(orch, "orchestration", orch_ifaces, orch_ver),
    ]
    checked = [s["verification"]["checked_at"] for s in sources if s["verification"]["checked_at"]]
    total_pages = sum(s["verification"]["pdf_pages"] or 0 for s in sources)
    catalog = {
        "catalog_version": "2.0",
        "doc_title": "USP 接口目录（产品接口文档 V2.5 + 对外接口文档·编排版）",
        "doc_version": product["doc"]["version"],
        "orchestration_doc_version": orch["doc"]["version"],
        "source_format": product["doc"].get("source_format"),
        "revision_history": rev_history,
        "conventions": {
            **product.get("conventions", {}),
            "orchestration": orch.get("conventions", {}),
        },
        "sources": sources,
        "verification": {
            "verified_against_pdf": all(s["verification"]["verified_against_pdf"] for s in sources),
            "pdf_pages": total_pages or None,
            "checked_at": max(checked) if checked else None,
            "interfaces_count": len(product_ifaces) + len(orch_ifaces),
            "errors": errors,
            "sources": {s["id"]: s["verification"] for s in sources},
        },
        "interfaces": product_ifaces + orch_ifaces,
    }
    return catalog, errors


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="构建 USP 接口目录（产品接口文档 V2.5 + 编排版）")
    ap.add_argument("--pdf", default=os.environ.get("USP_INTERFACE_DOC_PDF", ""),
                    help="《USP 产品接口文档》PDF 路径（或环境变量 USP_INTERFACE_DOC_PDF）")
    ap.add_argument("--pdf-orchestration", default=os.environ.get("USP_ORCH_DOC_PDF", ""),
                    help="《USP 对外接口文档·编排版》PDF 路径（或环境变量 USP_ORCH_DOC_PDF）")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--no-pdf", action="store_true", help="不使用 PDF，仅校验 curated JSON 并输出")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件；有错误退出码 1")
    args = ap.parse_args(argv)

    product_pdf = None if args.no_pdf else (args.pdf or None)
    orch_pdf = None if args.no_pdf else (args.pdf_orchestration or None)
    if not args.no_pdf:
        if not product_pdf:
            print("未提供 --pdf 且未设置 USP_INTERFACE_DOC_PDF", file=sys.stderr)
        if not orch_pdf:
            print("未提供 --pdf-orchestration 且未设置 USP_ORCH_DOC_PDF", file=sys.stderr)
    catalog, errors = build(product_pdf, orch_pdf)

    v = catalog["verification"]
    print(f"接口总数: {v['interfaces_count']}   PDF 总页数: {v['pdf_pages']}   已对照 PDF 校验: {v['verified_against_pdf']}")
    for s in catalog["sources"]:
        sv = s["verification"]
        print(f"  - {s['id']}: {s['interfaces']} 个接口 · {s['title']} {s['version']} · 已校验={sv['verified_against_pdf']} · {sv['pdf_pages']} 页")
    if catalog["revision_history"]:
        print(f"文档修订历史: {len(catalog['revision_history'])} 条（{catalog['revision_history'][0]['version']} → "
              f"{catalog['revision_history'][-1]['version']}）")
    if errors:
        print("校验错误:", file=sys.stderr)
        for e in errors:
            print("  -", e, file=sys.stderr)
    if args.check:
        return 1 if errors else 0
    Path(args.out).write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入: {args.out}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
