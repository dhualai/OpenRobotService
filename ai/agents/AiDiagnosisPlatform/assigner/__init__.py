"""Assigner（智能派单） — AiDiagnosisPlatform 子模块

工单生成后自动推荐负责人。

重要：本包 __init__ 只做轻量导出，禁止在顶层 import pipeline / ranking / recall。
后端开发者模式与归档派审会 ``import assigner.settings`` / ``assigner.archive_review``，
若顶层拉起重依赖（numpy 等），会在未装 AI 依赖的后端进程里直接炸。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional

__all__ = [
    "DispatchFlow",
    "AssignmentResult",
    "EngineerProfile",
    "TicketContext",
    "load_engineers",
    "invalidate_personnel_cache",
    "assign_ticket",
    "ensure_dispatch_ready",
]

if TYPE_CHECKING:
    from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow
    from ai.agents.AiDiagnosisPlatform.assigner.schemas import (
        AssignmentResult,
        EngineerProfile,
        TicketContext,
    )

# 进程级 DispatchFlow 单例（避免每张工单重复加载配置/构建流水线）
_dispatch_singleton = None


def __getattr__(name: str):
    """按需导出，兼容 ``from assigner import DispatchFlow`` 等旧写法。"""
    if name == "DispatchFlow":
        from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow

        return DispatchFlow
    if name in ("AssignmentResult", "EngineerProfile", "TicketContext"):
        from ai.agents.AiDiagnosisPlatform.assigner import schemas as _schemas

        return getattr(_schemas, name)
    if name == "load_engineers":
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import load_engineers

        return load_engineers
    if name == "invalidate_personnel_cache":
        from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import (
            invalidate_cache as invalidate_personnel_cache,
        )

        return invalidate_personnel_cache
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def ensure_dispatch_ready():
    """预热并返回进程级 DispatchFlow 单例（Worker 启动时调用，避免首单卡顿）。

    首次调用会加载配置 + 构建整个派单流水线（部门过滤/召回/精排/决策），
    之后复用单例。支持配置热更新后调用 reload_config() 刷新。
    """
    global _dispatch_singleton
    if _dispatch_singleton is None:
        from ai.agents.AiDiagnosisPlatform.assigner.pipeline.dispatch_flow import DispatchFlow
        from ai.core.logging import get_logger

        _dispatch_singleton = DispatchFlow()
        get_logger("ASSIGNER").info("派单 DispatchFlow 预热完成（配置 + 流水线就绪）")
    return _dispatch_singleton


async def warm_dispatch_caches() -> None:
    """后台预热派单要用的重资源：向量模型 + 问题簇缓存。

    冷启动时首单要等模型加载和历史单向量化（实测约 35–50 秒），这段在 Worker 启动时做掉。
    任何一步失败只记日志，派单时仍会懒加载，不影响主流程。
    """
    from ai.core.logging import get_logger

    log = get_logger("ASSIGNER")
    try:
        from ai.core import get_embed_client

        ec = await get_embed_client()
        await ec.embed("派单预热")
    except Exception as e:
        log.warning(f"派单向量模型预热失败（将随首单懒加载）: {e}")
    try:
        from ai.agents.AiDiagnosisPlatform.assigner.recall.expertise_recall import ExpertiseRecall

        await ExpertiseRecall()._ensure_cache()
        log.info("派单问题簇缓存预热完成")
    except Exception as e:
        log.warning(f"派单问题簇缓存预热失败（将随首单懒加载）: {e}")


async def assign_ticket(
    *,
    title: str,
    problem_description: str,
    ticket_id: str = "",
    status: str = "待派单",
    priority: str = "中",
    ticket_type: str = "问题",
    session_id: Optional[str] = None,
    source: Optional[str] = None,
    location: Optional[str] = None,
    robot_type: Optional[str] = None,
    fault_code: Optional[str] = None,
    special_notes: Optional[str] = None,
    project_name: Optional[str] = None,  # 预留：未来按项目缩小范围
    project_id: Optional[str] = None,
    required_skills: Optional[List[str]] = None,
    diagnosis_hypotheses: Optional[List[str]] = None,
    diagnosis_ruled_out: Optional[List[str]] = None,
    diagnosis_collected_info: Optional[Dict[str, str]] = None,
    diagnosis_problem_summary: Optional[str] = None,
    diagnosis_rounds: Optional[int] = None,
    dispatch_hint: Optional[str] = None,  # 提单信息充分性信号（lacking/severe），信息充分为 None
    contact: Optional[str] = None,
    creator: Optional[str] = None,
    preferred_assignee: Optional[str] = None,  # 预留：用户提单时填写的倾向处理人（users.id）
    preferred_assignee_remark: Optional[str] = None,  # 重新派单时的备注/原因（拼入描述供派单算法参考）
    prev_assignee: Optional[str] = None,  # 重新派单前的原处理人 users.id（识别"对谁不满意/换掉谁"）
    curr_step_name: Optional[str] = None,  # 提单时记下的当前阶段（tasks.curr_step_name）
):
    from ai.agents.AiDiagnosisPlatform.assigner.schemas import TicketContext
    from ai.agents.AiDiagnosisPlatform.assigner.sync.engineers_sync import load_engineers

    engineers = load_engineers()
    if not engineers:
        raise ValueError("工程师画像为空，请检查 users 表人员数据是否就绪")

    if not ticket_id:
        import time

        ticket_id = f"ticket_{int(time.time())}"

    # 重新派单备注：拼到问题描述之后，作为派单算法（部门判定/召回/LLM 决策）的补充上下文
    if preferred_assignee_remark and (preferred_assignee_remark or "").strip():
        _remark = str(preferred_assignee_remark).strip()
        problem_description = (problem_description or "") + f"\n【重新派单备注】{_remark}"

    ctx = TicketContext(
        id=ticket_id,
        title=title,
        problem_description=problem_description,
        status=status,
        priority=priority,
        ticket_type=ticket_type,
        session_id=session_id,
        source=source,
        location=location,
        robot_type=robot_type,
        fault_code=fault_code,
        special_notes=special_notes,
        project_name=project_name,
        project_id=project_id or "",
        required_skills=required_skills or [],
        diagnosis_hypotheses=diagnosis_hypotheses,
        diagnosis_ruled_out=diagnosis_ruled_out,
        diagnosis_collected_info=diagnosis_collected_info,
        diagnosis_problem_summary=diagnosis_problem_summary,
        diagnosis_rounds=diagnosis_rounds,
        dispatch_hint=dispatch_hint,
        contact=contact,
        creator=creator,
        preferred_assignee=preferred_assignee,
        preferred_assignee_remark=preferred_assignee_remark,
        prev_assignee=prev_assignee,
        curr_step_name=curr_step_name,
    )

    # 复用进程级 DispatchFlow 单例（由 ensure_dispatch_ready 懒加载/预热）
    dispatch = ensure_dispatch_ready()
    return await dispatch.aassign(ctx, engineers)
