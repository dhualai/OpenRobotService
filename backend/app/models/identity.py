"""身份与 RBAC 底座 ORM 模型。

原定义于 `app/core/database.py`，现迁入此处作为唯一定义点（MIGRATION.md 阶段 1）。
`core/database.py` 改为从本模块再导出，`from app.core.database import Project` 等旧路径保持可用。

含 4 张实体表 + 2 张关联表：
- users / roles / permissions / projects
- role_permissions / user_project_roles
"""
from sqlalchemy import Boolean, Column, String, Text, ForeignKey, Table, Integer, DateTime
from sqlalchemy.dialects.mysql import TINYINT
from sqlalchemy import JSON

from app.models.base import Base


role_permissions = Table(
    'role_permissions',
    Base.metadata,
    Column('id', String(255), primary_key=True),
    Column('role_id', String(64), ForeignKey('roles.id')),
    Column('permission_id', String(64), ForeignKey('permissions.id'))
)

user_project_roles = Table(
    'user_project_roles',
    Base.metadata,
    Column('id', String(255), primary_key=True),
    Column('user_id', String(64), ForeignKey('users.id')),
    Column('project_id', String(64), ForeignKey('project.id'), nullable=True),
    Column('role_id', String(64), ForeignKey('roles.id')),
    Column('report_to_id', String(64), ForeignKey('users.id'), nullable=True)
)


class Role(Base):
    __tablename__ = "roles"
    id = Column(String(64), primary_key=True)
    name = Column(String(128), unique=True, nullable=False)
    role_type = Column(String(20), nullable=False, server_default='project', comment="角色类型：system=系统角色，project=项目角色")


class Permission(Base):
    __tablename__ = "permissions"
    id = Column(String(64), primary_key=True)
    code = Column(String(255), unique=True, nullable=False)
    name = Column(String(128), nullable=False)
    description = Column(Text, nullable=True)
    resource_type = Column(String(64), nullable=False)
    action = Column(String(64), nullable=False)
    enabled = Column(String(8), default="true", nullable=False)


class UserDB(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True)
    username = Column(String(64), unique=True, nullable=False)
    password_hash = Column(String(255), nullable=False)
    name = Column(String(128), nullable=True)
    status = Column(String(32), default="inactive", nullable=False)
    usp_product_visible = Column(Boolean, nullable=True)
    external_credentials = Column(Text, nullable=True)
    avatar_resource_id = Column(Integer, nullable=True)

    # === 派单人信息（与 AI Assigner 共享）===
    # 旧列（存名称字符串，废弃过渡期保留，迁移完成后删除）
    company = Column(String(128), nullable=True, comment="公司名称（废弃，改用 company_id）")
    department = Column(String(128), nullable=True, comment="部门/团队名称（废弃，改用 department_id）")
    # 新列（外键关联主数据表）
    company_id = Column(String(64), ForeignKey('companies.id'), nullable=True, index=True, comment="公司ID")
    department_id = Column(String(64), ForeignKey('departments.id'), nullable=True, index=True, comment="部门ID")
    responsibility_modules = Column(JSON, nullable=True, comment='责任模块（单责任树兼容字段）三层结构 {产品: {界面: [功能]}}')
    job_level = Column(TINYINT, default=1, nullable=False, comment="职级，数值越高越不优先接单（1=一线, 2=管理/审核, 3=仅兜底...），默认1")
    duty_text = Column(Text, nullable=True, comment="职责画像文本，供 AI 派单匹配参考")
    supervisor_id = Column(String(64), ForeignKey('users.id'), nullable=True, index=True, comment="直属上级用户ID（全局行政汇报线）")

    # === 微信转发绑定 ===
    # 业务账号绑定的微信 open_id（讨论区消息转发到微信公众号客服消息用）。
    # 微信登录用户（username 形如 wechat_xxx）本身 id 即为 open_id，无需绑定；
    # 业务账号（如 zhangsan）需绑定后才能作为转发接收人。
    wechat_openid = Column(String(128), nullable=True, index=True, comment="绑定的微信open_id（讨论区消息转发到微信用）")

    # === 企业微信通知 ===
    # 用户手机号，用于企业微信群机器人 mentioned_mobile_list @ 指定成员。
    phone = Column(String(20), nullable=True, index=True, comment="用户手机号（企业微信通知 @ 人用）")

    # === 通知时区（按接收人工作时间推送用）===
    # IANA 时区名，如 Asia/Shanghai / Europe/Berlin。
    # 来源优先级：用户上报或手工设置 > 系统默认（services/working_time_service.py）。
    timezone = Column(String(64), nullable=True, comment="用户时区（IANA，如 Asia/Shanghai）")
    # 锁定后前端自动上报（P0-2）不再覆盖，适用于外派/长期跨时区办公人员。
    timezone_locked = Column(TINYINT, nullable=False, default=0, server_default="0",
                             comment="时区锁定：1=锁定，前端自动上报失效")
    timezone_source = Column(String(16), nullable=True, comment="时区来源：browser/manual/system")
    timezone_updated_at = Column(DateTime, nullable=True, comment="时区最近更新时间")

    # === 网页版注册（ORS-1250 邀请码注册）===
    # 邮箱：注册表单可选收集（仅存不发，无验证），为将来「邮箱找回密码」留数据底子。
    email = Column(String(128), nullable=True, index=True, comment="邮箱（网页版注册收集，暂不发信）")


class RegisterInvite(Base):
    """邀请码注册（ORS-1250）。

    管理员生成邀请码 → 网页版注册表单凭码建号。一个码可设 max_uses 供多人使用
    （如一个客户公司发一个码），可绑 project_id 让注册者自动加入项目。
    """
    __tablename__ = "register_invites"

    id = Column(Integer, primary_key=True, autoincrement=True)
    code = Column(String(64), unique=True, nullable=False, index=True, comment="邀请码（如 ORS-XXXX-XXXX）")
    note = Column(String(255), nullable=True, comment="备注（发给谁/哪个客户）")
    # 可选：注册成功后自动加入该项目（user_project_roles 默认角色）
    project_id = Column(String(64), nullable=True, comment="注册后自动加入的项目（可空）")
    max_uses = Column(Integer, nullable=False, default=1, comment="最大使用次数（默认 1 次性）")
    used_count = Column(Integer, nullable=False, default=0, comment="已使用次数")
    expires_at = Column(DateTime, nullable=True, comment="过期时间（naive UTC，可空=永不过期）")
    created_by = Column(String(64), nullable=True, comment="创建人 username")
    created_at = Column(DateTime, nullable=True, comment="创建时间（naive UTC）")
    is_active = Column(Integer, nullable=False, default=1, comment="1=有效 0=停用（软删留审计）")
