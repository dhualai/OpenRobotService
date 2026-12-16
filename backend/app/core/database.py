from typing import Dict, List, Optional, Any
import json

from app.core.db import (
    engine,
    SessionLocal,
    async_engine,
    AsyncSessionLocal,
    get_db,
    get_async_db,
)
from app.models.base import Base
from app.models.identity import (
    Role,
    Permission,
    UserDB,
    role_permissions,
    user_project_roles,
)
from app.models.delivery import Project
from app.services.identity_service import identity_service
from app.services.permission_service import permission_service
from app.core.config import settings

Base.metadata.create_all(bind=engine)


class DatabaseManager:
    def add_user(self, user_id: str, username: str, hashed_password: str, permissions: List[str],
                 name: Optional[str] = None, status: str = "inactive", external_credentials: Optional[Dict[str, Dict[str, Any]]] = None,
                 company: Optional[str] = None, department: Optional[str] = None, responsibility_modules: Optional[Dict[str, Dict[str, List[str]]]] = None,
                 job_level: Optional[int] = 1, duty_text: Optional[str] = None, supervisor_id: Optional[str] = None,
                 usp_product_visible: Optional[bool] = None,
                 company_id: Optional[str] = None, department_id: Optional[str] = None) -> bool:
        return identity_service.add_user(user_id, username, hashed_password, permissions,
                                          name, status, external_credentials,
                                          company, department, responsibility_modules, job_level, duty_text, supervisor_id,
                                          usp_product_visible=usp_product_visible, company_id=company_id, department_id=department_id)

    def get_user(self, username: str) -> Optional[Dict[str, Any]]:
        return identity_service.get_user(username)

    def get_user_by_usp_username(self, usp_username: str) -> Optional[Dict[str, Any]]:
        return identity_service.get_user_by_usp_username(usp_username)

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        return identity_service.get_user_by_id(user_id)

    def get_user_by_usp_username(self, usp_username: str) -> Optional[Dict[str, Any]]:
        """按 external_credentials.usp.username 反查用户（USP 凭证登录用）。"""
        return identity_service.get_user_by_usp_username(usp_username)

    def update_user(self, user_id: str, **kwargs) -> bool:
        return identity_service.update_user(user_id, **kwargs)

    def delete_user(self, user_id: str) -> bool:
        return identity_service.delete_user(user_id)

    def add_role(self, role_id: str, role_name: str, role_type: str = 'project') -> bool:
        return identity_service.add_role(role_id, role_name, role_type)

    def get_role(self, role_id: str) -> Optional[Dict[str, str]]:
        return identity_service.get_role(role_id)

    def get_all_roles(self) -> List[Dict[str, str]]:
        return identity_service.get_all_roles()

    def update_role(self, role_id: str, name: Optional[str] = None, role_type: Optional[str] = None) -> bool:
        return identity_service.update_role(role_id, name, role_type)

    def auto_classify_roles(self) -> List[Dict[str, str]]:
        return identity_service.auto_classify_roles()

    def delete_role(self, role_id: str) -> bool:
        return identity_service.delete_role(role_id)

    def get_all_projects(self) -> List[Dict[str, str]]:
        return identity_service.get_all_projects()

    def get_project(self, project_id: str) -> Optional[Dict[str, str]]:
        return identity_service.get_project(project_id)

    def add_project(self, project_id: str, project_code: str, project_name: str) -> bool:
        return identity_service.add_project(project_id, project_code, project_name)

    def update_project(self, project_id: str, project_name: str) -> bool:
        return identity_service.update_project(project_id, project_name)

    def delete_project(self, project_id: str) -> bool:
        return identity_service.delete_project(project_id)

    def add_role_permission(self, role_permission_id: str, role_id: str, permission_id: str) -> bool:
        return identity_service.add_role_permission(role_permission_id, role_id, permission_id)

    def remove_role_permission(self, role_id: str, permission_id: str) -> bool:
        return identity_service.remove_role_permission(role_id, permission_id)

    def get_role_permissions(self, role_id: str) -> List[Dict[str, Any]]:
        return permission_service.get_role_permissions(role_id)

    def check_role_permission(self, role_id: str, permission_id: str) -> bool:
        return permission_service.check_role_permission(role_id, permission_id)

    def add_user_project_role(self, user_project_role_id: str, user_id: str, project_id: str, role_id: str, report_to_id: Optional[str] = None) -> bool:
        return identity_service.add_user_project_role(user_project_role_id, user_id, project_id, role_id, report_to_id)

    def batch_add_user_project_roles(self, roles_data: List[Dict[str, str]]) -> int:
        return identity_service.batch_add_user_project_roles(roles_data)

    def remove_user_project_role(self, user_id: str, project_id: str, role_id: str) -> bool:
        return identity_service.remove_user_project_role(user_id, project_id, role_id)

    def get_user_roles_by_project(self, user_id: str, project_id: str) -> List[str]:
        return permission_service.get_user_roles_by_project(user_id, project_id)

    def get_user_roles_all_projects(self, user_id: str) -> Dict[str, List[str]]:
        return permission_service.get_user_roles_all_projects(user_id)

    def get_all_users_roles_all_projects(self, user_ids: List[str]) -> Dict[str, Dict[str, List[str]]]:
        return permission_service.get_all_users_roles_all_projects(user_ids)

    def get_all_users_project_role_relations(self, user_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        return permission_service.get_all_users_project_role_relations(user_ids)

    def get_user_report_to(self, user_id: str, project_id: str) -> Optional[str]:
        return permission_service.get_user_report_to(user_id, project_id)

    def get_all_reporters(self, username: str, project_id: str) -> List[Dict[str, Any]]:
        return permission_service.get_all_reporters(username, project_id)

    def get_users_by_role(self, role_id: str) -> List[Dict[str, str]]:
        return identity_service.get_users_by_role(role_id)

    def get_permission(self, permission_id: str) -> Optional[Dict[str, Any]]:
        return permission_service.get_permission(permission_id)

    def get_all_permissions(self) -> List[Dict[str, Any]]:
        return identity_service.get_all_permissions()

    def get_user_permissions(self, user_id: str, project_id: str) -> List[Dict[str, Any]]:
        return permission_service.get_user_permissions(user_id, project_id)

    def add_permission(self, permission_id: str, code: str, name: str, resource_type: str, action: str, description: Optional[str] = None) -> bool:
        return identity_service.add_permission(permission_id, code, name, resource_type, action, description)

    def delete_permission(self, permission_id: str) -> bool:
        return identity_service.delete_permission(permission_id)

    def update_permission(self, permission_id: str, **kwargs) -> bool:
        return identity_service.update_permission(permission_id, **kwargs)

    def get_project_members(self, project_id: str, include_usp: bool = False) -> List[Dict[str, Any]]:
        return identity_service.get_project_members(project_id, include_usp)

    def get_report_to_map(self, project_id: str) -> Dict[str, str]:
        return identity_service.get_report_to_map(project_id)

    def get_db(self):
        return SessionLocal()


db_manager = DatabaseManager()


def init_db():
    """创建所有数据表（兼容独立入口 app/main.py 的 lifespan 调用）。"""
    Base.metadata.create_all(bind=engine)


def init_users_db():
    """播种全局 admin 用户（仅当 admin 不存在时）。

    密码来源：settings.ADMIN_PASSWORD（由 backend/.env 注入）。
    若 ADMIN_PASSWORD 为空且 admin 用户尚不存在，则记录 CRITICAL 告警并跳过播种 ——
    空密码的 admin 会成为所有人都能登录的后门，宁可先启服务后手动补账号。
    """
    from app.core.security import get_password_hash
    admin_id = "user_admin"
    admin_username = settings.ADMIN_USERNAME or "admin"
    admin_password = (settings.ADMIN_PASSWORD or "").strip()
    admin_permissions = ["admin", "permissions:*", "users:*"]

    if db_manager.get_user(admin_username):
        return

    if not admin_password:
        import logging
        logging.getLogger("DAS").critical(
            "ADMIN_PASSWORD 未配置且 admin 用户不存在，跳过自动播种！"
            " 请立即在 backend/.env 设置 ADMIN_PASSWORD 后重启服务，"
            "或用 SQL 手工创建 admin 账号 —— 否则系统无管理员可登录。"
        )
        return

    db_manager.add_user(
        user_id=admin_id,
        username=admin_username,
        hashed_password=get_password_hash(admin_password),
        permissions=admin_permissions
    )


def get_projects_from_db() -> Dict[str, str]:
    projects = {}
    all_projects = db_manager.get_all_projects()
    for project in all_projects:
        projects[project['id']] = project['name']

    return projects


def get_user_with_roles(username: str, *, use_cache: bool = True) -> Optional[Dict[str, Any]]:
    return permission_service.get_user_with_roles(username, use_cache=use_cache)
