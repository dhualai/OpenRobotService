"""领域排查流程（SKILL）加载。

第一版只有调度领域：所有调度子领域共用 `skills/usp-dispatch-troubleshooting`。
文件缺失或读取失败返回空，调用方照常排查，不阻断。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

_SKILLS_ROOT = Path(__file__).resolve().parents[1] / "skills"

# 调度子领域（含未细分）→ 技能目录。以后按领域拆分时在这里加映射。
_DISPATCH_DOMAINS = (
    "任务流",
    "任务分配",
    "路径规划",
    "通信和车端适配",
    "车端执行",
    "地图",
    "充电休息跨层",
    "设备",
    "库位与载具",
    "页面",
    "仿真",
    "运维",
    "未细分",
)
_DOMAIN_SKILL = {name: "usp-dispatch-troubleshooting" for name in _DISPATCH_DOMAINS}


def load_playbook(domain: str) -> str:
    """按领域名加载排查流程正文；没有对应技能返回空串。"""
    skill = _DOMAIN_SKILL.get((domain or "").strip())
    if not skill:
        return ""
    return read_skill(skill)


@lru_cache(maxsize=8)
def read_skill(name: str) -> str:
    """读取可选的技能正文。"""
    path = _SKILLS_ROOT / name / "SKILL.md"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
    # 去掉 front matter，只把正文交给模型
    if text.startswith("---"):
        parts = text.split("---", 2)
        text = parts[2] if len(parts) == 3 else ""
    return text.strip()
