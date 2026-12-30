"""USP 版本成员 → 工单业务角色参与人 的桥接模块。

功能：
1. USP 角色（负责人/产品经理/研发/测试） ↔ 工单角色（产品经理/开发/测试） 的映射
2. 从 UspVersionMember 表中查询指定工单类型（requirement / fix）的默认参与人
3. 返回 { 工单角色名: [username...] } 结构，可直接写入 task_participant_roles

查询逻辑：
- 指定 usp_version → 用那个版本的配置
- 未指定 usp_version → 取 USP 产品的 current_version_id 对应版本
- 版本存在 default_for=[task_type] 标记的成员才会被拉取
- 角色已从 USP 角色映射到工单角色
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.core.usp_access import resolve_usp_organization, usp_member_filter
from app.models.identity import UserDB
from app.models.usp_version import UspVersion, UspVersionMember

logger = logging.getLogger(__name__)

# ── 工单默认业务角色（与 ticket.py 中的 DEFAULT_PARTICIPANT_ROLES 保持一致） ──
DEFAULT_PARTICIPANT_ROLES = ['产品经理', '开发', '测试', '关注']

# ── USP 角色 → 工单角色 的映射 ──
# 负责人 → 产品经理（把领导/负责人映射到工单的产品经理角色）
# 产品经理 → 产品经理
# 研发 → 开发（统一命名）
# 测试 → 测试
USP_ROLE_TO_TASK_ROLES: Dict[str, List[str]] = {
    "负责人": ["产品经理"],
    "产品经理": ["产品经理"],
    "研发": ["开发"],
    "前端": ["开发"],
    "后端": ["开发"],
    "算法": ["开发"],
    "数据": ["开发"],
    "测试": ["测试"],
}

# 反向映射：工单角色 → 可以由哪些 USP 角色提供（用于前端过滤显示）
TASK_ROLE_FROM_USP_ROLES: Dict[str, List[str]] = {
    "产品经理": ["负责人", "产品经理"],
    "开发": ["研发", "前端", "后端", "算法", "数据"],
    "测试": ["测试"],
}

# 支持 default_for 标记的工单类型
SUPPORTED_TASK_TYPES = frozenset({"requirement", "fix"})


def get_current_usp_version_id(db: Session) -> Optional[str]:
    """取 USP 产品当前版本 ID。

    复用 usp_version_schedule 的 version_listing 计算结果：
    current_version_id 是基于排期表动态推导的，不是持久化字段。
    """
    try:
        from app.modules.admin.services import usp_version_schedule
        result = usp_version_schedule.version_listing(db, usp_version_schedule.utcnow())
        return result.get("current_version_id")
    except Exception:
        logger.exception("get_current_usp_version_id: schedule 查询失败，fallback 到最新行")
        try:
            row = db.execute(
                select(UspVersion)
                .order_by(UspVersion.version_id.desc())
                .limit(1)
            ).scalar_one_or_none()
            return row.version_id if row else None
        except Exception:
            logger.exception("get_current_usp_version_id: fallback 也失败")
            return None


def fetch_default_participants(
    db: Session,
    task_type: str,
    usp_version_id: Optional[str] = None,
) -> Dict[str, List[str]]:
    """查询指定工单类型的 USP 默认参与人（角色已映射到工单角色）。

    参数：
        db: 同步 Session
        task_type: 'requirement' 或 'fix'
        usp_version_id: USP 版本号；None 时自动取 current_version_id

    返回：
        { 工单角色名: [username...] } 结构；无匹配时返回 {默认角色: []}
    """
    normalized_type = str(task_type or "").strip().lower()
    if normalized_type not in SUPPORTED_TASK_TYPES:
        return {role: [] for role in DEFAULT_PARTICIPANT_ROLES}

    version_id = usp_version_id or get_current_usp_version_id(db)
    if not version_id:
        logger.info("fetch_default_participants: 无可用 USP 版本 (task_type=%s)", normalized_type)
        return {role: [] for role in DEFAULT_PARTICIPANT_ROLES}

    # 1. 查 UspVersionMember 中 default_for 包含该 task_type 的成员
    #    JSON 字段的 contains 查询在 MySQL 上可用；为兼容 SQLite fallback 到 Python 过滤
    all_members = db.execute(
        select(UspVersionMember)
        .where(UspVersionMember.version_id == version_id)
    ).scalars().all()

    matched_members = [
        m for m in all_members
        if isinstance(m.default_for, list) and normalized_type in m.default_for
    ]

    if not matched_members:
        logger.info(
            "fetch_default_participants: 版本 %s 无 default_for 命中 task_type=%s",
            version_id, normalized_type,
        )
        return {role: [] for role in DEFAULT_PARTICIPANT_ROLES}

    # 2. 收集 user_id → 查 UserDB 获取 username
    user_ids = list({m.user_id for m in matched_members})
    if not user_ids:
        return {role: [] for role in DEFAULT_PARTICIPANT_ROLES}

    user_rows = db.execute(
        select(UserDB.id, UserDB.username)
        .where(UserDB.id.in_(user_ids), usp_member_filter(resolve_usp_organization(db)))
    ).all()
    user_id_to_username = {row.id: row.username for row in user_rows if row.username}

    # 3. 角色映射并组装
    result: Dict[str, List[str]] = {role: [] for role in DEFAULT_PARTICIPANT_ROLES}
    for member in matched_members:
        usernames = user_id_to_username.get(member.user_id)
        if not usernames:
            continue
        task_roles = USP_ROLE_TO_TASK_ROLES.get(member.role, [])
        for task_role in task_roles:
            if task_role not in result:
                result[task_role] = []
            if usernames not in result[task_role]:
                result[task_role].append(usernames)

    # 日志
    summary = ", ".join(f"{r}={len(v)}" for r, v in result.items() if v)
    logger.info(
        "fetch_default_participants: version=%s type=%s → %s",
        version_id, normalized_type, summary or "无匹配",
    )

    return result


def fetch_default_participants_standalone(
    task_type: str,
    usp_version_id: Optional[str] = None,
) -> Dict[str, List[str]]:
    """便捷入口：内部自开同步 Session，线程安全。

    供 async 调用方通过 run_in_threadpool 使用。
    """
    db = SessionLocal()
    try:
        return fetch_default_participants(db, task_type, usp_version_id)
    finally:
        db.close()
