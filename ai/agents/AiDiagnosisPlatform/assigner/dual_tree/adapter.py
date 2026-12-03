"""双树派单生产适配层。

将双树搜索（技能树 + 组织树，数据源为 DB resp_trees/resp_nodes/resp_node_links）
适配为 DispatchFlow 生产主链：
- 输入：TicketContext + List[EngineerProfile]（+ 倾向人/原处理人/对接人/提单人上下文）
- 流程：
  1. 加载双树目录（带更新驱动缓存）
  2. DualTreeExperiment 按领域搜索技能树（关键词提名 + 语义兜底）与组织树（车型锚点 + 部门实线成员）
  3. 双路汇合（两边都有 > 仅技能 > 仅组织）
  4. 单人直接确定；多人时结合工程师职责、职级、双树命中来源及倾向人/原处理人标签由 LLM 最终裁定 1 人
- 输出：AssignmentResult（兼容 task_dispatch_log 与重派弹窗 candidates 格式）
- 异常兜底：双树任何环节失败或无人命中返回 None，调用方自动降级到旧流水线

不直接写库、不写 task_dispatch_log——落库由 DispatchFlow / AssignmentWorker 统一处理。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from ai.core.logging import get_logger
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.algorithm import (
    DualTreeExperiment,
    ExperimentResult,
    PersonHit,
)
from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.catalog import (
    Catalog,
    get_cached_catalog,
)
from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    AssignmentResult,
    EngineerProfile,
    TicketContext,
)

logger = get_logger("ASSIGNER_DUAL_TREE")


def _loads_json(raw: str) -> dict:
    match = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if not match:
        return {}
    try:
        data = json.loads(match.group())
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


async def run_dual_tree(
    ticket: TicketContext,
    engineers: List[EngineerProfile],
    *,
    preferred_assignee_id: Optional[str] = None,
    prev_assignee_id: Optional[str] = None,
    contact_assignee_id: Optional[str] = None,
    creator_id: Optional[str] = None,
    llm: Any = None,
    catalog: Optional[Catalog] = None,
) -> Optional[AssignmentResult]:
    """跑双树派单，返回 AssignmentResult 或 None（失败/无人）。

    独立异常隔离：任何异常都 catch 住返回 None，不阻塞生产流水线。
    """
    try:
        return await _run_inner(
            ticket,
            engineers,
            preferred_assignee_id=preferred_assignee_id,
            prev_assignee_id=prev_assignee_id,
            contact_assignee_id=contact_assignee_id,
            creator_id=creator_id,
            llm=llm,
            catalog=catalog,
        )
    except Exception as e:
        logger.warning(
            f"[双树:{ticket.id}] 双树派单异常，降级旧流水线: {e}",
            exc_info=True,
        )
        return None


def _build_candidate_pool(
    people: List[PersonHit],
    eng_map: Dict[str, EngineerProfile],
    preferred_assignee_id: Optional[str] = None,
) -> List[PersonHit]:
    """按双路汇合优先级构造最终裁决候选池（过滤组织侧无画像测试小号）。"""
    both = [p for p in people if len(p.sides) == 2]
    skill_only = [p for p in people if p.sides == ["技能"]]
    org_only_raw = [p for p in people if p.sides == ["组织"]]

    # 组织侧如果存在有正式画像的工程师，过滤掉未入画像池的测试小号；
    # 若该事业部（如新车型事业部）尚无旧画像工程师，则保留组织树实线成员。
    org_only_profiled = [p for p in org_only_raw if p.user_id in eng_map]
    org_only = org_only_profiled if org_only_profiled else org_only_raw

    pool: List[PersonHit] = []
    if both:
        pool.extend(both[:12])
        # 少量补充高权重的仅技能专家，防止跨部门协作时漏掉专人
        for p in skill_only[:4]:
            if len(pool) >= 14:
                break
            pool.append(p)
    elif skill_only:
        pool.extend(skill_only[:10])
        for p in org_only[:4]:
            if len(pool) >= 14:
                break
            pool.append(p)
    else:
        pool.extend(org_only[:25])

    # 若有结构化倾向接单人且不在当前窗口，强制带入供裁决参考
    if preferred_assignee_id and not any(p.user_id == preferred_assignee_id for p in pool):
        pref_hit = next((p for p in people if p.user_id == preferred_assignee_id), None)
        if pref_hit is not None:
            pool.append(pref_hit)
        elif preferred_assignee_id in eng_map:
            eng = eng_map[preferred_assignee_id]
            pool.append(PersonHit(
                user_id=eng.id,
                name=eng.name,
                sides=[],
                nodes=["用户倾向接单人"],
            ))

    return pool


def _person_tags(
    uid: str,
    *,
    preferred_assignee_id: Optional[str],
    prev_assignee_id: Optional[str],
    contact_assignee_id: Optional[str],
    creator_id: Optional[str],
) -> List[str]:
    tags: List[str] = []
    if preferred_assignee_id and uid == preferred_assignee_id:
        tags.append("倾向接单人")
    if prev_assignee_id and uid == prev_assignee_id:
        tags.append("原不满意处理人")
    if contact_assignee_id and uid == contact_assignee_id and uid != creator_id:
        tags.append("项目对接人")
    if creator_id and uid == creator_id:
        tags.append("提单人")
    return tags


def _base_confidence(person: PersonHit) -> float:
    if len(person.sides) == 2:
        return 0.85
    if person.sides == ["技能"]:
        return 0.72
    if person.sides == ["组织"]:
        return 0.62
    return 0.60


def _sides_label(person: PersonHit) -> str:
    if len(person.sides) == 2:
        return "技能树和组织树双路命中"
    if person.sides == ["技能"]:
        return "仅技能树命中"
    if person.sides == ["组织"]:
        return "仅组织树命中"
    return "倾向人补入"


async def _arbitrate_candidates(
    llm: Any,
    ticket: TicketContext,
    pool: List[PersonHit],
    eng_map: Dict[str, EngineerProfile],
    exp_result: ExperimentResult,
    *,
    preferred_assignee_id: Optional[str],
    prev_assignee_id: Optional[str],
    contact_assignee_id: Optional[str],
    creator_id: Optional[str],
) -> tuple[PersonHit, float, str]:
    """多人候选时由 LLM 结合双树命中 + 职责 + 职级 + 重派/倾向标签选定最终 1 人。"""
    domains_str = "、".join(
        f"{d.get('name')}({d.get('weight', 0):.2f})"
        for d in exp_result.domains
        if d.get("name")
    )
    lines = [
        "你是智能派单最终裁决官。双树（技能树+组织树）已经收紧出以下候选工程师，请从中选出最合适的 1 人。",
        "",
        "【裁决规则】",
        "1. 优先选择「技能树和组织树双路命中」且个人职责与工单问题最直接匹配的工程师。",
        "2. 职级规则：常规故障优先派 L1 一线专人；L2/L3 管理或 leader 仅在涉及跨部门协调、重大决策、产品/项目统筹或无合适一线时选择。",
        "3. 标签规则：标有「倾向接单人」的优先考虑（除非完全不对口）；标有「原不满意处理人」的说明用户重派想换人，应尽量避开；标有「提单人」的尽量不派给自己（除非无人可替代）。",
        "4. 只能从下面候选列表的 id 中选 1 个，不要编造 id。",
        "",
        "【工单信息】",
        f"标题：{ticket.title or ''}",
        f"描述：{(ticket.problem_description or '')[:1200]}",
    ]
    if ticket.project_name:
        lines.append(f"所属项目：{ticket.project_name}")
    if ticket.robot_type:
        lines.append(f"车型：{ticket.robot_type}")
    if ticket.fault_code:
        lines.append(f"故障码：{ticket.fault_code}")
    if ticket.preferred_assignee_remark:
        lines.append(f"重派备注：{ticket.preferred_assignee_remark}")
    lines.append(f"双树判定领域：{domains_str or '未定'}")
    lines.append("")
    lines.append("【候选人列表】")

    for idx, p in enumerate(pool, 1):
        eng = eng_map.get(p.user_id)
        tags = _person_tags(
            p.user_id,
            preferred_assignee_id=preferred_assignee_id,
            prev_assignee_id=prev_assignee_id,
            contact_assignee_id=contact_assignee_id,
            creator_id=creator_id,
        )
        tag_str = f" 标签=[{'、'.join(tags)}]" if tags else ""
        dept = eng.department if eng else ""
        lvl = f"L{eng.job_level}" if (eng and eng.job_level) else "L1"
        duty = (eng.duty_text or "").replace("\n", " ")[:180] if eng else ""
        roles_str = f" 树角色={'/' .join(p.roles)}" if p.roles else ""
        nodes_str = "、".join(p.nodes[:5])
        lines.append(
            f"{idx}. id={p.user_id} 姓名={p.name} 来源={_sides_label(p)}{roles_str} "
            f"命中节点=[{nodes_str}] 部门={dept} 职级={lvl}{tag_str}"
            + (f" 职责={duty}" if duty else "")
        )

    lines.append("")
    lines.append('输出 JSON：{"engineer_id":"候选人id","confidence":0.85,"reason":"一句话中文理由"}')

    try:
        raw = await llm.complete("\n".join(lines), max_tokens=400, temperature=0.0)
        data = _loads_json(raw)
        picked_id = str(data.get("engineer_id") or "").strip()
        picked = next((p for p in pool if p.user_id == picked_id), None)
        if picked is not None:
            try:
                conf = float(data.get("confidence") or _base_confidence(picked))
            except (TypeError, ValueError):
                conf = _base_confidence(picked)
            conf = max(0.3, min(0.98, conf))
            reason = str(data.get("reason") or "").strip()
            return picked, conf, reason
    except Exception as e:
        logger.warning(f"[双树:{ticket.id}] 多人裁决 LLM 调用失败，回退排序首位: {e}")

    # 降级：优先选非 prev_assignee 的首位
    fallback = next((p for p in pool if p.user_id != prev_assignee_id), pool[0])
    return fallback, _base_confidence(fallback), ""


def _build_candidates_snapshot(
    pool: List[PersonHit],
    eng_map: Dict[str, EngineerProfile],
    *,
    preferred_assignee_id: Optional[str],
    prev_assignee_id: Optional[str],
    contact_assignee_id: Optional[str],
    creator_id: Optional[str],
) -> List[Dict[str, Any]]:
    """生成与现有 task_dispatch_log.candidates / 重派弹窗完全兼容的候选快照。"""
    snapshot: List[Dict[str, Any]] = []
    for rank, person in enumerate(pool[:10], 1):
        eng = eng_map.get(person.user_id)
        tags = _person_tags(
            person.user_id,
            preferred_assignee_id=preferred_assignee_id,
            prev_assignee_id=prev_assignee_id,
            contact_assignee_id=contact_assignee_id,
            creator_id=creator_id,
        )
        if len(person.sides) == 2:
            tags.append("双路命中")
        elif person.sides == ["技能"]:
            tags.append("技能命中")
        elif person.sides == ["组织"]:
            tags.append("组织命中")

        base_score = _base_confidence(person)
        if person.skill_weight > 0:
            score_val = round(min(1.0, (base_score + person.skill_weight) / 2.0), 3)
        else:
            score_val = round(base_score, 3)

        missing: List[str] = []
        if eng is None:
            missing = ["department", "job_level", "responsibility_modules"]
        else:
            if not (eng.department or "").strip():
                missing.append("department")
            if not eng.job_level:
                missing.append("job_level")
            if not eng.responsibility_modules:
                missing.append("responsibility_modules")

        snapshot.append({
            "rank": rank,
            "engineer_id": person.user_id,
            "name": person.name,
            "department": eng.department if eng else "",
            "job_level": eng.job_level if eng else None,
            "modules": eng.all_modules() if eng else list(person.nodes),
            "duty": eng.duty_text if eng else None,
            "missing": missing,
            "scores": {
                "llm": round(person.skill_weight, 3),
                "similar": 0.0,
                "cluster": 0.0,
                "history": 0.0,
                "total": score_val,
            },
            "tags": tags,
            "sides": person.sides,
            "nodes": person.nodes,
        })
    return snapshot


async def _run_inner(
    ticket: TicketContext,
    engineers: List[EngineerProfile],
    *,
    preferred_assignee_id: Optional[str] = None,
    prev_assignee_id: Optional[str] = None,
    contact_assignee_id: Optional[str] = None,
    creator_id: Optional[str] = None,
    llm: Any = None,
    catalog: Optional[Catalog] = None,
) -> Optional[AssignmentResult]:
    # ── 1. 装载双树目录（优先 resp_trees，带缓存）──
    cat = catalog if catalog is not None else _load_catalog_from_db()
    if cat is None or (not cat.leaves and not cat.departments):
        logger.info(f"[双树:{ticket.id}] catalog 为空（DB 不可用或无树数据），跳过")
        return None

    # ── 2. 构造 ticket dict ──
    ticket_dict = {
        "id": str(ticket.id),
        "title": ticket.title or "",
        "problem_description": ticket.problem_description or "",
        "robot_type": ticket.robot_type or "",
        "project_name": ticket.project_name or "",
        "fault_code": ticket.fault_code or "",
    }

    # ── 3. 获取 LLM client ──
    if llm is None:
        from ai.core import get_llm_client
        llm = await get_llm_client()

    # ── 4. 跑双树搜索（生产模式：开启语义提名兜底 + 单部门自动选定 + 车型锚点）──
    experiment = DualTreeExperiment(
        cat,
        vehicle_map=cat.vehicle_map,
        semantic_skill_fallback=True,
        auto_select_single_dept=True,
    )
    result = await experiment.run(ticket_dict, llm)

    if not result.people:
        logger.info(f"[双树:{ticket.id}] 双树未推荐任何人")
        return None

    # ── 5. 构造候选池 & 最终裁决 ──
    eng_map = {e.id: e for e in engineers}
    pool = _build_candidate_pool(result.people, eng_map, preferred_assignee_id=preferred_assignee_id)
    if not pool:
        logger.info(f"[双树:{ticket.id}] 过滤后候选池为空")
        return None

    if len(pool) == 1 and pool[0].user_id != prev_assignee_id:
        winner_hit = pool[0]
        confidence = _base_confidence(winner_hit)
        arbiter_reason = ""
    else:
        winner_hit, confidence, arbiter_reason = await _arbitrate_candidates(
            llm,
            ticket,
            pool,
            eng_map,
            result,
            preferred_assignee_id=preferred_assignee_id,
            prev_assignee_id=prev_assignee_id,
            contact_assignee_id=contact_assignee_id,
            creator_id=creator_id,
        )

    engineer_id = winner_hit.user_id
    engineer_name = winner_hit.name
    eng = eng_map.get(engineer_id)

    domains_str = "、".join(
        d.get("name", "") for d in result.domains if d.get("name")
    )
    nodes_str = "、".join(winner_hit.nodes) if winner_hit.nodes else ""
    reason_sides = _sides_label(winner_hit)

    reasoning = f"双树派单（{reason_sides}）。领域：{domains_str}。节点：{nodes_str}。"
    if arbiter_reason:
        reasoning += f" 裁决：{arbiter_reason}"
    if result.issues:
        reasoning += f" 痕迹检查发现 {len(result.issues)} 个问题。"

    # 把选中人置顶后生成候选快照
    ordered_pool = [winner_hit] + [p for p in pool if p.user_id != winner_hit.user_id]
    candidates_snapshot = _build_candidates_snapshot(
        ordered_pool,
        eng_map,
        preferred_assignee_id=preferred_assignee_id,
        prev_assignee_id=prev_assignee_id,
        contact_assignee_id=contact_assignee_id,
        creator_id=creator_id,
    )

    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import (
        _engineer_profile_dict,
    )
    if eng is not None:
        profile = _engineer_profile_dict(eng)
    else:
        profile = {
            "dept": "",
            "job_level": None,
            "modules": list(winner_hit.nodes),
            "duty": None,
            "missing": ["department", "job_level", "responsibility_modules"],
        }

    profile["dual_tree"] = {
        "source": cat.source,
        "sides": winner_hit.sides,
        "nodes": winner_hit.nodes,
        "domains": domains_str,
        "candidates": [
            {
                "rank": idx,
                "engineer_id": p.user_id,
                "name": p.name,
                "sides": p.sides,
                "nodes": p.nodes,
            }
            for idx, p in enumerate(ordered_pool[:10], 1)
        ],
        "trace_issues": result.issues,
        "events": [
            {
                "action": ev.action,
                "tree": ev.tree,
                "node_id": ev.node_id,
                "node_name": ev.node_name,
                "parent_name": ev.parent_name,
                "state": ev.state,
                "detail": ev.detail,
            }
            for ev in result.events
        ],
    }

    logger.info(
        f"[双树:{ticket.id}] 双树推荐 → {engineer_name}({engineer_id})"
        f" 置信={confidence:.2f} ({reason_sides})"
        f" 领域={domains_str} 候选={len(pool)}人 source={cat.source}"
    )

    return AssignmentResult(
        engineer_id=engineer_id,
        engineer_name=engineer_name,
        confidence_score=confidence,
        reasoning=reasoning,
        decision_type="auto",
        profile=profile,
        candidates=candidates_snapshot,
    )


def _load_catalog_from_db() -> Optional[Catalog]:
    """从 DB 加载双树目录（带更新驱动缓存）。DB 不可用时返回 None。"""
    try:
        return get_cached_catalog()
    except Exception as e:
        logger.warning(f"双树 catalog 加载失败: {e}")
        return None
