"""为 USP 日志按问题和地图排序。"""
from __future__ import annotations

from pathlib import Path
from typing import List


_SERVICE_PRIORITY = (
    "DYNAMIC_MAP",
    "TMS-MAP-",
    "TMS-",
    "AI_map",
    "MapPreprocess",
    "TASK-MANAGER",
)

# 问题关键词 → 优先看的服务（命中则把对应服务提前）
_QUERY_SERVICE_HINTS = (
    (
        # 「路径规划中 / 不动」：手册 6.1 先 DYNAMIC_MAP（刷新+上轨），再 TMS
        ("路径规划中", "规划中", "规划卡住", "一直规划", "没有路径下发",
         "机器人不动", "车不动", "mapf", "下发路径", "路径下发"),
        ("DYNAMIC_MAP", "TMS-MAP-", "TMS-", "TASK-MANAGER", "AI_map", "MapPreprocess"),
    ),
    (
        ("不可达", "可达", "topo", "求解", "导航", "reach", "goal", "目标点", "无解"),
        # 地图专属 TMS（如 TMS-MAP-jingmen）常含该图求解；再 DYNAMIC_MAP / 通用 TMS
        ("TMS-MAP-", "DYNAMIC_MAP", "TMS-", "AI_map", "MapPreprocess", "TASK-MANAGER"),
    ),
    (
        ("路径", "规划", "path", "plan"),
        ("DYNAMIC_MAP", "TMS-MAP-", "TMS-", "AI_map", "MapPreprocess", "TASK-MANAGER"),
    ),
    (
        ("调度", "任务池", "充电", "休息点", "派车", "task-manager", "task_manager"),
        ("TASK-MANAGER", "DYNAMIC_MAP", "TMS-MAP-", "TMS-", "AI_map", "MapPreprocess"),
    ),
    (
        ("地图预处理", "preprocess"),
        ("MapPreprocess", "DYNAMIC_MAP", "TMS-MAP-", "TMS-", "AI_map", "TASK-MANAGER"),
    ),
)


def select_log_for_query(
    log_files: List[str],
    query: str = "",
    prefer_map_id: str = "",
) -> List[str]:
    """按用户问题重排日志文件；「不可达/路径/求解」优先 DYNAMIC_MAP/TMS，避免先读 TASK-MANAGER 心跳。

    prefer_map_id：现场探测拿到 map_id 时，把 TMS-MAP-{map_id} 提到对应优先级最前。
    """
    if not log_files:
        return []
    q = (query or "").lower()
    priority = list(_SERVICE_PRIORITY)
    for keywords, order in _QUERY_SERVICE_HINTS:
        if any(k.lower() in q for k in keywords):
            priority = list(order)
            break

    map_needle = ""
    mid = (prefer_map_id or "").strip()
    if mid:
        map_needle = f"TMS-MAP-{mid}".upper()

    def rank(path: str) -> tuple:
        name = Path(path).name
        blob = path.replace("\\", "/").upper()
        # 精确地图 Actor：目录名 TMS-MAP-{map_id} 也可命中（上传 zip 内常叫 debug_logs.log）
        if map_needle and map_needle in blob:
            for i, key in enumerate(priority):
                ku = key.upper()
                if ku == "TMS-MAP-" or ku.startswith("TMS-MAP"):
                    return (i, -1, name)
                if ku in blob:
                    return (i, -1, name)
            return (0, -1, name)
        for i, key in enumerate(priority):
            if key.upper() in blob:
                return (i, 0, name)
        return (len(priority), 0, name)

    return sorted(log_files, key=rank)
