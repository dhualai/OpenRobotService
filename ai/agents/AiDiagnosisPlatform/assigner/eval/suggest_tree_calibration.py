"""
技能树负责人校准建议：对照历史真实处理人，找出「常处理某类问题、但没挂在对应叶子上」的人。

只读，不写库。输出 Markdown 清单，由人逐条确认后再改树（避免把「谁有空」当成「谁负责」）。

数据来源：
    - run_dual_tree_history_eval.py 的结果 JSON（每条工单点亮了哪些技能树叶子 lit_leaves，真实处理人 truth）
    - 本地库里技能树当前的挂载（resp_nodes / resp_node_links，实线）

局限（读清单时要带着）：
    - 点亮的叶子是双树当时的判断，本身可能不准；所以用「支持数 + 占比」两道门槛过滤，不当结论用。
    - 真实处理人里有工作量集中的因素，一个人处理得多不等于他应该挂在那个叶子上。

用法（仓库根目录）：
    .venv/Scripts/python.exe ai/agents/AiDiagnosisPlatform/assigner/eval/suggest_tree_calibration.py \\
        --result ai/agents/AiDiagnosisPlatform/assigner/eval/data/dual_tree_eval_after_fp_fix.json
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

_project_root = Path(__file__).resolve().parents[5]
for _p in (str(_project_root), str(_project_root / "backend")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

DATA_DIR = Path(__file__).parent / "data"


# ───────────────────────── 纯函数（可单测）─────────────────────────

def build_suggestions(
    rows: List[dict],
    leaf_owners: Dict[str, Set[str]],
    *,
    min_support: int = 2,
    min_share: float = 0.2,
) -> Dict[str, object]:
    """
    rows：评测结果行（truth、lit_leaves=[{id,name,parent}]）。
    leaf_owners：叶子 id -> 当前实线挂载的人名集合。
    返回：
        add：[{leaf_id, leaf, parent, person, count, leaf_total, share}]  建议新增挂载
        idle_owners：[{leaf_id, leaf, owners, leaf_total}]  叶子被点亮很多次，但现有负责人一次都没处理过
        by_person：{人名: {total, items:[{leaf, parent, count, owned}]}}
    """
    leaf_person: Dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    leaf_total: collections.Counter = collections.Counter()
    leaf_meta: Dict[str, Tuple[str, str]] = {}
    person_total: collections.Counter = collections.Counter()

    for r in rows:
        truth = r.get("truth")
        if not truth:
            continue
        person_total[truth] += 1
        seen: Set[str] = set()
        for leaf in r.get("lit_leaves") or []:
            lid = str(leaf.get("id") or "")
            if not lid or lid in seen:
                continue
            seen.add(lid)
            leaf_meta[lid] = (leaf.get("name") or "", leaf.get("parent") or "")
            leaf_person[lid][truth] += 1
            leaf_total[lid] += 1

    add: List[dict] = []
    idle: List[dict] = []
    by_person: Dict[str, dict] = {}

    for lid, counter in leaf_person.items():
        owners = leaf_owners.get(lid, set())
        total = leaf_total[lid]
        name, parent = leaf_meta[lid]
        for person, cnt in counter.items():
            share = cnt / total
            owned = person in owners
            by_person.setdefault(person, {"total": person_total[person], "items": []})["items"].append(
                {"leaf": name, "parent": parent, "count": cnt, "owned": owned}
            )
            if not owned and cnt >= min_support and share >= min_share:
                add.append({
                    "leaf_id": lid, "leaf": name, "parent": parent, "person": person,
                    "count": cnt, "leaf_total": total, "share": round(share, 3),
                })
        if owners and total >= max(3, min_support + 1) and not (owners & set(counter)):
            idle.append({"leaf_id": lid, "leaf": name, "owners": sorted(owners), "leaf_total": total})

    add.sort(key=lambda x: (-x["count"], -x["share"], x["person"]))
    idle.sort(key=lambda x: -x["leaf_total"])
    for info in by_person.values():
        info["items"].sort(key=lambda x: -x["count"])
    return {"add": add, "idle_owners": idle, "by_person": by_person}


def render_markdown(result: Dict[str, object], *, top_leaves_per_person: int = 5) -> str:
    lines = [
        "# 技能树负责人校准建议（只读，待人工确认）",
        "",
        "来源：历史工单评测里「双树点亮的叶子」与真实处理人的对照。支持数和占比只是过滤条件，不是结论。",
        "",
        "## 一、按人看：他常处理的叶子，有没有挂在自己名下",
        "",
    ]
    by_person: Dict[str, dict] = result["by_person"]  # type: ignore[assignment]
    for person, info in sorted(by_person.items(), key=lambda kv: -kv[1]["total"]):
        if info["total"] < 5:
            continue
        lines.append(f"### {person}（处理 {info['total']} 条）")
        for it in info["items"][:top_leaves_per_person]:
            mark = "已挂载" if it["owned"] else "**未挂载**"
            lines.append(f"- {it['parent']} / {it['leaf']} ×{it['count']}（{mark}）")
        lines.append("")

    lines += ["## 二、建议新增的挂载（人 → 叶子）", ""]
    add: List[dict] = result["add"]  # type: ignore[assignment]
    if not add:
        lines.append("没有达到门槛的建议。")
    for a in add:
        lines.append(
            f"- [ ] {a['person']} → {a['parent']} / {a['leaf']}："
            f"处理 {a['count']}/{a['leaf_total']} 条（占 {a['share']:.0%}）"
        )

    lines += ["", "## 三、现有负责人一次都没处理过的热门叶子", ""]
    idle: List[dict] = result["idle_owners"]  # type: ignore[assignment]
    if not idle:
        lines.append("没有。")
    for i in idle:
        lines.append(f"- {i['leaf']}（点亮 {i['leaf_total']} 次）：现有负责人 {'、'.join(i['owners'])}，历史上都没处理过")
    return "\n".join(lines) + "\n"


# ───────────────────────── 读库（只读）─────────────────────────

def load_leaf_owners() -> Dict[str, Set[str]]:
    from app.core.db import SessionLocal
    from app.models.identity import UserDB
    from app.models.resp_tree import RespNode, RespNodeLink, RespTree

    db = SessionLocal()
    try:
        tree = db.query(RespTree).filter(RespTree.kind == "skill").first()
        if tree is None:
            return {}
        node_ids = {n.id for n in db.query(RespNode).filter(
            RespNode.tree_id == tree.id, RespNode.is_deleted.is_(False)
        ).all()}
        names = {u.id: (u.name or "") for u in db.query(UserDB).all()}
        owners: Dict[str, Set[str]] = collections.defaultdict(set)
        for link in db.query(RespNodeLink).filter(RespNodeLink.link_type == "solid").all():
            if link.node_id in node_ids and names.get(link.user_id):
                owners[str(link.node_id)].add(names[link.user_id])
        return dict(owners)
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="技能树负责人校准建议（只读）")
    ap.add_argument("--result", required=True, help="run_dual_tree_history_eval.py 产出的结果 JSON")
    ap.add_argument("--out", default=str(DATA_DIR / "tree_calibration_suggestions.md"))
    ap.add_argument("--min-support", type=int, default=2)
    ap.add_argument("--min-share", type=float, default=0.2)
    args = ap.parse_args()

    rows = json.loads(Path(args.result).read_text(encoding="utf-8"))
    if not any(r.get("lit_leaves") for r in rows):
        raise SystemExit("结果里没有 lit_leaves，请用 run_dual_tree_history_eval.py 重新生成结果")
    suggestions = build_suggestions(
        rows, load_leaf_owners(), min_support=args.min_support, min_share=args.min_share
    )
    Path(args.out).write_text(render_markdown(suggestions), encoding="utf-8")
    print(f"建议新增挂载 {len(suggestions['add'])} 条；热门叶子负责人空转 {len(suggestions['idle_owners'])} 条")
    print(f"已写入：{args.out}")


if __name__ == "__main__":
    main()
