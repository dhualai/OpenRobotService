"""项目工单默认相关参与人。

口径（2026-12-15）：与项目关联的工单（tasks.project_id 非空）自动把张会丽
（微信账号 wechat_oD5oY3dkpT）加入 task_participants，让她能在「系统任务 → 与我相关」
查看项目工单；**只加参与关系，不发送任何工单通知**。

排除：摇人吧服务号（Leo_test）和 USP产品（000）——它们不是项目工单。
"""
from __future__ import annotations

import os

DEFAULT_PROJECT_PARTICIPANTS = tuple(
    name.strip()
    for name in os.getenv("PROJECT_DEFAULT_PARTICIPANTS", "wechat_oD5oY3dkpT").split(",")
    if name.strip()
)
EXCLUDED_PROJECT_IDS = {
    pid.strip()
    for pid in os.getenv("PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_IDS", "Leo_test,000").split(",")
    if pid.strip()
}
EXCLUDED_PROJECT_NAMES = {
    name.strip()
    for name in os.getenv(
        "PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_NAMES", "摇人吧服务号,摇人吧服务号提单,USP产品"
    ).split(",")
    if name.strip()
}


def project_default_participants(project_id: str | None, project_name: str | None = "") -> list[str]:
    """返回某工单应默认加入的相关参与人 username 列表。

    - project_id 为空：不是项目工单，返回空
    - 命中排除项目（ID 或名称）：返回空
    """
    pid = str(project_id or "").strip()
    if not pid or pid in EXCLUDED_PROJECT_IDS:
        return []
    name = str(project_name or "").strip()
    if name and name in EXCLUDED_PROJECT_NAMES:
        return []
    return list(DEFAULT_PROJECT_PARTICIPANTS)
