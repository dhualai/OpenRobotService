# -*- coding: utf-8 -*-
"""知识库文档级效果报告：DAR 周报未直答/未覆盖清单 → 反查 KB 文档与缺口主题。

输入（export_dar/<env>/processed/，默认取最新 weekly_*.json 同日产物）：
- weekly_<date>.json        总览指标（dar_rates / kb_gap / fail_top）
- unanswered_<date>.json    未直答 / 未覆盖段清单（含 pre / type / q / cid / astart / at）
- retrieval_check_<date>.json  检索重放（含 verdict / chunks：route/title/text）

处理：
1. 用本地 KB 解析出「chunk 内容前缀 → source_file / doc_type」索引，把检索重放里的
   chunk.text 反查到具体 KB 文档（精确匹配失败时退化为 route 标签分组）
2. 统计：
   - 每条失败段（未覆盖/未直答）当轮检索到的 KB 文档（source_file）
   - 文档级失败次数排行（哪些文档被检索到但回答仍失败）→ 优先修订候选
   - 未命中任何文档的失败段（纯覆盖缺口）
   - 未覆盖主题聚类（关键词 / 问题类型）
3. 输出 export_dar/<env>/processed/kb_effect_<date>.json + .md

用法：
    python ai/scripts/kb_effect_report.py [--env prod|test] [--date YYYYMMDD]
        [--export-dar C:/Users/PAJ26020/Desktop/export_dar]
        [--kb-root D:/Code/OpenRobotService_Data/kb]
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_EXPORT_DAR = Path(r"C:/Users/PAJ26020/Desktop/export_dar")
DEFAULT_KB = Path(r"D:/Code/OpenRobotService_Data/kb")

_WS_RE = re.compile(r"\s+")


def _norm(s: str) -> str:
    return _WS_RE.sub(" ", (s or "").strip())


def build_chunk_index(kb_root: Path) -> dict:
    """解析本地 KB → {归一化内容前缀40字: {domain, source_file, doc_type}}。"""
    from ai.ingestion.parsers.kb_markdown import KBDomainIngester
    idx = {}
    for dom in ("team", "company", "industry"):
        d = kb_root / dom
        if not d.is_dir():
            continue
        ing = KBDomainIngester(domain=dom, kb_root=kb_root)
        for e in ing.parse():
            chunk = ing.to_chunk(e)
            key = _norm(e.content)[:40]
            if key:
                idx.setdefault(key, {
                    "domain": dom,
                    "source_file": e.source_file,
                    "doc_type": chunk.payload.get("doc_type", ""),
                    "module": chunk.payload.get("module", ""),
                })
    return idx


def _latest_date(proc: Path) -> str:
    dates = sorted(p.stem.split("_")[-1] for p in proc.glob("weekly_*.json")
                   if re.match(r"weekly_\d{8}\.json$", p.name))
    if not dates:
        raise SystemExit(f"{proc} 无 weekly_*.json")
    return dates[-1]


def _rc_docs(entry: dict, chunk_idx: dict) -> list:
    out = []
    for ch in (entry.get("chunks") or []):
        text = _norm(ch.get("text", ""))[:40]
        hit = chunk_idx.get(text)
        if hit:
            out.append(hit)
        else:
            route = (ch.get("route") or "").split("（")[0].strip()
            out.append({"domain": "", "source_file": f"<route:{route or '未知'}>",
                        "doc_type": "unmapped", "module": ""})
    # 按 source_file 去重保序
    seen, uniq = set(), []
    for d in out:
        k = d["source_file"]
        if k not in seen:
            seen.add(k)
            uniq.append(d)
    return uniq


def build_report(export_dar: Path, env: str, date: str, kb_root: Path) -> dict:
    proc = export_dar / env / "processed"
    weekly = json.loads((proc / f"weekly_{date}.json").read_text(encoding="utf-8"))
    unanswered = json.loads((proc / f"unanswered_{date}.json").read_text(encoding="utf-8"))
    rc_path = proc / f"retrieval_check_{date}.json"
    rc_list = json.loads(rc_path.read_text(encoding="utf-8")) if rc_path.is_file() else []
    rc_by_key = {(str(e.get("cid")), str(e.get("astart"))): e for e in rc_list}
    rc_by_q = {_norm(e.get("q", "")): e for e in rc_list}
    chunk_idx = build_chunk_index(kb_root)

    items = unanswered.get("items", [])
    doc_fail = collections.defaultdict(lambda: {
        "count": 0, "by_pre": collections.Counter(), "doc_type": "", "module": "",
        "samples": [],
    })
    unmapped_route = collections.Counter()
    no_doc_count = 0
    unmapped_chunk_total = 0
    matched_rc = 0
    topic_counter = collections.Counter()
    type_counter = collections.Counter()
    uncovered_samples = []
    answer_fail_samples = []
    keywords = ["任务", "配置", "地图", "库位", "车辆", "外设", "路径", "电梯", "避障", "充电",
                "休息", "载具", "楼层", "上线", "定位", "版本", "锁区", "日志", "扫图", "仿真"]

    for it in items:
        q = _norm(it.get("q", ""))
        pre = it.get("pre", "")
        typ = it.get("type", "")
        type_counter[(pre, typ)] += 1
        for kw in keywords:
            if kw in q:
                topic_counter[kw] += 1
        rc = rc_by_key.get((str(it.get("cid")), str(it.get("astart")))) or rc_by_q.get(q)
        docs = _rc_docs(rc, chunk_idx) if rc else []
        if rc:
            matched_rc += 1
        real_docs = [d for d in docs if not d["source_file"].startswith("<route:")]
        if not real_docs:
            no_doc_count += 1
        for d in docs:
            sf = d["source_file"]
            if sf.startswith("<route:"):
                unmapped_route[sf] += 1
                unmapped_chunk_total += 1
                continue
            rec = doc_fail[sf]
            rec["count"] += 1
            rec["by_pre"][pre] += 1
            rec["doc_type"] = d.get("doc_type", "")
            rec["module"] = d.get("module", "")
            if len(rec["samples"]) < 3:
                rec["samples"].append({"q": q[:80], "pre": pre, "type": typ, "at": it.get("at", "")})
        if pre == "未覆盖" and len(uncovered_samples) < 80:
            uncovered_samples.append({"q": q[:100], "type": typ, "at": it.get("at", ""),
                                      "retrieved_docs": [d["source_file"] for d in real_docs[:3]]})
        if pre == "未直答" and len(answer_fail_samples) < 50:
            answer_fail_samples.append({"q": q[:100], "type": typ, "at": it.get("at", ""),
                                        "retrieved_docs": [d["source_file"] for d in real_docs[:3]]})

    # 文档级排行（只保留真实 KB 文档；按失败次数降序）
    doc_rows = []
    for sf, rec in doc_fail.items():
        doc_rows.append({
            "source_file": sf,
            "doc_type": rec["doc_type"],
            "module": rec["module"],
            "fail_count": rec["count"],
            "by_pre": dict(rec["by_pre"]),
            "samples": rec["samples"],
        })
    doc_rows.sort(key=lambda r: -r["fail_count"])

    # 未覆盖/未直答高频主题词
    return {
        "env": env,
        "date": date,
        "kb_root": str(kb_root),
        "rates": weekly.get("dar_rates"),
        "kb_gap": weekly.get("kb_gap"),
        "fail_top": weekly.get("fail_top"),
        "unanswered_total": len(items),
        "matched_retrieval_check": matched_rc,
        "coverage_gap_no_doc": no_doc_count,
        "unmapped_chunk_route_top": unmapped_route.most_common(15),
        "by_pre_type": [{"pre": k[0], "type": k[1], "n": v} for k, v in type_counter.most_common()],
        "topic_keywords": topic_counter.most_common(20),
        "doc_fail_ranking": doc_rows[:60],
        "uncovered_samples": uncovered_samples,
        "answer_fail_samples": answer_fail_samples,
    }


def render_md(rep: dict) -> str:
    lines = [
        f"# 知识库文档级效果报告（{rep['env']} / {rep['date']}）",
        "",
        f"- 未直答+未覆盖段：{rep['unanswered_total']}（匹配到检索重放 {rep['matched_retrieval_check']}）",
        f"- 周报指标：{json.dumps(rep.get('rates'), ensure_ascii=False)}",
        f"- KB 缺口：{rep.get('kb_gap')}",
        f"- 检索未命中任何 KB 文档的失败段：{rep['coverage_gap_no_doc']}",
        "",
        "## 失败类型分布",
    ]
    for x in rep["by_pre_type"]:
        lines.append(f"- {x['pre']} · {x['type']}：{x['n']}")
    lines += ["", "## 未覆盖/失败高频主题词"]
    lines.append("、".join(f"{k}({v})" for k, v in rep["topic_keywords"]))
    lines += ["", "## 被检索命中但回答仍失败的文档 TOP 25",
              "> fail_count = 出现在失败段当轮检索 chunks 里的次数（合并未覆盖/未直答）", ""]
    for r in rep["doc_fail_ranking"][:25]:
        lines.append(f"- `{r['source_file']}` [{r['doc_type']}] fail={r['fail_count']} "
                     f"{json.dumps(r['by_pre'], ensure_ascii=False)}")
        for s in r["samples"][:1]:
            lines.append(f"    - 例：{s['pre']} · {s['q']}")
    if rep.get("unmapped_chunk_route_top"):
        lines += ["", "## 未能反查到具体文档的 chunk 路由 TOP 10（旧 KB 快照或非 md 来源）"]
        for route, n in rep["unmapped_chunk_route_top"][:10]:
            lines.append(f"- {route}: {n}")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", default="prod", choices=["prod", "test"])
    ap.add_argument("--date", default="")
    ap.add_argument("--export-dar", type=Path, default=DEFAULT_EXPORT_DAR)
    ap.add_argument("--kb-root", type=Path, default=DEFAULT_KB)
    args = ap.parse_args()
    proc = args.export_dar / args.env / "processed"
    date = args.date or _latest_date(proc)
    rep = build_report(args.export_dar, args.env, date, args.kb_root)
    out_json = proc / f"kb_effect_{date}.json"
    out_md = proc / f"kb_effect_{date}.md"
    out_json.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    out_md.write_text(render_md(rep), encoding="utf-8")
    print(f"written {out_json} / {out_md}")
    print(render_md(rep)[:1500])
    return 0


if __name__ == "__main__":
    sys.exit(main())
