"""按 USP 执行环节补充技能候选，并为仲裁提供上下游分工。"""

import json
import re
from functools import lru_cache
from pathlib import Path

from ai.core.logging import get_logger
from ai.core.usp_knowledge import knowledge_path

logger = get_logger("ASSIGNER_DUAL_TREE")


@lru_cache(maxsize=2)
def _load(path: Path, modified_ns: int):
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data["steps"], list):
        return data
    if data.get("schema") != 1:
        raise ValueError("不支持的 USP 知识版本")
    # 保持既有召回规则与候选顺序。排查分支不参与派单，一跳依赖只进入仲裁。
    groups = data["groups"]
    edges = [e for e in data["edges"] if e["basis"] != "非调用关系" and e["dispatch_groups"] != []]
    return {
        "groups": [[k, g["name"], g["note"], "", "", g["pattern"]] for k, g in groups.items()],
        "paths": {k: g["routes"] for k, g in groups.items()},
        "checkpoints": {k: g["checkpoints"] for k, g in groups.items()},
        "steps": [[k, s["name"], " ".join(s["features"]), " ".join(s["skills"]), "",
                   s["routing"]["hint"], s["keys"], s["routing"]["pattern"]]
                  for k, s in data["steps"].items()],
        "edges": [[e["start"], e["end"], e["kind"], e["condition"], e["basis"]] for e in edges],
        "edge_groups": {f"{e['start']}>{e['end']}": e["dispatch_groups"]
                        for e in edges if e["dispatch_groups"] is not None},
    }


def _match(data, ticket, catalog):
    title = (ticket.title or "")[:300]
    facts = re.split(
        r"AI[ 已初给建排]|排查方向|初步判断|初步排查|助手已|可能原因|建议排查",
        (ticket.problem_description or "")[:480], maxsplit=1,
    )[0]

    def weight(pattern):
        return 3 * bool(re.search(pattern, title, re.I)) + bool(re.search(pattern, facts, re.I))

    # 与本地关系原型共用规则，最多展开两个命中环节和它们的一跳邻居。
    steps = {s[0]: s for s in data["steps"]}
    groups = sorted(((weight(g[5]), g[0]) for g in data["groups"]), reverse=True)
    for score, group in groups:
        if not score:
            return None
        members = dict.fromkeys(i for _, chain in data["paths"][group] for i in chain.split())
        hits = [(i, weight(steps[i][7])) for i in members]
        focus = [i for i, w in sorted(hits, key=lambda x: -x[1]) if w][:2]
        if focus:
            break
    else:
        return None
    for i in focus:
        if not isinstance(steps[i][3], str):
            return None
    # 共享节点允许跨组引用，但不能把其他业务的条件分支带入当前工单。
    scopes = data.get("edge_groups", {})
    edges = [e for e in data["edges"] if (e[0] in focus or e[1] in focus)
             and group in scopes.get(f"{e[0]}>{e[1]}", [group])]
    relevant = dict.fromkeys(focus + [i for e in edges for i in e[:2]])
    # 车端技能只能用于筛选车端组织实线成员，不能绕开组织树独立派人。
    vehicle_members = {
        uid for dept in catalog.departments_in("车端软件") for uid in dept.member_ids
    }
    skills = {}
    for leaf in catalog.leaves:
        if leaf.domain not in ("调度系统", "车端软件") or not leaf.is_actionable:
            continue
        owners = leaf.effective_engineer_ids()
        if leaf.domain == "车端软件":
            owners = [uid for uid in owners if uid in vehicle_members]
        if owners:
            skills[leaf.id] = (leaf, owners)
    return data, group, steps, skills, focus, relevant, edges


def _lookup(ticket, catalog):
    try:
        path = knowledge_path("USP_DISPATCH_RELATIONS")
        if not path:
            return None
        return _match(_load(path, path.stat().st_mtime_ns), ticket, catalog)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, re.error) as exc:
        logger.warning("USP 分工关系不可用 (%s)", type(exc).__name__)
        return None


def relation_candidates(ticket, catalog, available, present):
    """仅召回题面命中的环节。未核实的一跳邻居只供仲裁参考。"""
    match = _lookup(ticket, catalog)
    if not match:
        return {}, set()
    _, _, steps, skills, focus, _, _ = match
    candidates = {}
    covered = set(present)
    protected = set()
    for i in focus:
        # 同一环节已有可首接人员时，不为补齐同组成员挤占名额。
        owners = {}
        for sid in steps[i][3].split():
            skill = skills.get(sid)
            if skill:
                leaf, members = skill
                for uid in members:
                    owners.setdefault(uid, (leaf.name, leaf.domain))
        protected.update(present.intersection(owners))
        if covered.intersection(owners):
            continue
        for uid, responsibility in owners.items():
            if uid in available:
                candidates[uid] = responsibility
                covered.add(uid)
                break
    return candidates, protected


def _render(match, pool):
    data, group, steps, skills, focus, relevant, edges = match
    _, name, note, *_ = next(g for g in data["groups"] if g[0] == group)
    lines = []
    has_owner = False
    for i in relevant:
        _, label, _, ids, _, check, *_ = steps[i]
        owners = []
        for sid in ids.split():
            skill = skills.get(sid)
            if not skill:
                continue
            leaf, active = skill
            ranks = [str(n) for n, p in enumerate(pool, 1) if p.user_id in active]
            if ranks:
                owners.append(f"{leaf.name}（候选序号{'、'.join(ranks)}）")
        has_owner |= bool(owners)
        lines.append(f"{i} {label} → {' / '.join(owners) or '无对应候选'}。{check if i in focus else ''}")
    if not has_owner:
        return ""
    checks = [f"{signal} → {i}" for signal, i in data["checkpoints"][group] if i in relevant]
    return "\n".join([
        f"【USP 功能上下游】{name}。{note}",
        "仅用于选择首查环节，不代表现场已走过该路径。先匹配已证实的条件，"
        "再选对应候选；条件未知时优先查能区分上下游的交接点，不按业务名词或历史相似度定责。"
        "序号只用于查找候选，输出仍须使用其 id。",
        *lines,
        *[f"{a}→{b} {kind}（{flag[0] if flag else '可见'}）" for a, b, kind, _, *flag in edges],
        *checks,
    ])


def relation_context(ticket, catalog, pool) -> str:
    try:
        match = _lookup(ticket, catalog)
        return _render(match, pool) if match else ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        logger.warning("USP 分工关系不可用，沿用原仲裁 (%s)", type(exc).__name__)
        return ""
