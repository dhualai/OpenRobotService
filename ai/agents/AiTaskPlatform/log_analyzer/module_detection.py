"""USP algorithm module names and their path aliases."""

import re


_ALGORITHM_PATH_MARKERS = {
    "dynamic_map": ("DYNAMIC_MAP",),
    "task_manager": ("TASK-MANAGER", "TASK_MANAGER"),
    "tms_map": ("TMS-MAP-", "TMS_MAP_"),
    "map_preprocess": ("MAPPR", "PREPROCESS"),
    "ai_map": ("AI_MAP", "AI-MAP"),
}
_TMS = re.compile(r"(?<![A-Z0-9])TMS(?![A-Z0-9])")


def algorithm_module_from_path(log_path: str, name_hint: str = "") -> str:
    path = f"{log_path or ''} {name_hint or ''}".replace("\\", "/").upper()
    for module, markers in _ALGORITHM_PATH_MARKERS.items():
        if any(marker in path for marker in markers):
            return module
    return "tms" if _TMS.search(path) else "unknown"
