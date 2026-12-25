"""admin 权限自动播种（启动时空库 / 缺角色 / 缺权限 / 缺绑定自动补齐）。

完整链路（幂等，重复启动零副作用）：
  0. 确保 roles 表存在 name='admin', role_type='system' 的角色（id=role_admin，稳定）
  1. 确保 permissions 表包含 PERMISSION_SEEDS 全量编码（INSERT IGNORE）
  2. 确保 role_permissions 把全量权限绑到 admin 角色（INSERT IGNORE）
  3. 确保 user_project_roles 里 user_admin 绑了 admin 角色（project_id=NULL = 全局角色）

背景：admin 已从「permissions 硬塞 'admin' 通配」改为「role_permissions 显式绑定 +
user_project_roles 关联用户」。全新库 / 测试环境 / 老库都能自动闭环，管理员无需
手工执行 SQL。

PERMISSION_SEEDS 来源：扫描 backend/app/**/*.py require_permission /
has_permission_code 引用的 backend 权限编码。
"""
import logging

from sqlalchemy import text

from app.core.db import SessionLocal
from app.models.identity import Permission, Role, UserDB, role_permissions, user_project_roles

logger = logging.getLogger(__name__)


# ── 权威权限字典（全量，后端启动时自动播 permissions + 绑到 admin 角色） ────────
# 这是全项目唯一的权限编码定义点。id 稳定唯一（perm_冒号换下划线），不随描述改动而变。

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
    Permission(id='perm_backend_project_delete',
               code='backend:project:delete', name='项目硬删除',
               resource_type='backend', action='delete', enabled='true',
               description='永久删除项目（级联清理 user_project_roles 等关联数据；不可恢复）'),

    # ── 工单 ──
    Permission(id='perm_backend_tasks_operate',
               code='backend:tasks:operate', name='工单管理操作',
               resource_type='backend', action='operate', enabled='true',
               description='管理员级工单操作：跳过身份校验改 metadata_info、指派、修改参与人等'),
    Permission(id='perm_backend_tasks_delete',
               code='backend:tasks:delete', name='工单硬删除',
               resource_type='backend', action='delete', enabled='true',
               description='硬删除工单（含评论、附件、参与人等关联数据）；无此权限仅能软删除（关单）'),
    Permission(id='perm_backend_tasks_convert_bug_fix',
               code='backend:tasks:convert-bug-fix', name='BUG转基线缺陷',
               resource_type='backend', action='operate', enabled='true',
               description='将 BUG 工单升级为基线缺陷（FIX），自动重置步骤进入修复进度流程'),
    Permission(id='perm_backend_tasks_convert_feature_requirement',
               code='backend:tasks:convert-feature-requirement', name='功能需求转需求单',
               resource_type='backend', action='operate', enabled='true',
               description='将功能需求工单升级为需求单（REQUIREMENT），自动重置步骤进入需求进度流程'),
    Permission(id='perm_backend_tasks_relation',
               code='backend:tasks:relation', name='工单关联操作',
               resource_type='backend', action='operate', enabled='true',
               description='创建 / 删除工单关联（前置、子任务、重复等关系）；创建子任务也复用此权限'),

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

    # ── 用户组织归属（公司/部门）──
    Permission(id='perm_backend_user_org_write',
               code='backend:user:org:write', name='用户组织归属·写',
               resource_type='backend', action='write', enabled='true',
               description='修改用户的所属公司和部门；若修改的是部门管理员（job_level≥2），自动级联更新其所有下属用户'),
]

# admin 角色固定 id（与 init_users_db 里 admin 用户 id=user_admin 对称，稳定可依赖）
ADMIN_ROLE_ID = 'role_admin'
ADMIN_ROLE_NAME = 'admin'
ADMIN_ROLE_TYPE = 'system'  # 系统角色（跨项目），与 Role.role_type='project'（项目角色）区分
DEFAULT_ADMIN_USER_ID = 'user_admin'  # init_users_db 里硬编码的默认 admin 用户 id

# 项目对接人角色固定 id（e5f8d2a9c1b3 引入 project_contact 字段时漏了播种此角色，
# 导致 user_project_roles 直接写入 role_id='project_contact' 触发 1452 外键失败）。
# 这里用稳定 id + 中文角色名「项目对接人」落库，业务侧统一用 get_role_id_by_name 查 id。
PROJECT_CONTACT_ROLE_ID = 'role_project_contact'
PROJECT_CONTACT_ROLE_NAME = '项目对接人'
PROJECT_CONTACT_ROLE_TYPE = 'project'


def ensure_admin_permissions() -> None:
    """启动时完整闭环：admin 角色 → 全量权限 → user_admin 绑角色。

    每步 INSERT IGNORE 幂等。失败 try/except 包裹不阻塞后端启动。
    """
    db = SessionLocal()
    try:
        # ── 0. 确保 admin 角色存在 ──
        admin_role = db.query(Role).filter(Role.name == ADMIN_ROLE_NAME).first()
        if not admin_role:
            admin_role = Role(id=ADMIN_ROLE_ID, name=ADMIN_ROLE_NAME, role_type=ADMIN_ROLE_TYPE)
            db.add(admin_role)
            db.flush()
            logger.info('[admin权限] 创建系统角色 admin (id=%s)', ADMIN_ROLE_ID)
        elif admin_role.id != ADMIN_ROLE_ID:
            # 老库已有 admin 角色但 id 不固定，我们用它的 id 即可（不强制改 id）
            logger.debug('[admin权限] admin 角色已存在 (id=%s)', admin_role.id)

        admin_role_id = admin_role.id

        # ── 0.5. 确保「项目对接人」项目角色存在（业务侧按 get_role_id_by_name('项目对接人') 查 id）──
        # 历史 bug：e5f8d2a9c1b3 只给 project 表加了字段，没在 roles 表播种此角色，
        # 业务代码曾把 'project_contact' 当 role_id 直接写 user_project_roles → 1452 外键失败。
        # 与 admin 角色同款处理：直接 add 随主流程统一 commit；并发 name 唯一冲突时
        # 落到外层 except 统一 rollback + warning，不阻塞后端启动。
        if not db.query(Role).filter(Role.name == PROJECT_CONTACT_ROLE_NAME).first():
            db.add(Role(
                id=PROJECT_CONTACT_ROLE_ID,
                name=PROJECT_CONTACT_ROLE_NAME,
                role_type=PROJECT_CONTACT_ROLE_TYPE,
            ))
            logger.info('[admin权限] 创建项目角色 项目对接人 (id=%s)', PROJECT_CONTACT_ROLE_ID)

        # ── 1. 播 permissions 记录（幂等：INSERT IGNORE）──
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
                    [{
                        'id': p.id, 'code': p.code, 'name': p.name,
                        'resource_type': p.resource_type, 'action': p.action,
                        'description': p.description, 'enabled': p.enabled,
                    } for p in new_perms],
                )
            except Exception:  # 表结构列顺序不同 → 退 ORM merge
                for p in new_perms:
                    db.merge(p)

        # ── 2. 把全量权限绑到 admin 角色 ──
        already = {
            r[0] for r in db.query(role_permissions.c.permission_id)
            .filter(role_permissions.c.role_id == admin_role_id)
            .filter(role_permissions.c.permission_id.in_(perm_ids))
            .all()
        }
        missing_bindings = [
            {'id': f'rp_admin_{perm.id}', 'role_id': admin_role_id, 'permission_id': perm.id}
            for perm in PERMISSION_SEEDS if perm.id not in already
        ]
        if missing_bindings:
            db.execute(
                text(
                    "INSERT IGNORE INTO role_permissions (id, role_id, permission_id) "
                    "VALUES (:id, :role_id, :permission_id)"
                ),
                missing_bindings,
            )

        # ── 3. user_admin 绑定 admin 系统角色（project_id=NULL 表示全局）──
        admin_user = db.query(UserDB).filter(UserDB.id == DEFAULT_ADMIN_USER_ID).first()
        if admin_user:
            existing_upa = db.execute(
                text(
                    "SELECT 1 FROM user_project_roles "
                    "WHERE user_id = :uid AND role_id = :rid AND project_id IS NULL"
                ),
                {'uid': DEFAULT_ADMIN_USER_ID, 'rid': admin_role_id},
            ).first()
            if not existing_upa:
                db.execute(
                    text(
                        "INSERT IGNORE INTO user_project_roles (id, user_id, project_id, role_id) "
                        "VALUES (:id, :user_id, NULL, :role_id)"
                    ),
                    [{'id': 'upr_admin_system', 'user_id': DEFAULT_ADMIN_USER_ID, 'role_id': admin_role_id}],
                )
                logger.info('[admin权限] user_admin 绑定 admin 系统角色')
        else:
            logger.warning(
                '[admin权限] user_admin 不存在，跳过角色绑定（init_users_db 可能没跑过'
                ' 或 ADMIN_PASSWORD 未配置）'
            )

        db.commit()

        n_perm = len(new_perms)
        n_bind = len(missing_bindings)
        if n_perm or n_bind or admin_user is None:
            logger.info(
                '[admin权限] 补齐完成：角色=%s, +%d 权限编码, +%d 角色绑定, user_admin=%s',
                admin_role_id, n_perm, n_bind,
                '已绑定' if admin_user else '不存在（见 warning）',
            )

    except Exception as e:  # noqa: BLE001 — 启动钩子不能因种子失败而挂
        db.rollback()
        logger.warning('[admin权限] 自动播种失败（不影响启动）: %s', e, exc_info=True)
    finally:
        db.close()
