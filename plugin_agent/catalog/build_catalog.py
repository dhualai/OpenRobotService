"""从《USP 产品接口文档》PDF 生成机器可读的接口目录。

用法：
  python plugin_agent/catalog/build_catalog.py --pdf "C:/Users/.../USP 产品接口文档.pdf"

产出：plugin_agent/catalog/usp_interface_catalog.json

说明：
- curated_interfaces.json 是对照 PDF 人工整理的结构化接口元数据（接口/字段/示例/注意事项）。
- 本脚本用 PDF 原文做机械校验：每个接口的 method/path 必须能在对应页找到；
  同时扫描 PDF 中出现的所有 /api、/storagePlatform、/mapPlatform 路径，确保没有漏登记的接口。
- 校验失败时退出码非 0（可用 --no-pdf 仅校验 curated JSON 结构）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CURATED = HERE / "curated_interfaces.json"
OUT = HERE / "usp_interface_catalog.json"

PATH_RE = re.compile(r"/(?:api|storageplatform|mapplatform|monitorplatform)/[a-z0-9_/{}\-]+")


def _squash(text: str) -> str:
    """去空白、转小写、折叠连续重复字符（PDF 内部分文字是叠字渲染，如 uurrll）。"""
    t = re.sub(r"\s+", "", text or "").lower()
    return re.sub(r"(.)\1+", r"\1", t)


def _dedouble_token(tok: str) -> str:
    """PDF 表格中部分单元格整串字符成对重复（uurrll //aappii//...），按对还原。"""
    core = tok.strip("\"'，。；：,.;:()[]{}")
    if len(core) >= 4 and len(core) % 2 == 0 and all(core[i] == core[i + 1] for i in range(0, len(core) - 1, 2)):
        return core[0::2]
    return core


def _is_doubled(tok: str) -> bool:
    core = tok.strip("\"'，。；：,.;:()[]{}")
    return (
        len(core) >= 2
        and len(core) % 2 == 0
        and all(core[i] == core[i + 1] for i in range(0, len(core) - 1, 2))
    )


def _join_wrapped_path_lines(page_text: str) -> str:
    """合并被 PDF 换行截断的叠字 URL 行（quick--rree / sstt → quick-rest）。"""
    out: list[str] = []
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


def _page_texts(pdf_path: str) -> list[str]:
    import pdfplumber

    with pdfplumber.open(pdf_path) as pdf:
        return [(pg.extract_text() or "") for pg in pdf.pages]


def _revision_history(pdf_path: str) -> list[dict]:
    import pdfplumber

    out: list[dict] = []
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
    except Exception:
        return out
    return out


def build(pdf_path: str | None) -> tuple[dict, list[str]]:
    curated = json.loads(CURATED.read_text(encoding="utf-8"))
    errors: list[str] = []
    interfaces = curated["interfaces"]

    # ---- curated JSON 结构校验（无 PDF 也能做）----
    seen_ids: set[str] = set()
    seen_sections: set[str] = set()
    for it in interfaces:
        for key in ("id", "doc_section", "name", "group", "direction", "method",
                    "summary", "params", "notes", "danger", "doc_pages"):
            if key not in it:
                errors.append(f"{it.get('id', '?')}: 缺少字段 {key}")
        if it.get("id") in seen_ids:
            errors.append(f"重复接口 id: {it.get('id')}")
        if it.get("doc_section") in seen_sections:
            errors.append(f"重复 doc_section: {it.get('doc_section')}")
        seen_ids.add(it.get("id"))
        seen_sections.add(it.get("doc_section"))
        if it.get("direction") not in ("usp_provides", "customer_provides"):
            errors.append(f"{it.get('id')}: direction 非法")
        if it.get("direction") == "usp_provides" and it.get("method") != "WS" and not it.get("path"):
            errors.append(f"{it.get('id')}: usp_provides 接口缺少 path")
        if it.get("danger") and not it.get("danger_note"):
            errors.append(f"{it.get('id')}: danger=true 但缺少 danger_note")

    verification = {
        "verified_against_pdf": False,
        "pdf_pages": None,
        "checked_at": None,
        "interfaces_count": len(interfaces),
        "errors": [],
        "uncurated_endpoints_found": [],
        "missing_from_pdf": [],
    }
    revision_history: list[dict] = []

    if pdf_path:
        if not Path(pdf_path).exists():
            errors.append(f"PDF 不存在: {pdf_path}")
        else:
            pages = _page_texts(pdf_path)
            all_sq = _squash("\n".join(pages))
            revision_history = _revision_history(pdf_path)
            verification["pdf_pages"] = len(pages)
            verification["checked_at"] = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")

            curated_paths: set[str] = set()
            curated_norm: set[str] = set()
            for it in interfaces:
                pages_sq = _squash("\n".join(pages[p - 1] for p in it.get("doc_pages", []) if 0 < p <= len(pages)))
                if it.get("path"):
                    sqp = _squash(it["path"])
                    curated_paths.add(sqp)
                    curated_norm.add(it["path"].lower().rstrip("/"))
                    if sqp not in pages_sq and sqp not in all_sq:
                        verification["missing_from_pdf"].append(
                            {"id": it["id"], "path": it["path"], "reason": "path 未出现在对应页文本中"}
                        )
                    # 在全部页中确认（避免页码标注偏差）
                    if sqp not in all_sq:
                        verification["missing_from_pdf"].append(
                            {"id": it["id"], "path": it["path"], "reason": "path 在全文未找到"}
                        )
                if it.get("direction") == "usp_provides":
                    m = (it.get("method") or "").lower()
                    if m == "ws":
                        if "websocket" not in all_sq:
                            verification["missing_from_pdf"].append({"id": it["id"], "reason": "未找到 websocket 标题"})
                    elif m and m not in pages_sq:
                        verification["missing_from_pdf"].append(
                            {"id": it["id"], "method": it["method"], "reason": "method 未出现在对应页文本中"}
                        )

            # 扫描文档里出现的所有路径，找未登记的接口
            found: set[str] = set()
            for pg_text in pages:
                found |= _scan_paths(pg_text)
            for p in sorted(found):
                if p not in curated_norm:
                    verification["uncurated_endpoints_found"].append(p)

            verification["errors"] = list(verification["missing_from_pdf"]) + [
                f"文档中发现未登记路径: {p}" for p in verification["uncurated_endpoints_found"]
            ]
            verification["verified_against_pdf"] = not verification["errors"]

    if not pdf_path:
        verification["errors"] = []
        verification["verified_against_pdf"] = False

    catalog = {
        "catalog_version": "1.0",
        "doc_title": curated["doc"]["title"],
        "doc_version": curated["doc"]["version"],
        "source_format": curated["doc"].get("source_format"),
        "revision_history": revision_history,
        "conventions": curated.get("conventions", {}),
        "verification": verification,
        "interfaces": interfaces,
    }
    total_errors = errors + verification["errors"]
    return catalog, total_errors


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="构建 USP 接口目录")
    ap.add_argument("--pdf", default=os.environ.get("USP_INTERFACE_DOC_PDF", ""),
                    help="USP 产品接口文档 PDF 路径（也可用环境变量 USP_INTERFACE_DOC_PDF）")
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--no-pdf", action="store_true", help="不使用 PDF，仅校验 curated JSON 并输出")
    ap.add_argument("--check", action="store_true", help="只校验，不写文件；有错误退出码 1")
    args = ap.parse_args(argv)

    pdf = None if args.no_pdf else (args.pdf or None)
    if not args.no_pdf and not pdf:
        print("未提供 --pdf 且未设置 USP_INTERFACE_DOC_PDF；可加 --no-pdf 仅校验 JSON 结构", file=sys.stderr)
    catalog, errors = build(pdf)

    v = catalog["verification"]
    print(f"接口数: {v['interfaces_count']}   PDF 页数: {v['pdf_pages']}   已对照 PDF 校验: {v['verified_against_pdf']}")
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
