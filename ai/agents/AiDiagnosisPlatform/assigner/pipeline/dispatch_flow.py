"""DispatchFlow 核心逻辑：智能派单主流程

流程:
    TicketContext + EngineerProfile
        │
        ▼
    【Step 0 提单人指定】(强信号"[指定处理人:X]" / LLM检测"转给张三" → 直接指派 + tip)
        │ (未指定 / 指定人找不到：写 tip 后继续)
        ▼
    倾向人（连续两次同 ID → 直派；首次画像完整才准入）
        │
        ▼
    【模糊强信号】dispatch_hint=severe → 直接进 Step7
        │
        ▼
    【双树派单】技能树 + 组织树（+ 历史相似工单）→ 候选池 → 单人直出 / 多人 LLM 裁决
        │ (双树未出结果 / 失败)
        ▼
    【Step 7 兜底】本单对接人 → 本单项目经理 → 配置项目经理；都空则未指派 + tip
"""

import re
from typing import Dict, List, NamedTuple, Optional, Tuple

from ai.core.logging import get_logger
from ai.agents.AiDiagnosisPlatform.assigner.settings import AssignerConfig
from ai.agents.AiDiagnosisPlatform.assigner.ranking.fallback_decision import (
    FallbackDecision,
    REASON_DUAL_TREE,
    REASON_VAGUE,
)
from ai.agents.AiDiagnosisPlatform.assigner.ranking.tags import match_vague_strong_signal
from ai.agents.AiDiagnosisPlatform.assigner.pipeline import preferred
from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dialogue import DispatchDialogue
from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
    AssignmentResult, EngineerProfile, TicketContext,
)

logger = get_logger("ASSIGNER")


class _Project(NamedTuple):
    code: str
    name: str
    contact_person_id: Optional[str]
    project_manager_id: Optional[str]
    project_manager: Optional[str]


def _project_snapshot(db, row):
    """仅补齐当前派单快照，不写项目表。已有 ID 即使失效也不按姓名另找人。"""
    manager_id = (row.project_manager_id or "").strip() or None
    name = (row.project_manager or "").strip()
    contact_id = (row.contact_person_id or "").strip() or None
    contact = (getattr(row, "contact_person", None) or "").strip()
    missing = {n for uid, n in ((manager_id, name), (contact_id, contact)) if not uid and n}
    if missing and row.code != "000":
        from ai.core.database import User
        from sqlalchemy import func
        from sqlalchemy.exc import SQLAlchemyError
        try:
            matches = db.query(User.id, User.name).filter(
                User.status == "active", func.trim(User.name).in_(missing),
            ).all()
        except SQLAlchemyError:
            logger.warning("核对项目人员姓名失败，保留已有 ID 和项目归属")
        else:
            # 数据库排序规则可能忽略大小写，仍以去除首尾空白后的完整姓名为准。
            def unique_id(person):
                ids = [uid for uid, actual in matches if person and (actual or "").strip() == person]
                return ids[0] if len(ids) == 1 else None

            manager_id = manager_id or unique_id(name)
            contact_id = contact_id or unique_id(contact)
    return _Project(row.code, row.name, contact_id, manager_id, name)

_YAORENBA_PROJECT_MARKER = "摇人吧服务号"
_FIELD_TEXT_MARKERS = (
    "车号", "车端", "地图", "路径规划", "锁区", "任务下发",
    "货叉", "现场任务", "雷达", "车辆",
)
_VEHICLE_ID = re.compile(r"[A-Za-z]{2,}-\d+")


def _is_yaorenba_field_entry(ticket) -> bool:
    """项目名被收成摇人吧，正文却是现场的车、地图或任务。只加提醒，不改派。"""
    project = (getattr(ticket, "project_name", None) or "").replace(" ", "").replace("\u3000", "")
    if _YAORENBA_PROJECT_MARKER not in project:
        return False
    if (getattr(ticket, "robot_type", None) or "").strip():
        return True
    if (getattr(ticket, "fault_code", None) or "").strip():
        return True
    text = "\n".join(
        str(getattr(ticket, name, None) or "")
        for name in ("title", "problem_description", "diagnosis_problem_summary", "location")
    )
    if _VEHICLE_ID.search(text):
        return True
    return any(marker in text for marker in _FIELD_TEXT_MARKERS)


def _user_id(value: Optional[str]) -> Optional[str]:
    """兼容用户名和用户 ID，身份服务不可用时保留原值。"""
    value = (value or "").strip()
    if not value:
        return None
    try:
        from app.core.user_identity import to_user_id
        return (to_user_id(value) or value).strip() or None
    except Exception:
        return value


def _fallback_candidate(rank: int, eng: EngineerProfile) -> Dict:
    """把单个工程师序列化为候选快照字典（供 task_dispatch_log.candidates，R2 弹窗数据源）。"""
    p = eng.dispatch_profile()
    return {
        "rank": rank,
        "engineer_id": eng.id,
        "name": eng.name,
        "department": p.get("dept"),
        "job_level": p.get("job_level"),
        "modules": p.get("modules"),
        "duty": p.get("duty"),
        "missing": p.get("missing") or [],
        # 保持重派弹窗的数据格式，兜底列表没有模型评分。
        "scores": {"llm": 0, "similar": 0, "cluster": 0, "history": 0, "total": 0},
        "tags": [],
    }


def _fallback_candidates(candidates: List[EngineerProfile], topk: int = 10) -> List[Dict]:
    """双树没有提供候选快照时，按部门、职级缺项从少到多展示，同组保留原顺序。"""
    ordered = sorted(candidates, key=lambda eng: len(eng.missing_fields()))
    return [_fallback_candidate(rank, eng) for rank, eng in enumerate(ordered[:topk], 1)]


def _dup_names(candidates: List["EngineerProfile"]) -> set:
    """返回候选工程师集合中出现次数 >1 的姓名集合。

    同名时（多个候选人姓名相同），人工阅读日志光看姓名无法区分谁是谁，
    因此在日志里对这些重名候选人追加 (users.id)。
    """
    from collections import Counter
    cnt = Counter((e.name or "").strip() for e in candidates)
    return {n for n, c in cnt.items() if c > 1 and n}


class DispatchFlow:
    def __init__(self, config: Optional[AssignerConfig] = None):
        self._config = config or AssignerConfig()
        self._fallback_decision = FallbackDecision(config=self._config)

    async def aassign(
        self,
        ticket_context: TicketContext,
        engineer_profiles: List[EngineerProfile],
    ) -> AssignmentResult:
        desc_preview = (ticket_context.problem_description or "")[:100].replace("\n", " ")
        # 统一派单日志前缀（工单编号置前）：便于按工单关联整条派单链路日志
        ltag = f"[派单:{ticket_context.id}]"
        dialogue = DispatchDialogue()
        logger.info(
            f"{ltag} 开始派单 | 工单={ticket_context.title[:50]!r} "
            f"| 描述={desc_preview!r} "
            f"| 故障码={ticket_context.fault_code or '-'} 车型={ticket_context.robot_type or '-'} "
            f"| 候选={len(engineer_profiles)}人"
        )
        if not engineer_profiles:
            raise ValueError("工程师列表为空。请检查 users 表人员数据是否就绪。")
        if not ticket_context.problem_description and not ticket_context.title:
            raise ValueError("问题描述和标题均为空，无法推断责任模块。")

        # ── Step 0: 提单人指定（LLM 识别是否指定期望接单人）──
        specified, specified_unresolved = await preferred.detect_preferred_assignee(
            ticket_context, engineer_profiles, dialogue,
        )
        if specified is not None:
            logger.info(
                f"{ltag} Step0 提单人指定 → {specified.engineer_name}"
                f"({specified.engineer_id}) 置信={specified.confidence_score:.2f}"
                f" preferred_id={specified.preferred_id} pinyin={specified.pinyin_match}"
            )
            return self._finalize_assignment(
                ticket_context, specified, engineer_profiles, "提单人指定", ltag, direct=True,
            )
        if specified_unresolved:
            logger.info(f"{ltag} Step0 指定人未命中，记下 specified_name={specified_unresolved!r} 进入后续")

        # 项目对接人可承接项目咨询，也用于 Step7 兜底。
        project = self._load_project_row(ticket_context)
        if project:
            ticket_context = ticket_context.model_copy(update={
                "project_verified": True, "project_id": project.code, "project_name": project.name,
            })
            # 产品项目只是提单入口，不能把其管理员当成现场负责人或兜底人。
            if ticket_context.project_scope != "现场项目":
                project = None
            ticket_context = ticket_context.model_copy(update={
                "project_manager_id": project.project_manager_id if project else None,
            })
        contact_assignee_id = self._resolve_contact_assignee(ticket_context, project)
        contact_name = None
        if contact_assignee_id:
            contact_name = next(
                (e.name for e in engineer_profiles if e.id == contact_assignee_id), contact_assignee_id,
            )
            logger.info(f"{ltag} 项目对接人: {contact_name}({contact_assignee_id})")

        # ── 用户倾向处理人（前端传 ticket.preferred_assignee=users.id；未传不生效）──
        # 连续两次同一倾向人 ID → 无条件直派（不问画像全不全）。
        # 首次：画像完整 → 进入双树候选；画像不全 → 不准入 + tip，请再重派一次。
        preferred_assignee_id = None
        pref_raw = _user_id(ticket_context.preferred_assignee)
        pref_incomplete_first_guard = False
        if self._config.preferred_assignee_enabled and pref_raw:
            prev_pref = self._prev_dispatch_preferred_id(ticket_context.id)
            if prev_pref == pref_raw:
                # 产品保证：重派倾向人来自用户表，ID 一定存在；此处失败只可能是查库异常。
                direct = preferred.assign_confirmed(pref_raw, ltag)
                if direct is not None:
                    return self._finalize_assignment(
                        ticket_context, direct, engineer_profiles, "倾向人连续两次确认", ltag, direct=True,
                    )
                logger.error(
                    f"{ltag} 倾向人连续两次确认直派失败（查库异常）{pref_raw}，降级智能派单"
                )
            in_pool = next(
                (e for e in engineer_profiles if e.id == pref_raw), None,
            )
            if in_pool is not None:
                preferred_assignee_id = pref_raw
                logger.info(
                    f"{ltag} 用户倾向处理人: {in_pool.name}({pref_raw})（进入双树候选）"
                )
            else:
                pref_incomplete_first_guard = True
                logger.info(
                    f"{ltag} 用户倾向处理人 {pref_raw} 画像不完整/不在准入池："
                    f"首次护栏不准入，智能派单结束后 tip 提醒；"
                    f"若再次选择同一人将无条件直派"
                    f"（上次 preferred_id={prev_pref or '-'}）"
                )

        # 模糊强信号直接兜底，其余工单优先由双树决策。
        severe = match_vague_strong_signal(ticket_context, self._config)
        result = None
        routing = {}
        if not severe:
            from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import run_dual_tree
            result = await run_dual_tree(
                ticket_context, engineer_profiles,
                preferred_assignee_id=preferred_assignee_id,
                prev_assignee_id=self._resolve_prev_assignee_id(ticket_context),
                contact_assignee_id=contact_assignee_id,
                creator_id=self._resolve_creator_id(ticket_context),
                config=self._config, routing=routing,
            )

        source = "双树派单"
        if result is None:
            source = "Step7兜底"
            reason = REASON_VAGUE if severe else REASON_DUAL_TREE
            logger.info(f"{ltag} {reason} → {source}")
            result = self._run_step7(
                project, contact_assignee_id, contact_name, engineer_profiles, reason, ltag,
                domain=routing.get("primary_domain"),
            )
            if routing:
                result.profile = {**(result.profile or {}), "dual_tree": routing}
        return self._finalize_assignment(
            ticket_context, result, engineer_profiles, source, ltag, specified_unresolved,
            pref_incomplete_first_guard=pref_incomplete_first_guard, preferred_id=pref_raw,
        )

    def _run_step7(
        self, row, contact_id, contact_name, engineers, reason, ltag, *, domain=None,
    ) -> AssignmentResult:
        """对接人 → 本单项目经理 → 配置项目经理。都空则返回未指派结果（写 tip，不编造接单人）。

        这三人都是配置的兜底人，不看智能派单准入门槛（画像可以不完整）。
        """
        users = self._active_users()

        def valid_id(uid, role):
            if uid and users is not None and str(uid) not in users:
                logger.info(f"{ltag} Step7 跳过失效{role} {uid}")
                return None
            return uid

        pm_id, pm_name = self._pm_from_row(row, engineers, users)
        from ..settings import product_coordinator
        coordinator = product_coordinator(self._config, domain, users)
        cfg_id, cfg_name = coordinator or self._config_project_manager(users) or (None, None)
        result = self._fallback_decision.decide(
            contact_id=valid_id(contact_id, "项目对接人"), contact_name=contact_name,
            project_pm_id=valid_id(pm_id, "项目经理"), project_pm_name=pm_name,
            config_pm_id=valid_id(cfg_id, "配置项目经理"), config_pm_name=cfg_name,
            reason=reason,
        )
        if result is None:
            logger.error(
                f"{ltag} Step7 对接人与项目经理都空，派单失败（写 tip 不派人）"
            )
            return AssignmentResult(
                engineer_id="",
                engineer_name="",
                confidence_score=0.0,
                reasoning="暂时无法派单，请确认项目对接人或项目经理已配置且账号可用。",
                decision_type="fallback",
                profile={"unassignable": True},
            )
        if result.engineer_id == contact_id:
            role = "项目对接人"
        elif result.engineer_id == pm_id:
            role = "本项目的项目经理"
        else:
            role = f"{domain}项目负责人" if coordinator else "默认项目经理"
        name = result.engineer_name if result.engineer_name != result.engineer_id else ""
        why = "目前描述不足以判断具体问题" if reason == REASON_VAGUE else "暂未找到职责明确匹配的工程师"
        result.reasoning = f"{why}，先由{role}{name}协助确认负责团队。"
        logger.info(
            f"{ltag} Step7 → {result.engineer_name}({result.engineer_id}) 理由={reason}"
        )
        return result

    def _finalize_assignment(
        self, ticket, result, candidates, source, ltag, specified_unresolved=None, *,
        direct: bool = False, pref_incomplete_first_guard: bool = False, preferred_id: Optional[str] = None,
    ) -> AssignmentResult:
        winner = None
        if result.engineer_id:
            winner = next((e for e in candidates if e.id == result.engineer_id), None)
        # 日志只记录决策时的候选，不能把后补的弹窗数据当作模型排名。
        self._log_assignment_result(ticket, result, candidates, source, ltag, winner=winner)
        # 直派已包含指定人画像和匹配标记，不能用倾向人或双树画像覆盖。
        if direct:
            if _is_yaorenba_field_entry(ticket):
                result.profile = {**(result.profile or {}), "yaorenba_field_entry": True}
            return result
        if winner is not None:
            profile = winner.dispatch_profile()
            if "dual_tree" in (result.profile or {}):
                profile["dual_tree"] = result.profile["dual_tree"]
            result.profile = profile
            # 双树主链已自带完整候选快照时予以保留；Step7 兜底则用候选人补齐
            if not result.candidates:
                result.candidates = _fallback_candidates(candidates)
        pref_id = preferred_id or _user_id(ticket.preferred_assignee)
        if pref_id:
            result.preferred_id = pref_id
            result.matched_pref = bool(result.engineer_id and result.engineer_id == pref_id)
        field_entry = _is_yaorenba_field_entry(ticket)
        if specified_unresolved or pref_incomplete_first_guard or field_entry:
            prof = dict(result.profile or {})
            if field_entry:
                prof["yaorenba_field_entry"] = True
            if specified_unresolved:
                prof["specified_name"] = specified_unresolved
            if pref_incomplete_first_guard:
                prof["pref_incomplete_first_guard"] = True
            result.profile = prof

        return result

    def _log_assignment_result(
        self,
        ticket: TicketContext,
        result: AssignmentResult,
        candidates: List[EngineerProfile],
        source: str,
        ltag: str = "[派单]",
        *, winner: Optional[EngineerProfile] = None,
    ):
        """打印派单结果汇总日志（工单 + 被派人完整画像 + Top3 排名）"""
        _dup = _dup_names(candidates)
        # ── 被派人完整画像 ──
        if winner:
            modules_str = winner.modules_display() or "-"
            duty = (winner.duty_text or "")[:120].replace("\n", " ")
            reason = (result.reasoning or "").replace("\n", " ")
            winner_label = f"{winner.name}({winner.id})" if (winner.name or "") in _dup else winner.name
            logger.info(
                f"{ltag} 派单结果[{source}] | "
                f"工单={ticket.title[:60]!r} | "
                f"指派={winner_label} "
                f"部门={winner.department or '-'} 职级=L{winner.job_level} | "
                f"置信度={result.confidence_score:.0%} 决策={result.decision_type} | "
                f"模块=[{modules_str}] | "
                f"职责={duty} | "
                f"理由={reason[:200]}"
            )
        elif (result.profile or {}).get("unassignable") or not result.engineer_id:
            logger.info(
                f"{ltag} 派单结果[{source}] | 工单={ticket.title[:60]!r} | "
                f"未指派 unassignable | 理由={(result.reasoning or '')[:120]}"
            )

        top3 = (result.candidates or [])[:3]
        if top3:
            lines = []
            for rank, row in enumerate(top3, 1):
                name = row.get("name") or "未知"
                if name in _dup:
                    name = f"{name}({row.get('engineer_id')})"
                tags = "".join(f" [{tag}]" for tag in row.get("tags") or [])
                scores = row.get("scores") or {}
                lines.append(
                    f"#{rank} {name}{tags} 总={scores.get('total', 0):.2f} "
                    f"技能={scores.get('llm', 0):.2f} 相似={scores.get('similar', 0):.2f}"
                )
            logger.info(f"{ltag} 候选Top3 | {' | '.join(lines)}")

    @staticmethod
    def _resolve_creator_id(ticket: TicketContext) -> Optional[str]:
        """识别提单人 users.id，供双树裁决打标签。"""
        return _user_id(ticket.creator)

    # ── 项目对接人 / 项目经理（Step7 兜底）──
    @staticmethod
    def _load_project_row(ticket: TicketContext):
        """按 project_id / project_name 查 project 表。失败返回 None。"""
        code = (ticket.project_id or "").strip()
        name = (ticket.project_name or "").strip()
        if not code and not name:
            return None
        try:
            from ai.core.database import ProjectDelivery, SessionLocal
            db = SessionLocal()
            try:
                query = db.query(ProjectDelivery)
                if code:
                    row = query.filter(ProjectDelivery.code == code).one_or_none()
                else:
                    row = query.filter(ProjectDelivery.name == name).one_or_none()
                return _project_snapshot(db, row) if row else None
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"[派单:{ticket.id}] 查项目失败: {e}")
            return None

    @staticmethod
    def _resolve_contact_assignee(ticket: TicketContext, row) -> Optional[str]:
        """项目对接人 users.id；没有则 None。"""
        if not row:
            return None
        cid = (row.contact_person_id or "").strip()
        if not cid:
            logger.info(
                f"[派单:{ticket.id}] 项目对接人缺失（contact_person_id 为空）: "
                f"project={row.code or row.name}"
            )
            return None
        return cid

    def _pm_from_row(self, row, engineers, users) -> Tuple[Optional[str], Optional[str]]:
        """使用项目快照已核对的经理 ID，展示姓名以在职账号为准。"""
        pmid = (getattr(row, "project_manager_id", None) or "").strip()
        if not pmid:
            return None, None
        name = (users or {}).get(pmid) or (getattr(row, "project_manager", None) or "").strip()
        if not name:
            name = next((e.name for e in (engineers or []) if e.id == pmid), "")
        return pmid, name or (users or {}).get(pmid) or pmid

    @staticmethod
    def _active_users() -> Optional[Dict[str, str]]:
        """本次兜底共用在职名单。查询失败时跳过校验，空名单则无人可派。"""
        try:
            from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import _fetch_from_users_table
            return {
                str(row["id"]): (row.get("name") or "").strip()
                for row in _fetch_from_users_table() or [] if row and row.get("id")
            }
        except Exception as e:
            logger.warning(f"[派单] 校验兜底人有效性失败，跳过校验: {e}")
            return None

    def _config_project_manager(self, users) -> Optional[tuple]:
        pm_id = (getattr(self._config, "project_manager_id", "") or "").strip()
        if not pm_id:
            return None
        nm = (users or {}).get(pm_id) or (
            getattr(self._config, "project_manager_name", "") or ""
        ).strip()
        if not nm:
            logger.warning(
                f"[派单] 配置了项目经理 pm_id={pm_id} 但未查到姓名，仍按该 ID 兜底"
            )
            nm = pm_id
        return str(pm_id), nm

    # ── 用户倾向处理人（preferred_assignee）──
    @staticmethod
    def _prev_dispatch_preferred_id(task_id) -> Optional[str]:
        """只看上一轮，未指定也会中断连续确认。"""
        try:
            from sqlalchemy import select
            from app.core.db import SessionLocal
            from app.models.task_dispatch_log import TaskDispatchLog

            tid = int(task_id) if str(task_id).isdigit() else task_id
            db = SessionLocal()
            try:
                row = db.execute(
                    select(TaskDispatchLog.preferred_id)
                    .where(TaskDispatchLog.task_id == tid)
                    .order_by(TaskDispatchLog.dispatch_round.desc(), TaskDispatchLog.id.desc())
                    .limit(1)
                ).scalar_one_or_none()
                return (str(row).strip() if row else None) or None
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"[派单:{task_id}] 读取上一轮 preferred_id 失败: {e}")
            return None

    @staticmethod
    def _resolve_prev_assignee_id(ticket: TicketContext) -> Optional[str]:
        return _user_id(ticket.prev_assignee)

    def reload_config(self):
        self._config.reload()
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import (
            invalidate_cache as invalidate_personnel,
        )
        invalidate_personnel()
