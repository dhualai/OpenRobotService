"""代码智识模块的仓库范围与常量（与方案 3.1/3.3 对齐）。"""
from __future__ import annotations

from typing import Dict, List, Optional

# 交付平台（12 个，含 DataAnalysisPlatform / USP-MonitorPlatform / Simulator）
DELIVERY_REPOS: List[str] = [
    "Base",
    "DevicePlatform",
    "RobotAdapter",
    "TaskFlowPlatform",
    "MapPlatform",
    "StoragePlatform",
    "SimulatorPlatform",
    "ep-rcs-front",
    "usp-services",
    "DataAnalysisPlatform",
    "USP-MonitorPlatform",
    "Simulator",
]

CORE_REPO = "Core"

# 方案纳入的 5 个算法包仓库（usp-services requirements 中可能还有 mapf /
# execution_planner / shape_processor，当前不在镜像范围，报告里会标 unmapped）
ALGORITHM_REPOS: List[str] = [
    "usp-algorithm-ai-map",
    "usp-algorithm-data-structure",
    "usp-algorithm-dynamic-map",
    "usp-algorithm-task-manager",
    "usp-algorithm-decentralised-path-planning",
]

ALGORITHM_PACKAGE_TO_REPO: Dict[str, str] = {
    "usp_algorithm_ai_map": "usp-algorithm-ai-map",
    "usp_algorithm_data_structure": "usp-algorithm-data-structure",
    "usp_algorithm_dynamic_map": "usp-algorithm-dynamic-map",
    "usp_algorithm_task_manager": "usp-algorithm-task-manager",
    "usp_algorithm_decentralised_path_planning": "usp-algorithm-decentralised-path-planning",
}
ALGORITHM_REPO_TO_PACKAGE: Dict[str, str] = {
    v: k for k, v in ALGORITHM_PACKAGE_TO_REPO.items()
}

ALL_SEARCH_REPOS: List[str] = DELIVERY_REPOS + [CORE_REPO] + ALGORITHM_REPOS

_REPO_LOOKUP: Dict[str, str] = {}
for _name in ALL_SEARCH_REPOS:
    _REPO_LOOKUP[_name.lower()] = _name
    _REPO_LOOKUP[_name.replace("-", "_").lower()] = _name
    _REPO_LOOKUP[_name.replace("_", "-").lower()] = _name
_REPO_LOOKUP.update({
    "core": CORE_REPO,
    "usp-core": CORE_REPO,
    "usp_core": CORE_REPO,
    "usp_core_repo": CORE_REPO,
    "baseplatform": "Base",
    "device-platform": "DevicePlatform",
    "robot-adapter": "RobotAdapter",
    "taskflow": "TaskFlowPlatform",
    "task-flow-platform": "TaskFlowPlatform",
    "mapplatform": "MapPlatform",
    "storageplatform": "StoragePlatform",
    "simulatorplatform": "SimulatorPlatform",
    "simulator-platform": "SimulatorPlatform",
    "rcs-front": "ep-rcs-front",
    "ep_rcs_front": "ep-rcs-front",
    "usp_services": "usp-services",
    "dataanalysisplatform": "DataAnalysisPlatform",
    "monitorplatform": "USP-MonitorPlatform",
    "usp-monitor-platform": "USP-MonitorPlatform",
})


def canonical_repo(repo: Optional[str]) -> Optional[str]:
    """仓库名归一（大小写/连字符/下划线/常见简称）。未知返回 None。"""
    raw = str(repo or "").strip()
    if not raw:
        return None
    key = raw.lower()
    if key in _REPO_LOOKUP:
        return _REPO_LOOKUP[key]
    compact = key.replace("-", "").replace("_", "")
    for name in ALL_SEARCH_REPOS:
        if name.lower().replace("-", "").replace("_", "") == compact:
            return name
    return None


def is_algorithm_repo(repo: str) -> bool:
    return repo in ALGORITHM_REPOS


def is_delivery_repo(repo: str) -> bool:
    return repo in DELIVERY_REPOS
