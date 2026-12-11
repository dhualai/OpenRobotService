"""admin 权限自动播种（启动时空库 / 缺权限自动补齐）。

背景：权限体系已从「admin 硬编码直通」改为「role_permissions 显式绑定」，
admin 角色不再天然拥有所有权限，必须通过 permissions 表 + role_permissions 表
显式绑定才能操作。全新数据库 / 测试环境 / 线上新部署时，后端启动自动把缺失的
权限编码播进去、绑定到 admin 相关角色，管理员无需手工执行 SQL。

权威来源：PERMISSION_SEEDS 字典 = 全系统业务代码里 require_permission /
has_permission_code 引用的权限编码合集。用 Grep 扫 backend/app/**/*.py 可核对：
  Select-String -Pattern 'backend:[a-z\-]+:[a-z\-]+(?::[a-z\-]+)?' ...

幂等：permission.id / permission.code 唯一，role_permissions 用 INSERT IGNORE
（MySQL）保证，重复启动 / 已有绑定的库原样跳过，不改、不删、不覆盖。
"""
import logging

from sqlalchemy import text

from app.core.db import SessionLocal
from app.models.identity import Permission, Role, role_permissions

logger = logging.getLogger(__name__)


# ── 权威权限字典 ─────────────────────────────────────────────────────────────
# 全项目唯一的权限编码定义点。新增权限：在这里追加一条 + 在使用点引用字符串常量；
# 删除权限：在这里删掉即可。id 必须唯一、稳定（不随描述改动而变），否则 role_permissions
# 里的绑定会断裂。description 允许空串，name 建议有中文（UI 展示用）。

PERMISSION_SEEDS = [
    # ── 用户管理 ──
    Permission(id='perm_backend_user_base_read',
               code='backend:user:base:read', name='用户基础信息·读',
               resource_type='backend', action='read', enabled='true',
               description='查看用户列表、基本信息（不含敏感字段）'),
    Permission(id='perm_backend_user_base_write',
               code='backend:user:base:write', name='用户基础信息·写',
               resource_type='backend', action='write', enabled='true',
               description='新增 / 修改用户基础信息（含重置密码、启用停用状态）'),
    Permission(id='perm_backend_user_base_delete',
               code='backend:user:base:delete', name='用户基础信息·删',
               resource_type='backend', action='delete', enabled='true',
               description='硬删除用户账号（级联删除关联数据）'),
    Permission(id='perm_backend_user_role_project_write',
               code='backend:user:role_project:write', name='用户项目角色·写',
               resource_type='backend', action='write', enabled='true',
               description='分配 / 修改用户在各项目中的角色（user_project_roles）'),

    # ── 角色管理 ──
    Permission(id='perm_backend_role_base_read',
               code='backend:role:base:read', name='角色基础·读',
               resource_type='backend', action='read', enabled='true',
               description='查看角色列表与基本信息'),
    Permission(id='perm_backend_role_base_write',
               code='backend:role:base:write', name='角色基础·写',
               resource_type='backend', action='write', enabled='true',
               description='新增 / 修改角色本身（name、role_type）'),
    Permission(id='perm_backend_role_base_delete',
               code='backend:role:base:delete', name='角色基础·删',
               resource_type='backend', action='delete', enabled='true',
               description='删除角色（级联清除 role_permissions）'),
    Permission(id='perm_backend_role_permission_write',
               code='backend:role:permission:write', name='角色权限分配·写',
               resource_type='backend', action='write', enabled='true',
               description='为角色绑定 / 解绑权限编码（role_permissions 增删）'),

    # ── 权限管理 ──
    Permission(id='perm_backend_permission_base_read',
               code='backend:permission:base:read', name='权限编码·读',
               resource_type='backend', action='read', enabled='true',
               description='查看权限编码列表'),
    Permission(id='perm_backend_permission_base_write',
               code='backend:permission:base:write', name='权限编码·写',
               resource_type='backend', action='write', enabled='true',
               description='新增 / 修改权限编码（name、description、enabled）'),
    Permission(id='perm_backend_permission_base_delete',
               code='backend:permission:base:delete', name='权限编码·删',
               resource_type='backend', action='delete', enabled='true',
               description='删除权限编码（需先解除所有 role_permissions 绑定）'),

    # ── 项目级入口权限 ──
    Permission(id='perm_backend_project_all',
               code='backend:project:all', name='全局项目入口',
               resource_type='backend', action='all', enabled='true',
               description='绕过项目隔离，访问所有项目的管理功能（看板、日报、风险）'),
    Permission(id='perm_backend_project_license_export',
               code='backend:project:license:export', name='授权导出',
               resource_type='backend', action='export', enabled='true',
               description='导出项目授权 / License 明细'),
    Permission(id='perm_backend_project_user_export',
               code='backend:project:user:export', name='用户导出',
               resource_type='backend', action='export', enabled='true',
               description='导出项目用户花名册'),
    Permission(id='perm_backend_project_license_apply',
               code='backend:project:license:apply', name='授权申请',
               resource_type='backend', action='apply', enabled='true',
               description='发起项目新增 / 续签 License 申请'),

    # ── 工单 ──
    Permission(id='perm_backend_tasks_operate',
               code='backend:tasks:operate', name='工单管理操作',
               resource_type='backend', action='operate', enabled='true',
               description='管理员级工单操作：跳过身份校验改 metadata_info、指派、修改参与人等'),
    Permission(id='perm_backend_tasks_delete',
               code='backend:tasks:delete', name='工单硬删除',
               resource_type='backend', action='delete', enabled='true',
               description='硬删除工单（含评论、附件、参与人等关联数据）；无此权限仅能软删除（关单）'),

    # ── 知识沉淀 / 高价值问题 / 知识榜 ──
    Permission(id='perm_backend_archive_report_write',
               code='backend:archive-report:write', name='知识沉淀报告·管理',
               resource_type='backend', action='write', enabled='true',
               description='编辑 / 提交 / 审核知识沉淀报告草稿'),
    Permission(id='perm_backend_knowledge_challenge_manage',
               code='backend:knowledge-challenge:manage', name='高价值问题专区·管理',
               resource_type='backend', action='operate', enabled='true',
               description='管理高价值问题专区：设置截止时间、发布、审核答案'),
    Permission(id='perm_backend_knowledge_review_operate',
               code='backend:knowledge-review:operate', name='知识榜·审核',
               resource_type='backend', action='operate', enabled='true',
               description='知识综合榜备选审核人角色（无需显式配置 reviewer 字段）'),

    # ── 主数据 / 审核 ──
    Permission(id='perm_backend_options_approve',
               code='backend:options:approve', name='主数据审核',
               resource_type='backend', action='operate', enabled='true',
               description='公司 / 部门 / 项目等主数据录入审核工单的默认指派权限'),
    Permission(id='perm_backend_module_tree_write',
               code='backend:module-tree:write', name='责任双树·直改',
               resource_type='backend', action='write', enabled='true',
               description='免审批直改责任双树结构（module_tree_edit_service）'),

    # ── 对象存储 / 资源管理 ──
    Permission(id='perm_backend_resource_base_read',
               code='backend:resource:base:read', name='资源·读',
               resource_type='backend', action='read', enabled='true',
               description='浏览资源目录与文件元数据'),
    Permission(id='perm_backend_resource_base_download',
               code='backend:resource:base:download', name='资源·下载',
               resource_type='backend', action='download', enabled='true',
               description='下载资源文件（含 MinIO）'),
    Permission(id='perm_backend_resource_base_write',
               code='backend:resource:base:write', name='资源·写',
               resource_type='backend', action='write', enabled='true',
               description='上传 / 新建目录 / 重命名资源'),
    Permission(id='perm_backend_resource_base_delete',
               code='backend:resource:base:delete', name='资源·删',
               resource_type='backend', action='delete', enabled='true',
               description='删除资源文件或空目录'),
    Permission(id='perm_backend_resource_base_sync',
               code='backend:resource:base:sync', name='资源·同步',
               resource_type='backend', action='sync', enabled='true',
               description='触发资源目录与 MinIO 的双向同步'),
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
