"""admin 权限自动播种（启动时空库 / 缺权限自动补齐）。

背景：权限体系已从「admin 硬编码直通」改为「role_permissions 显式绑定」，
admin 角色不再天然拥有所有权限，必须通过 permissions 表 + role_permissions 表
显式绑定才能操作。全新数据库 / 测试环境 / 线上新部署时，后端启动自动把缺失的
权限编码播进去、绑定到 admin 相关角色，管理员无需手工执行 SQL。

幂等：permission.id / permission.code 唯一，role_permissions 用
insert ... on conflict (role_id, permission_id) do nothing（MySQL 用 insert
ignore），重复启动 / 已有绑定的库原样跳过，不改、不删、不覆盖。
"""
import logging

from sqlalchemy import text

from app.core.db import SessionLocal
from app.models.identity import Permission, Role, role_permissions

logger = logging.getLogger(__name__)


# ── 权威权限字典（id → 完整字段） ─────────────────────────────────────────────
# 这是全项目唯一的权限编码定义点。新增权限：在这里追加一条 + 在使用点引用
# 字符串常量；删除权限：在这里删掉即可。id 必须唯一、稳定（不随描述改动而变），
# 否则 role_permissions 里的绑定会断裂。

PERMISSION_SEEDS = [
    Permission(
        id='perm_backend_tasks_delete',
        code='backend:tasks:delete',
        name='工单硬删除',
        resource_type='backend',
        action='delete',
        description='有权限的用户可直接从数据库硬删除工单（含评论等关联数据）；无此权限的处理人/提单人仅能软删除（关单）',
        enabled='true',
    ),
    Permission(
        id='perm_backend_archive_report_write',
        code='backend:archive-report:write',
        name='知识沉淀报告管理',
        resource_type='backend',
        action='write',
        description='有权限的用户可编辑/提交/审核知识沉淀报告草稿',
        enabled='true',
    ),
    Permission(
        id='perm_backend_knowledge_challenge_manage',
        code='backend:knowledge-challenge:manage',
        name='高价值问题专区管理',
        resource_type='backend',
        action='operate',
        description='有权限的用户可管理高价值问题专区（设置截止时间、发布、审核答案等）',
        enabled='true',
    ),
    Permission(
        id='perm_backend_knowledge_review_operate',
        code='backend:knowledge-review:operate',
        name='知识榜审核',
        resource_type='backend',
        action='operate',
        description='有权限的用户可作为知识综合榜的备选审核人（无需显式配置 reviewer 字段）',
        enabled='true',
    ),
    Permission(
        id='perm_backend_options_approve',
        code='backend:options:approve',
        name='审核工单默认处理人',
        resource_type='backend',
        action='operate',
        description='公司/部门/项目等主数据录入审核工单的默认指派权限，拥有此权限的第一个活跃用户将被指派为处理人',
        enabled='true',
    ),
]

# 绑定目标角色名（两套环境：简体中文 + 英文/后台默认）
ADMIN_ROLE_NAMES = ('超级管理员', 'admin', '管理员', 'Administrator')


def ensure_admin_permissions() -> None:
    """启动时补齐 permissions 表 + role_permissions 绑定，幂等可重跑。

    只做 INSERT，不 UPDATE / DELETE，管理员在 UI 里改过 enabled / description
    的记录保持不动。失败（比如表结构未 ready）不阻塞后端启动。
    """
    db = SessionLocal()
    try:
        # ── 1. 播 permissions 记录 ──
        # 用 native INSERT IGNORE（MySQL）保证幂等，ORM 层先查后插反而多一次 round-trip
        perm_ids = [p.id for p in PERMISSION_SEEDS]
        existing_ids = {r[0] for r in db.query(Permission.id).filter(Permission.id.in_(perm_ids)).all()}
        new_perms = [p for p in PERMISSION_SEEDS if p.id not in existing_ids]
        if new_perms:
            try:
                db.execute(
                    text(
                        "INSERT IGNORE INTO permissions "
                        "(id, code, name, resource_type, action, description, enabled) "
                        "VALUES (:id, :code, :name, :resource_type, :action, :description, :enabled)"
                    ),
                    [
                        {
                            'id': p.id,
                            'code': p.code,
                            'name': p.name,
                            'resource_type': p.resource_type,
                            'action': p.action,
                            'description': p.description,
                            'enabled': p.enabled,
                        }
                        for p in new_perms
                    ],
                )
            except Exception:  # 某些环境表结构列顺序不同，退回 ORM merge 兜底
                for p in new_perms:
                    db.merge(p)

        # ── 2. 绑定到 admin 角色 ──
        admin_roles = db.query(Role).filter(Role.name.in_(ADMIN_ROLE_NAMES)).all()
        if not admin_roles:
            logger.warning(
                '[admin权限] 未找到名为 %s 的角色，跳过绑定（可能是全新数据库还没建角色）',
                ADMIN_ROLE_NAMES,
            )
            db.commit()
            return

        role_ids = {r.id for r in admin_roles}
        missing_bindings = []
        for role_id in role_ids:
            already = {
                r[0] for r in db.query(role_permissions.c.permission_id)
                .filter(role_permissions.c.role_id == role_id)
                .filter(role_permissions.c.permission_id.in_(perm_ids))
                .all()
            }
            for perm in PERMISSION_SEEDS:
                if perm.id not in already:
                    missing_bindings.append({
                        'id': f'rp_admin_new_perm_{perm.id}',
                        'role_id': role_id,
                        'permission_id': perm.id,
                    })

        if missing_bindings:
            db.execute(
                text(
                    "INSERT IGNORE INTO role_permissions (id, role_id, permission_id) "
                    "VALUES (:id, :role_id, :permission_id)"
                ),
                missing_bindings,
            )

        db.commit()
        n_perm = len(new_perms)
        n_bind = len(missing_bindings)
        if n_perm or n_bind:
            logger.info(
                '[admin权限] 补齐完成：+%d 个权限编码，+%d 条角色绑定（admin 角色: %s）',
                n_perm, n_bind, [r.name for r in admin_roles],
            )
        else:
            logger.debug('[admin权限] 权限编码与 admin 绑定均已存在，跳过')

    except Exception as e:  # noqa: BLE001 — 启动钩子不能因种子失败而挂
        db.rollback()
        logger.warning('[admin权限] 自动播种失败（不影响启动）: %s', e, exc_info=True)
    finally:
        db.close()
