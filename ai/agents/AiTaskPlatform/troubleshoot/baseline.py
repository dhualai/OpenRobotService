"""排查前置信息收集：项目基线 + 工单里的关键线索。

信息只从两处来：项目现场档案（project_info 只读快照）和工单文本。
读库失败一律降级为「未读取」，不阻断排查，也不编造。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, Optional

from ai.core.logging import get_logger

logger = get_logger("TASK_AGENT")

# XQE-1 / XPL-2 / XP1151-3（前缀 2–6 个字母，后接 1–4 位数字）
_VEHICLE_ID_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,6})[-_－—]([0-9]{1,4})(?![0-9])")
# 「XQE 1号车」/「XQE1号」
_VEHICLE_CN_RE = re.compile(r"([A-Za-z]{2,6})\s*([0-9]{1,4})\s*号(?:车)?")
_STOP_PREFIXES = {"VDA", "ISO", "GB", "HTTP", "TCP", "UDP", "MQTT", "USB"}
_MAX_VEHICLES = 10

_VERSION_META_KEYS = (
    "version", "usp_version", "dispatch_version", "scheduler_version", "调度版本",
)
_VERSION_INFO_KEYWORDS = ("版本", "version")


def extract_vehicle_ids(text: str, robot_type: str = "") -> list[str]:
    """从工单/提问文本里抽故障车号，规范成 PREFIX-N。

    只认「字母前缀 + 数字」这种带分隔或带「号车」的写法，避免把工单号、错误码、
    日期误当车号。robot_type 只在文本里出现类型名时用于补足，不做模糊匹配。
    """
    blob = text or ""
    found: list[str] = []

    def _add(prefix: str, num: str) -> None:
        p = (prefix or "").upper()
        if not p or p in _STOP_PREFIXES:
            return
        item = f"{p}-{int(num)}"
        if item not in found:
            found.append(item)

    for m in _VEHICLE_ID_RE.finditer(blob):
        _add(m.group(1), m.group(2))
    for m in _VEHICLE_CN_RE.finditer(blob):
        _add(m.group(1), m.group(2))

    # 车型字段在真实工单里可能是「XQC-3、3号车（XQC-3）」这类脏值，
    # 只有纯车型代号（2–6 个字母）才用于补「N号车」。
    rtype = (robot_type or "").strip().upper()
    if re.fullmatch(r"[A-Z]{2,6}", rtype):
        # 「1号车」这种只有数字的写法，在有车型时补成 XQE-1
        for m in re.finditer(r"(?<![0-9])([0-9]{1,4})\s*号(?:车)?", blob):
            _add(rtype, m.group(1))

    return found[:_MAX_VEHICLES]


def ticket_version(metadata: Optional[Dict[str, Any]], collected_info: Optional[Dict[str, Any]]) -> str:
    """工单里登记的版本号（提单字段 version / 调度版本）。"""
    if isinstance(metadata, dict):
        for key in _VERSION_META_KEYS:
            value = metadata.get(key)
            if value:
                return str(value).strip()[:60]
    if isinstance(collected_info, dict):
        for key, value in collected_info.items():
            if not value:
                continue
            if str(key).lower() in _VERSION_META_KEYS or any(
                kw in str(key) for kw in _VERSION_INFO_KEYWORDS
            ):
                return str(value).strip()[:60]
    return ""


def load_project_baseline(project_id: str, query: str = "") -> str:
    """项目基线：车型与载具、调度软件两组固定展开，环境/业务系统按提问补充。

    敏感字段由 project_info 统一过滤（口令、地址、远程码不会出现）。
    """
    pid = (project_id or "").strip()
    if not pid:
        return "（工单未关联项目：读不到调度版本、车型与现场配置，结论需要工程师补充）"
    try:
        from ai.agents.AiTaskPlatform.capabilities.tools.project_info import (
            load_snapshot,
            render_project_info,
        )

        nodes, values = load_snapshot(pid)
        text = render_project_info(nodes, values, "车型与载具 调度软件 " + (query or ""))
        return text.strip() or "（项目现场档案没有可引用的信息）"
    except Exception as exc:  # noqa: BLE001 — 档案读不到不能阻断排查
        logger.warning(f"[troubleshoot] 项目基线读取失败 project={pid}: {type(exc).__name__}")
        return "（项目现场信息读取失败：本段按缺失处理）"


def render_ticket_facts(
    *,
    robot_type: str = "",
    fault_code: str = "",
    version: str = "",
    occurrence_time: str = "",
    created_at: str = "",
    project_name: str = "",
    project_id: str = "",
    vehicle_ids: Optional[Iterable[str]] = None,
) -> str:
    """工单线索块。空字段写「未提供」，让模型知道是缺信息而不是没读到。"""
    vehicles = "、".join(list(vehicle_ids or [])[:10])
    project = (project_name or "").strip()
    pid = (project_id or "").strip()
    if project and pid:
        project_text = f"{project}（{pid}）"
    elif project or pid:
        project_text = project or pid
    else:
        project_text = "未关联项目"
    lines = [
        f"- 项目：{project_text}",
        f"- 车型：{(robot_type or '').strip() or '未提供'}",
        f"- 故障车号：{vehicles or '工单中未出现'}",
        f"- 故障码：{(fault_code or '').strip() or '未提供'}",
        f"- 工单版本：{(version or '').strip() or '未提供'}",
        f"- 发生时间：{(occurrence_time or '').strip() or '未提供'}",
        f"- 建单时间：{(created_at or '').strip() or '未提供'}",
    ]
    return "\n".join(lines)
