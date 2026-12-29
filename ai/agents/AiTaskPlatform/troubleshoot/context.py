"""排查前置上下文。

把五件事按固定顺序拼成一段交给调度/诊断：
  1. 工单性质（故障 / 需求 / 咨询 / 待确认）
  2. 问题领域（调度子领域 + 建议证据源）
  3. 项目基线（版本、车型、现场配置）
  4. 工单线索（车号、故障码、时间）
  5. 证据条件与排查要求，以及对应领域的排查流程

这段由程序生成，不依赖模型先判断；模型只在这段基础上决定怎么查。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .baseline import (
    extract_vehicle_ids,
    load_project_baseline,
    render_ticket_facts,
    ticket_version,
)
from .playbook import load_playbook
from .resolver import (
    KIND_FAULT,
    KIND_FEATURE,
    KIND_QUESTION,
    KIND_UNKNOWN,
    classify_kind,
    declared_kind,
    evidence_hints,
    kind_label,
    resolve_domain,
)

_LOG_EXTS = (".log", ".txt", ".csv", ".zip", ".tar", ".tgz", ".gz")
_IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")


@dataclass
class InvestigationContext:
    kind: str
    kind_reason: str
    domain: str
    domain_reason: str
    project_baseline: str
    ticket_facts: str
    evidence: str
    rules: str
    playbook: str = ""
    suggested_evidence: list[str] = field(default_factory=list)

    @property
    def is_feature(self) -> bool:
        return self.kind == KIND_FEATURE

    def render(self) -> str:
        if self.domain == "待判断":
            domain_line = "由本轮规划结合实际业务对象与状态判断；候选知识不代表工单归属。"
        elif self.domain:
            domain_line = (
                f"调度 · {self.domain}（依据：{self.domain_reason}"
                + (
                    f"；建议证据源：{'、'.join(self.suggested_evidence)}"
                    if self.suggested_evidence else ""
                )
                + "）"
            )
        else:
            domain_line = f"未识别为调度领域（{self.domain_reason}），不注入调度排查流程"
        parts = [
            "## 排查前置（领域为初筛提示，以实际业务过程和证据为准）",
            f"【工单性质】{kind_label(self.kind)}（依据：{self.kind_reason}）",
            f"【问题领域】{domain_line}",
            "【项目基线】\n" + self.project_baseline,
            "【工单线索】\n" + self.ticket_facts,
            "【证据条件】\n" + self.evidence,
            f"【排查要求】{self.rules}",
        ]
        if self.playbook:
            parts.append("【领域排查流程】\n" + self.playbook)
        return "\n\n".join(parts)


def _attachment_paths(ctx: Any) -> list[str]:
    atts = getattr(ctx, "attachments", None) or []
    out = []
    for att in atts:
        if not isinstance(att, dict):
            continue
        out.append(
            str(
                att.get("filename")
                or att.get("name")
                or att.get("object_path")
                or att.get("path")
                or ""
            )
        )
    return out


def _count_attachments(paths: Iterable[str]) -> tuple[int, int, int]:
    logs = images = other = 0
    for path in paths:
        low = str(path or "").lower()
        if not low:
            continue
        if low.endswith(_LOG_EXTS):
            logs += 1
        elif low.endswith(_IMG_EXTS):
            images += 1
        else:
            other += 1
    return logs, images, other


def _evidence_text(
    *,
    ssh_env_id: Optional[int],
    logs: int,
    images: int,
    others: int,
    has_discussion: bool,
) -> str:
    ssh_text = (
        f"已选择现场环境 #{ssh_env_id}（可 SSH 只读取证）"
        if ssh_env_id is not None
        else "未选择现场环境（不能 SSH 取证）"
    )
    return "\n".join([
        f"- 现场环境：{ssh_text}",
        f"- 日志附件：{'无' if logs == 0 else f'{logs} 个'}",
        f"- 图片附件：{'无' if images == 0 else f'{images} 个'}",
        f"- 其他附件：{'无' if others == 0 else f'{others} 个'}",
        f"- 讨论区：{'有本期讨论线索' if has_discussion else '无本期讨论线索'}",
    ])


def _rules_text(kind: str, *, has_ssh: bool, has_logs: bool) -> str:
    if kind == KIND_FEATURE:
        return (
            "这是需求，不是故障。不要派 log_analyze / usp_* 现场取证；"
            "先说明能力边界、现场版本是否支持，再给验收要点和需要补充的信息。"
        )
    if kind == KIND_QUESTION:
        return "先直接回答；需要产品事实时查知识库；不要编造现场数据。"
    if kind == KIND_UNKNOWN:
        return "先确认这是现场故障还是需求，再决定是否取证；不要凭标题猜。"
    if not has_ssh and not has_logs:
        return (
            "当前没有现场连接，也没有日志附件。区分现场反馈与推测，指导工程师在现场核对"
            "最有用的一项记录。确需补充时只要最小脱敏片段，不要求开放环境或提交完整报文。"
        )
    if has_ssh:
        return (
            "可用现场 SSH 只读取证：先确定发生时间和车号，按时间窗取日志；"
            "排队或超时时如实说明本次未取证。证据要写来源、覆盖范围与是否命中。"
        )
    return (
        "有日志附件：按领域流程先定位任务生命周期断在哪一步，再展开异常栈；"
        "结论要引用证据、写明覆盖范围和未命中，不要把没查到说成没发生。"
    )


def build_investigation_context(
    ctx: Any,
    *,
    query: str = "",
    attachment_paths: Optional[Iterable[str]] = None,
    semantic: bool = False,
    ssh_env_id: Optional[int] = None,
    has_discussion: bool = False,
) -> InvestigationContext:
    """从工单上下文组装排查前置块。所有读取失败都降级为空文本，不抛出。"""
    title = str(getattr(ctx, "title", "") or "")
    description = str(getattr(ctx, "description", "") or "")
    problem_summary = str(getattr(ctx, "problem_summary", "") or "")
    task_type = str(getattr(ctx, "task_type", "") or "")

    if semantic:
        kind, kind_reason = declared_kind(task_type)
        domain, domain_reason = "待判断", ""
    else:
        kind, kind_reason = classify_kind(task_type, title, description)
        domain, domain_reason = resolve_domain(title, description, problem_summary, query)
    project_id = str(getattr(ctx, "project_id", "") or "")
    project_name = str(getattr(ctx, "project_name", "") or "")
    metadata = getattr(ctx, "metadata_info", None)
    collected = getattr(ctx, "collected_info", None)
    version = ticket_version(
        metadata if isinstance(metadata, dict) else None,
        collected if isinstance(collected, dict) else None,
    )
    robot_type = str(getattr(ctx, "robot_type", "") or "")

    vehicle_ids = extract_vehicle_ids(
        " ".join([title, description, query, problem_summary]), robot_type,
    )
    facts = render_ticket_facts(
        robot_type=robot_type,
        fault_code=str(getattr(ctx, "fault_code", "") or ""),
        version=version,
        occurrence_time=str(getattr(ctx, "occurrence_time", "") or ""),
        created_at=str(getattr(ctx, "created_at", "") or ""),
        project_name=project_name,
        project_id=project_id,
        vehicle_ids=vehicle_ids,
    )
    baseline = load_project_baseline(project_id, query)

    paths = list(attachment_paths) if attachment_paths is not None else _attachment_paths(ctx)
    logs, images, others = _count_attachments(paths)
    evidence = _evidence_text(
        ssh_env_id=ssh_env_id,
        logs=logs,
        images=images,
        others=others,
        has_discussion=has_discussion,
    )
    rules = _rules_text(kind, has_ssh=ssh_env_id is not None, has_logs=logs > 0)
    playbook = load_playbook(domain) if kind == KIND_FAULT and not semantic else ""

    return InvestigationContext(
        kind=kind,
        kind_reason=kind_reason,
        domain=domain,
        domain_reason=domain_reason,
        project_baseline=baseline,
        ticket_facts=facts,
        evidence=evidence,
        rules=rules,
        playbook=playbook,
        suggested_evidence=evidence_hints(domain) if domain and not semantic else [],
    )


def build_investigation_for_context(
    ctx: Any,
    *,
    semantic: bool = False,
    query: str = "",
    ssh_env_id: Optional[int] = None,
    has_discussion: bool = False,
) -> InvestigationContext:
    """入口层统一调用：附件路径由 context 自己从 ctx.attachments 提取。"""
    return build_investigation_context(
        ctx,
        semantic=semantic,
        query=query,
        ssh_env_id=ssh_env_id,
        has_discussion=has_discussion,
    )
