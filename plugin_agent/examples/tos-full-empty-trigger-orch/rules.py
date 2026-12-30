"""纯逻辑辅助函数（无网络、无副作用），便于单测。"""
from __future__ import annotations

from typing import Any

# 编排版任务状态枚举：CREATED/SCHEDULING/FINISHED/FAILED/CANCELLED（双 L）
IN_FLIGHT_STATUSES = {"CREATED", "SCHEDULING"}


def text(value: Any) -> str:
    """把任意值规整为去空白字符串（None -> ""）。"""
    if value is None:
        return ""
    return str(value).strip()


def as_rows(data: Any) -> list:
    """把接口 data 规整为行列表（编排版查询接口 data 常见为数组）。"""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("records", "list", "items", "content", "data", "rows"):
            value = data.get(key)
            if isinstance(value, list):
                return value
    return []


def storage_ids(config: dict, key: str) -> list:
    """读取配置里的库位业务编号列表（支持数组或逗号分隔字符串）。"""
    raw = config.get(key) or []
    if isinstance(raw, str):
        raw = raw.split(",")
    result = []
    for item in raw:
        item_text = text(item)
        if item_text and item_text not in result:
            result.append(item_text)
    return result


def build_order_id(config: dict, source_storage: str, target_storage: str) -> str:
    """确定性上游业务单号（创建任务请求体 id，响应/回调里叫 sourceTaskId）。

    同一 (起点, 终点) 组合永远生成同一个单号，编排版对未终态的同 id 幂等返回已有任务，
    因此本插件不会为同一搬运需求重复下单。
    """
    prefix = text(config.get("order_id_prefix")) or "TOS-TRANSFER"
    sep = text(config.get("order_id_separator")) or "-"
    return f"{prefix}{sep}{source_storage}{sep}{target_storage}"


def analyse_in_flight(tasks: list) -> tuple:
    """从在途任务提取 (被 pick 占用的库位, 被 drop 占用的库位, sourceTaskId 集合)。

    注意：sourceTaskId 是上游业务单号，不是 USP 任务 ID（data.id）。
    """
    pick_used: set = set()
    drop_used: set = set()
    source_task_ids: set = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        source_task_id = text(task.get("sourceTaskId"))
        if source_task_id:
            source_task_ids.add(source_task_id)
        for node in task.get("taskNodeList") or []:
            if not isinstance(node, dict):
                continue
            storage = text(node.get("storageLocationId"))
            if not storage:
                continue
            action = text(node.get("action")).lower()
            if action == "pick":
                pick_used.add(storage)
            elif action == "drop":
                drop_used.add(storage)
            else:
                # 动作未知时保守视为两端均被占用，避免重复下单
                pick_used.add(storage)
                drop_used.add(storage)
    return pick_used, drop_used, source_task_ids


def select_pair(full_sources: list, empty_targets: list, pick_used: set,
                drop_used: set, source_task_ids: set, order_id_factory) -> tuple:
    """选出本轮要下单的 (起点, 终点)；没有可下单组合时返回 (None, None)。"""
    for source in full_sources:
        candidate_ids = [order_id_factory(source, t) for t in empty_targets]
        if source in pick_used or any(oid in source_task_ids for oid in candidate_ids):
            continue
        for target in empty_targets:
            if target in drop_used or target in pick_used:
                continue
            return source, target
    return None, None
