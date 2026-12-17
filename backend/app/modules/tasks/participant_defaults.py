"""项目工单默认相关参与人。

口径（2026-12-15）：与项目关联的工单（tasks.project_id 非空）自动把张会丽
（微信账号 wechat_oD5oY3dkpT）加入 task_participants，让她能在「系统任务 → 与我相关」
查看项目工单；**只加参与关系，不发送任何工单通知**。

排除：摇人吧服务号（Leo_test）和 USP产品（000）——它们不是项目工单。
"""
from __future__ import annotations

import os
import re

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
# 目的：只把与 USP 功能问题相关的项目工单给测试看，用于补测试用例。
# 对她有用的只有问题类工单（PROBLEM/BUG/FIX）；需求/版本类不是已实现功能的缺陷，
# SUPPORT（支持/咨询/信息补充等）与 OTHER 也不是功能问题；
# 项目评估、评审、跟进、周会等非功能问题按标题再筛一次。
EXCLUDED_TASK_TYPES = {
    value.strip().upper()
    for value in os.getenv(
        "PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_TASK_TYPES",
        "FEATURE,REQUIREMENT,RELEASE,SUPPORT,OTHER",
    ).split(",")
    if value.strip()
}
DEFAULT_EXCLUDED_TITLE_REGEX = (
    r"项目评估|项目评审|项目信息|信息补充|项目人员|项目跟进|问题跟进|"
    r"项目问题.*跟进|项目客户问题答复|项目问题讨论|项目会议|周会|项目申请|"
    r"申请加入项目|申请新建项目|加入项目|新建项目|需求变更可行性评估"
)
EXCLUDED_TITLE_PATTERN = re.compile(
    os.getenv(
        "PROJECT_DEFAULT_PARTICIPANT_EXCLUDE_TITLE_REGEX",
        DEFAULT_EXCLUDED_TITLE_REGEX,
    ),
    re.IGNORECASE,
)


def project_default_participants(
    project_id: str | None,
    project_name: str | None = "",
    task_type: str | None = "",
    title: str | None = "",
) -> list[str]:
    """返回某工单应默认加入的相关参与人 username 列表。

    - project_id 为空：不是项目工单，返回空
    - 命中排除项目（ID 或名称）：返回空
    - 工单类型不是问题类（需求/版本/支持/其他）：返回空
    - 标题命中项目评估/评审/跟进/周会等非功能问题：返回空
    """
    pid = str(project_id or "").strip()
    if not pid or pid in EXCLUDED_PROJECT_IDS:
        return []
    name = str(project_name or "").strip()
    if name and name in EXCLUDED_PROJECT_NAMES:
        return []
    type_value = getattr(task_type, "value", task_type)
    if type_value and str(type_value).strip().upper() in EXCLUDED_TASK_TYPES:
        return []
    if title and EXCLUDED_TITLE_PATTERN.search(str(title)):
        return []
    return list(DEFAULT_PROJECT_PARTICIPANTS)
