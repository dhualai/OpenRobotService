"""领域排查流程（SKILL）加载。

领域流程按领域加载，标为「指南」的章节独立供讨论区选用。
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


@lru_cache(maxsize=1)
def _guides():
    """仅索引随服务发布的只读指南。模型只选择编号，不提供文件路径。"""
    sections = {}
    for skill in ("usp-algorithm-forensics", "usp-dispatch-troubleshooting"):
        for section in ("\n" + read_skill(skill)).split("\n## ")[1:]:
            title, _, body = section.partition("\n")
            if title.startswith("指南｜") and body.strip():
                sections[len(sections) + 1] = (title[3:], body.strip())
    return sections


def guide_index() -> str:
    return "；".join(f"{i} {title}" for i, (title, _) in _guides().items())


def guidance(route: dict | None) -> str:
    if route and (route.get("platform") or route.get("intent") in ("pure_chat", "workflow", "project_role")):
        return ""
    sections = _guides()
    # 无显式提问或路由不可用时，由已有规划器根据讨论挑选适用方法。
    fallback = not route or (route.get("intent") == "howto" and "guides" not in route)
    ids = list(sections) if fallback else route.get("guides", [])
    if not isinstance(ids, list):
        return ""
    selected = dict.fromkeys(i for i in ids if type(i) is int and i in sections)
    if not selected:
        return ""
    return ("\n【USP 排查方法，非现场证据】仅在适用时参考。问方法时直接说明怎么查、如何解读，"
            "无需连接现场或等待智库命中。不要声称做过未经工具证实的操作。\n"
            + "\n".join(f"{sections[i][0]}\n{sections[i][1]}" for i in list(selected)[:4 if fallback else 2]) + "\n")
