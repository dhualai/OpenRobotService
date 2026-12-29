from typing import Dict, List, Optional, Any
import os
import time
from sqlalchemy import select
from sqlalchemy.orm import Session
from app.core.db import SessionLocal
from app.core.usp_access import has_usp_product_access, resolve_usp_organization
from app.models import UserDB, Role, Permission, Project, role_permissions, user_project_roles
from app.models.organization import Company, Department

# get_user_with_roles 结果的 TTL 缓存（秒）。权限/角色变更不频繁，60s 内复用可显著
# 减少每请求的多次 DB 查询；变更后最多 60s 生效（用户重新登录可立即生效）。
_USER_ROLES_CACHE_TTL = 60

# ── 按「全局角色」派生的权限码（详情模板 / 一键导入全部项目）──────
# 判据只写在这里一处：由「全局角色」（user_project_roles.project_id 为空）的角色名派生出
# 一个权限码，塞进 get_user_with_roles 的 permissions 里。这样后端 require_permission 与
# 前端 hasPermission 读的是同一个码，两端不必各写一份角色名——角色名以后要调整/enlarge，
# 只改下面这张表；admin 账号（permissions 含 'admin'）照旧直通。
PERM_PROJECT_INFO_TEMPLATE = "frontend:admin:project-info-template:show"

# 后台管理-项目管理页「一键导入所有项目节点内容」（POST /info-nodes/ledger-sync/all）
# 的可见/可调判据。2026-09-28 用户口径：从「仅 admin」放宽到**全局角色 超级管理员**
# 也能用（它与详情模板同属「改一次全体项目生效」的全局写，但只动台账值、不动结构，
# 所以不给开发者）。
PERM_PROJECT_LEDGER_IMPORT = "frontend:admin:project-ledger-import:show"
PERM_KNOWLEDGE_CONTRIBUTION = "frontend:admin:knowledge:show"

# USP 插件中心入口（后台管理 → 其他 → USP插件中心）：默认派生给全局角色「开发者」「超级管理员」，
# 智能规划研究院部门成员（兼容新旧两个部门 ID/路径名称）默认可见（PLUGIN_CENTER_DEPT_ID / 名称可覆盖），
# 其他角色可在权限管理里显式勾选；前端入口与 /plugins 页面都读这个码（超管名单风味茄子/胡健楠前端另行放行）。
PERM_PLUGIN_CENTER = "frontend:admin:plugin-center:show"
PLUGIN_CENTER_DEPT_ID = os.getenv("PLUGIN_CENTER_DEPT_ID", "")
PLUGIN_CENTER_DEPT_NAME = os.getenv("PLUGIN_CENTER_DEPT_NAME", "智能规划研究院")


def is_plugin_center_department(department_id: Optional[str], department_name: Optional[str] = None) -> bool:
    """插件中心默认可见部门：智能规划研究院（按部门 ID 或名称，兼容历史数据与组织架构调整）。"""
    from app.modules.admin.api.kb_scope import is_kb_department
    if is_kb_department(department_id):
        return True
    if PLUGIN_CENTER_DEPT_ID and str(department_id or "") == PLUGIN_CENTER_DEPT_ID:
        return True
    name = (department_name or "").strip()
    return name == PLUGIN_CENTER_DEPT_NAME or name.split("/")[-1] == PLUGIN_CENTER_DEPT_NAME

# 后台「公告管理」（活动中心公告的发布 / 下线 / 置顶）的可见/可调判据。
# 公告是运营动作，默认只开给全局角色「超级管理员」（admin 账号照旧直通）；
# 其他角色要在权限管理里显式勾选——该码由 announcement.ensure_announcement_permission
# 在 permissions 的注册块里写入，不会在接口函数体内写（见该函数 docstring）。
PERM_ANNOUNCEMENT = "frontend:admin:announcement:manage"
PERM_LEARNING = "frontend:admin:learning:manage"
# 后台「系统工具 → AI 检视台账」查看与判定回写；随全局角色「超级管理员」下发（admin 账号直通）。
PERM_AI_REVIEW_LEDGER = "frontend:admin:ai-review:show"

# 智库（doc-service）写权限码。文档服务看到本码时把新用户记成 engineer，
# 但不附带任何模块写授权，写范围由文档管理员在智库里手工加。
# admin 账号直通文档管理员；其他已登录用户 → guest（只读）。
# 由 kb_portal_permissions.ensure_kb_portal_permission 在 permissions 的注册块写入，
# 不在接口函数体内写（见该函数 docstring）。默认不派发给任何全局角色，需在权限管理显式勾选。
PERM_KB_WRITE = "frontend:kb:write"

# 智库管理员权限码仍随全局角色「超级管理员」下发，也可在权限管理里单独勾给其他角色。
# 文档服务不再用本码把人建成或提成文档管理员，避免超级管理员登录后误改文档。
PERM_KB_ADMIN = "frontend:kb:admin"

# 「拥有哪个全局角色 → 额外获得哪些权限码」。开发者 / 超级管理员可编辑详情模板；
# 一键导入全部项目、公告管理只开给超级管理员（admin 账号照旧直通）。
_GLOBAL_ROLE_DERIVED_PERMISSIONS: Dict[str, tuple] = {
    "开发者": (PERM_PROJECT_INFO_TEMPLATE, PERM_PLUGIN_CENTER),
    "超级管理员": (
        PERM_PROJECT_INFO_TEMPLATE,
        PERM_PROJECT_LEDGER_IMPORT,
        PERM_ANNOUNCEMENT,
        PERM_LEARNING,
        PERM_KB_ADMIN,
        PERM_AI_REVIEW_LEDGER,
        PERM_PLUGIN_CENTER,
    ),
}
_user_roles_cache: Dict[str, Dict[str, Any]] = {}
_user_roles_cache_ts: Dict[str, float] = {}


def invalidate_user_roles_cache(username: Optional[str] = None) -> None:
    """清除用户角色缓存。不传 username 时清空全部（权限/角色变更后调用）。"""
    if username is None:
        _user_roles_cache.clear()
        _user_roles_cache_ts.clear()
    else:
        _user_roles_cache.pop(username, None)
        _user_roles_cache_ts.pop(username, None)


class PermissionService:
    @staticmethod
    def _get_db() -> Session:
        db = SessionLocal()
        try:
            return db
        except:
            db.close()
            raise

    @staticmethod
    def get_user_roles_all_projects(user_id: str) -> Dict[str, List[str]]:
        db = PermissionService._get_db()
        try:
            roles = db.execute(user_project_roles.select().where(
                user_project_roles.c.user_id == user_id
            )).fetchall()
            
            roles_by_project = {}
            for role in roles:
                project_id = role.project_id or 'global'
                if project_id not in roles_by_project:
                    roles_by_project[project_id] = []
                roles_by_project[project_id].append(role.role_id)
            
            return roles_by_project
        finally:
            db.close()

    @staticmethod
    def get_user_roles_by_project(user_id: str, project_id: str) -> List[str]:
        db = PermissionService._get_db()
        try:
            roles = db.execute(user_project_roles.select().where(
                (user_project_roles.c.user_id == user_id) &
                (user_project_roles.c.project_id == project_id)
            )).fetchall()

            return [role.role_id for role in roles]
        finally:
            db.close()

    @staticmethod
    def is_project_member(user_id: str, project_id: str) -> bool:
        """「在这个项目下」的判据：user_project_roles 里该项目下有任一角色。

        就是「项目已关联人员」列表（db_manager.get_project_members）的同一份数据、
        与用户管理-全局角色/项目角色分配写的是同一张表，所以两边口径不会漂。
        注意：全局角色在库里 project_id 存的是 NULL（不是字符串 'global'），
        因此全局角色**不**等于「每个项目的人」——传 'global' 这里恒为 False。
        """
        if not user_id or not project_id:
            return False
        return bool(PermissionService.get_user_roles_by_project(user_id, project_id))

    @staticmethod
    def get_all_users_roles_all_projects(user_ids: List[str]) -> Dict[str, Dict[str, List[str]]]:
        db = PermissionService._get_db()
        try:
            roles = db.execute(user_project_roles.select().where(
                user_project_roles.c.user_id.in_(user_ids)
            )).fetchall()

            all_roles = {}
            for role in roles:
                if role.user_id not in all_roles:
                    all_roles[role.user_id] = {}
                project_id = role.project_id or 'global'
                if project_id not in all_roles[role.user_id]:
                    all_roles[role.user_id][project_id] = []
                all_roles[role.user_id][project_id].append(role.role_id)

            for user_id in user_ids:
                if user_id not in all_roles:
                    all_roles[user_id] = {}

            return all_roles
        finally:
            db.close()

    @staticmethod
    def get_all_users_project_role_relations(user_ids: List[str]) -> Dict[str, List[Dict[str, Any]]]:
        """批量返回用户的项目角色关系（含 report_to_id），供前端构建汇报树。"""
        db = PermissionService._get_db()
        try:
            roles = db.execute(user_project_roles.select().where(
                user_project_roles.c.user_id.in_(user_ids)
            )).fetchall()
            relations: Dict[str, List[Dict[str, Any]]] = {}
            for role in roles:
                relations.setdefault(role.user_id, []).append({
                    'project_id': role.project_id or 'global',
                    'role_id': role.role_id,
                    'report_to_id': getattr(role, 'report_to_id', None),
                })
            for user_id in user_ids:
                relations.setdefault(user_id, [])
            return relations
        finally:
            db.close()

    @staticmethod
    def get_role_permissions(role_id: str) -> List[Dict[str, Any]]:
        db = PermissionService._get_db()
        try:
            permissions = db.execute(role_permissions.select().where(
                role_permissions.c.role_id == role_id
            )).fetchall()
            
            return [{
                'id': perm.id,
                'role_id': perm.role_id,
                'permission_id': perm.permission_id
            } for perm in permissions]
        finally:
            db.close()

    @staticmethod
    def get_permission(permission_id: str) -> Optional[Dict[str, Any]]:
        db = PermissionService._get_db()
        try:
            permission = db.query(Permission).filter(Permission.id == permission_id).first()
            if permission:
                return {
                    'id': permission.id,
                    'code': permission.code,
                    'name': permission.name,
                    'description': permission.description,
                    'resource_type': permission.resource_type,
                    'action': permission.action,
                    'enabled': permission.enabled == "true"
                }
            return None
        finally:
            db.close()

    @staticmethod
    def get_user_report_to(user_id: str, project_id: str) -> Optional[str]:
        db = PermissionService._get_db()
        try:
            result = db.execute(user_project_roles.select().where(
                (user_project_roles.c.user_id == user_id) &
                (user_project_roles.c.project_id == project_id)
            )).first()
            
            if result and hasattr(result, 'report_to_id'):
                return result.report_to_id
            return None
        finally:
            db.close()

    @staticmethod
    def get_all_reporters(username: str, project_id: str) -> List[Dict[str, Any]]:
        db = PermissionService._get_db()
        try:
            user = db.query(UserDB).filter(UserDB.username == username).first()
            if not user:
                return []
            
            reporters = []
            current_user_id = user.id
            level = 1
            
            while current_user_id:
                result = db.execute(user_project_roles.select().where(
                    (user_project_roles.c.user_id == current_user_id) &
                    (user_project_roles.c.project_id == project_id)
                )).first()
                
                if not result or not getattr(result, 'report_to_id', None):
                    break
                
                report_to_user = db.query(UserDB).filter(UserDB.id == result.report_to_id).first()
                if report_to_user:
                    reporters.append({
                        'username': report_to_user.username,
                        'name': report_to_user.name,
                        'level': level
                    })
                    current_user_id = report_to_user.id
                    level += 1
                else:
                    break
            
            return reporters
        finally:
            db.close()

    @staticmethod
    def check_role_permission(role_id: str, permission_id: str) -> bool:
        db = PermissionService._get_db()
        try:
            result = db.execute(role_permissions.select().where(
                (role_permissions.c.role_id == role_id) &
                (role_permissions.c.permission_id == permission_id)
            )).first()
            return result is not None
        except Exception:
            return False
        finally:
            db.close()

    @staticmethod
    def get_user_permissions(user_id: str, project_id: str) -> List[Dict[str, Any]]:
        user_roles = PermissionService.get_user_roles_by_project(user_id, project_id)
        
        user_permissions = []
        for role_id in user_roles:
            role_permissions_list = PermissionService.get_role_permissions(role_id)
            for perm in role_permissions_list:
                permission_detail = PermissionService.get_permission(perm['permission_id'])
                if permission_detail:
                    user_permissions.append(permission_detail)
        
        return user_permissions

    @staticmethod
    def get_user_with_roles(username: str, *, use_cache: bool = True) -> Optional[Dict[str, Any]]:
        # TTL 缓存命中检查
        cached = _user_roles_cache.get(username) if use_cache else None
        if cached is not None:
            ts = _user_roles_cache_ts.get(username, 0)
            if time.time() - ts < _USER_ROLES_CACHE_TTL:
                return cached

        db = PermissionService._get_db()
        try:
            db_user = db.query(UserDB).filter(UserDB.username == username).first()
            if not db_user:
                db_user = db.query(UserDB).filter(UserDB.id == username).first()
            if not db_user:
                return None
            
            import json
            external_credentials = {}
            if hasattr(db_user, 'external_credentials') and db_user.external_credentials:
                try:
                    external_credentials = json.loads(db_user.external_credentials)
                except:
                    external_credentials = {}
            
            user_roles = PermissionService.get_user_roles_all_projects(db_user.id)

            all_permissions = set(["admin"]) if db_user.username == 'admin' else set(["user"])
            all_role_ids = {role_id for role_ids in user_roles.values() for role_id in role_ids}
            role_names_by_id = dict(db.query(Role.id, Role.name).filter(Role.id.in_(all_role_ids)).all()) if all_role_ids else {}
            global_role_names = {role_names_by_id.get(role_id) for role_id in user_roles.get('global', [])}

            # 全局角色（project_id 为空，get_user_roles_all_projects 归到 'global' 键）
            # 按角色名派生权限码，见文件头 _GLOBAL_ROLE_DERIVED_PERMISSIONS。
            for role_name in global_role_names:
                all_permissions.update(_GLOBAL_ROLE_DERIVED_PERMISSIONS.get(role_name, ()))

            project_permissions_dict = {}
            
            role_permissions_map = {}
            permission_details_map = {}
            
            if all_role_ids:
                stmt = select(role_permissions).where(role_permissions.c.role_id.in_(all_role_ids))
                role_permissions_results = db.execute(stmt).fetchall()
                
                for result in role_permissions_results:
                    result_dict = result._asdict() if hasattr(result, '_asdict') else dict(result)
                    role_id = result_dict['role_id']
                    permission_id = result_dict['permission_id']
                    if role_id not in role_permissions_map:
                        role_permissions_map[role_id] = []
                    role_permissions_map[role_id].append(permission_id)
                
                all_permission_ids = set()
                for perm_ids in role_permissions_map.values():
                    all_permission_ids.update(perm_ids)
                
                if all_permission_ids:
                    permissions_results = db.query(Permission).filter(Permission.id.in_(all_permission_ids)).all()
                    
                    for perm in permissions_results:
                        if perm.code == PERM_KNOWLEDGE_CONTRIBUTION and perm.enabled != "true":
                            continue
                        permission_details_map[perm.id] = {
                            'id': perm.id,
                            'code': perm.code,
                            'name': perm.name,
                            'description': perm.description,
                            'resource_type': perm.resource_type,
                            'action': perm.action
                        }
            
            for project_id, role_ids in user_roles.items():
                project_permissions = []
                
                for role_id in role_ids:
                    if role_id in role_permissions_map:
                        for perm_id in role_permissions_map[role_id]:
                            if perm_id in permission_details_map:
                                project_permissions.append(permission_details_map[perm_id])
                
                for perm in project_permissions:
                    all_permissions.add(perm['code'])
                
                resource_perms = {}
                for perm in project_permissions:
                    code = perm['code']
                    resource_type = code.split(':')[0]
                    if resource_type not in resource_perms:
                        resource_perms[resource_type] = []
                    resource_perms[resource_type].append(code)
                
                if resource_perms:
                    project_permissions_dict[project_id] = resource_perms
            
            rm = getattr(db_user, 'responsibility_modules', None)
            # 历史脏数据（非 dict）归一为 {}，避免 Pydantic 校验失败
            if not isinstance(rm, dict):
                rm = {}
            # 通过 company_id/department_id join 主数据表获取名称
            company_name = None
            department_name = None
            cid = getattr(db_user, 'company_id', None)
            did = getattr(db_user, 'department_id', None)
            if cid:
                comp = db.query(Company).filter(Company.id == cid).first()
                if comp:
                    company_name = comp.name
            if did:
                dept = db.query(Department).filter(Department.id == did).first()
                if dept:
                    department_name = dept.name
            # 插件中心：智能规划研究院部门成员默认获得入口权限码（后端派生 → 前端 hasPermission 直接可读）
            if is_plugin_center_department(did, department_name):
                all_permissions.add(PERM_PLUGIN_CENTER)
            usp_org = resolve_usp_organization(db)
            result = {
                'id': db_user.id,
                'username': db_user.username,
                'password_hash': db_user.password_hash,
                'permissions': list(all_permissions),
                'roles': user_roles,
                'can_view_knowledge_contribution': True,
                'can_manage_knowledge_challenges': "admin" in all_permissions or bool(
                    global_role_names & {"超级管理员", "管理员"}),
                'projectPermissions': project_permissions_dict,
                'name': getattr(db_user, 'name', None),
                'status': getattr(db_user, 'status', 'inactive'),
                'usp_product_visible': getattr(db_user, 'usp_product_visible', None),
                'usp_product_access': has_usp_product_access(db_user, usp_org),
                'can_submit_usp_baseline': has_usp_product_access(db_user, usp_org),
                'external_credentials': external_credentials,
                'avatar_resource_id': getattr(db_user, 'avatar_resource_id', None),
                'company_id': cid,
                'department_id': did,
                'company': company_name,
                'department': department_name,
                'responsibility_modules': rm,
                'job_level': getattr(db_user, 'job_level', 1) or 1,
                'duty_text': getattr(db_user, 'duty_text', None),
                'supervisor_id': getattr(db_user, 'supervisor_id', None),
            }
            # 写入 TTL 缓存（仅缓存查到用户的结果；None 不缓存以便用户创建后立即可查）
            _user_roles_cache[username] = result
            _user_roles_cache_ts[username] = time.time()
            return result
        finally:
            db.close()

    @staticmethod
    def get_first_user_by_permission(permission_code: str) -> Optional[str]:
        """查找拥有指定权限编码的第一个活跃用户的 user_id。

        匹配路径（按优先级）：
        1. permissions.code 精确匹配 → role_permissions → user_project_roles → users
        2. 权限编码通配符匹配（backend:* 匹配 backend:tasks:operate 等）—— 复用 auth._match_permission 逻辑
        3. 持有 admin 角色（role name='超级管理员'/'管理员' 或 role_id 含 admin）的用户兜底命中所有编码

        多用户时按 username 字典序取第一个（稳定）。查不到返回 None。
        """
        db = PermissionService._get_db()
        try:
            from sqlalchemy import or_

            # 1. 精确匹配权限编码 + 通配符匹配
            all_perms = db.query(Permission).filter(Permission.enabled == "true").all()
            matched_perm_ids = []
            for p in all_perms:
                if _code_matches_perm(permission_code, p.code):
                    matched_perm_ids.append(p.id)

            # 2. 找到关联的角色 id
            matched_role_ids = set()
            if matched_perm_ids:
                role_perms = db.query(role_permissions).filter(
                    role_permissions.c.permission_id.in_(matched_perm_ids)
                ).all()
                for rp in role_perms:
                    matched_role_ids.add(rp.role_id)

            # 3. 兜底：admin 角色（通过角色名匹配，与 get_user_with_roles 里的全局角色派生口径对齐）
            admin_role_names = {"超级管理员", "管理员", "admin"}
            admin_roles = db.query(Role).filter(
                or_(Role.name.in_(admin_role_names), Role.id.in_(admin_role_names))
            ).all()
            for ar in admin_roles:
                matched_role_ids.add(ar.id)

            if not matched_role_ids:
                return None

            # 4. 找到拥有这些角色的活跃用户
            rows = db.query(UserDB).join(
                user_project_roles,
                user_project_roles.c.user_id == UserDB.id
            ).filter(
                user_project_roles.c.role_id.in_(matched_role_ids),
                UserDB.status == "active",
            ).order_by(UserDB.username.asc()).distinct().all()

            if not rows:
                return None
            return rows[0].id
        finally:
            db.close()


def _code_matches_perm(required: str, perm_code: str) -> bool:
    """检查权限编码是否匹配（精确 + 通配符）。

    与 auth._match_permission 逻辑对齐：
    - 分段 ':' 拆分，支持 '*' 通配整段
    - backend:* 可匹配 backend:tasks:operate
    """
    if required == perm_code:
        return True
    req_parts = required.split(":")
    perm_parts = perm_code.split(":")
    if len(req_parts) != len(perm_parts):
        return False
    for rp, pp in zip(req_parts, perm_parts):
        if rp != "*" and pp != "*" and rp != pp:
            return False
    return True


permission_service = PermissionService()
