from fastapi import APIRouter, Depends, HTTPException, Request, status, Query, Body
from typing import List, Dict, Any, Optional
from sqlalchemy.ext.asyncio import AsyncSession
import uuid
import traceback
import time
import logging
import secrets
from sqlalchemy import text
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

logger = logging.getLogger("admin")

from typing import Dict, Any
from app.core.database import db_manager, get_user_with_roles, UserDB, get_async_db
from app.core.security import get_password_hash
from app.core import rate_limit
from app.modules.admin.schemas.user import User, UserCreate, UserUpdate, UserDetail
from app.modules.admin.schemas.role import RoleBatchRemoval, RoleAssignment
from app.modules.admin.schemas.project import ProjectUserRoleAssignment
from app.modules.admin.schemas.response import SuccessResponse
from app.modules.admin.api.auth import get_current_active_user_from_token, require_permission, has_permission_code
from app.modules.admin.api.kb_scope import is_kb_department
from app.services.hmac_utils import generate_password, chinese_to_pinyin
from app.models.task import Task, TaskType, TaskPriority
from app.models.identity import user_project_roles
from app.models.organization import Company, Department
from app.models.delivery import Project
from app.models.user_info import UserInfo
from app.modules.tasks.schemas.ticket import TicketCreate
from app.modules.tasks.services.ticket_service import TicketService
from app.services.identity_service import _notify_ai_personnel_reload, build_upr_id
from app.core.usp_access import has_usp_product_access, is_usp_org_reference_user, resolve_usp_organization

router = APIRouter(prefix="/users", tags=["admin-users"])

def check_and_generate_unique_usp_name(db, base_usp_name, exclude_user_id=None):
    usp_name = base_usp_name
    suffix = 1
    
    while True:
        check_sql = """
        SELECT COUNT(*) 
        FROM users 
        WHERE JSON_EXTRACT(external_credentials, '$.usp.username') = :usp_name
        and id != :exclude_user_id
        """
        
        result = db.execute(text(check_sql), {"usp_name": usp_name, "exclude_user_id": exclude_user_id}).first()
        count = result[0] if result else 0
        
        if count == 0:
            return usp_name
        
        suffix += 1
        usp_name = f"{base_usp_name}{suffix}"

def get_current_admin_user(current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)) -> Dict[str, Any]:
    if "admin" not in current_user.get('permissions', []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="需要管理员权限"
        )
    return current_user

@router.get("/", response_model=List[User], summary="获取用户列表")
async def get_users(
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    current_user: Dict[str, Any] = require_permission("backend:user:base:read")
):
    db = db_manager.get_db()
    try:
        all_user_records = db.query(UserDB).all()
        paginated_user_records = all_user_records[skip:skip + limit]
        
        result = []
        user_ids = [user_record.id for user_record in paginated_user_records]
        all_users_roles = db_manager.get_all_users_roles_all_projects(user_ids)
        all_users_relations = db_manager.get_all_users_project_role_relations(user_ids)

        # 批量查询公司和部门名称，避免逐条查询造成 N+1 问题
        all_company_ids = list({
            getattr(r, 'company_id', None) for r in paginated_user_records
            if getattr(r, 'company_id', None)
        })
        all_department_ids = list({
            getattr(r, 'department_id', None) for r in paginated_user_records
            if getattr(r, 'department_id', None)
        })
        usp_org = resolve_usp_organization(db) if paginated_user_records else None
        company_name_map: Dict[str, str] = {}
        department_name_map: Dict[str, str] = {}
        if all_company_ids:
            companies = db.query(Company).filter(Company.id.in_(all_company_ids)).all()
            company_name_map = {c.id: c.name for c in companies}
        if all_department_ids:
            departments = db.query(Department).filter(Department.id.in_(all_department_ids)).all()
            department_name_map = {d.id: d.name for d in departments}

        # 微信关注时间（用户管理列表按「关注时间倒序」排序用）：取最新一条 user_info
        # 整点快照，按 openid 关联（微信注册用户 users.id 即 openid；虚拟号 user_*、
        # 手工账号、已取关用户没有该数据）。快照缺失/异常时整体降级为 None，
        # 不影响用户列表本身。
        subscribe_time_map: Dict[str, int] = {}
        try:
            latest_snapshot = db.query(UserInfo).order_by(
                UserInfo.created_time.desc(), UserInfo.id.desc(),
            ).first()
            snapshot_payload = latest_snapshot.user_info if latest_snapshot else None
            if isinstance(snapshot_payload, dict):
                for item in snapshot_payload.get('user_info_list') or []:
                    openid = item.get('openid')
                    subscribe_time = item.get('subscribe_time')
                    if openid and subscribe_time:
                        subscribe_time_map[openid] = int(subscribe_time)
        except Exception as e:
            print(f"读取用户关注时间快照失败（降级为空）: {e}")

        for user_record in paginated_user_records:
            user_roles = all_users_roles.get(user_record.id, {})

            import json
            external_credentials = {}
            if hasattr(user_record, 'external_credentials') and user_record.external_credentials:
                try:
                    external_credentials = _normalize_external_credentials(json.loads(user_record.external_credentials))
                except:
                    external_credentials = {}

            # 解析组织名称：优先用 ID 关联主数据表，回退到旧字符串列（迁移过渡期）
            company_id_val = getattr(user_record, 'company_id', None)
            department_id_val = getattr(user_record, 'department_id', None)
            company_name = company_name_map.get(company_id_val) if company_id_val else None
            department_name = department_name_map.get(department_id_val) if department_id_val else None
            if not company_name:
                company_name = getattr(user_record, 'company', None)
            if not department_name:
                department_name = getattr(user_record, 'department', None)

            # responsibility_modules 归一化为 dict，避免非法值导致 Pydantic 校验失败
            rm = getattr(user_record, 'responsibility_modules', None)
            if not isinstance(rm, dict):
                rm = {}

            user_response = User(
                id=user_record.id,
                username=user_record.username,
                permissions=[],
                roles=user_roles,
                name=getattr(user_record, 'name', None),
                status=getattr(user_record, 'status', 'inactive'),
                usp_product_visible=getattr(user_record, 'usp_product_visible', None),
                usp_product_access=has_usp_product_access(user_record, usp_org),
                can_submit_usp_baseline=has_usp_product_access(user_record, usp_org),
                external_credentials=external_credentials,
                avatar_resource_id=getattr(user_record, 'avatar_resource_id', None),
                supervisor_id=getattr(user_record, 'supervisor_id', None),
                project_role_relations=all_users_relations.get(user_record.id, []),
                company_id=company_id_val,
                department_id=department_id_val,
                company=company_name,
                department=department_name,
                responsibility_modules=rm,
                job_level=getattr(user_record, 'job_level', 1) or 1,
                duty_text=getattr(user_record, 'duty_text', None),
                subscribe_time=subscribe_time_map.get(user_record.id),
            )

            result.append(user_response)
        
        return result
    except Exception as e:
        print(f"获取用户列表失败:{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取用户列表失败: {str(e)}"
        )
    finally:
        db.close()

@router.get("/lite", response_model=List[Dict[str, Any]], summary="获取用户精简列表（仅标识与头像字段）")
async def get_users_lite(
    current_user: Dict[str, Any] = require_permission("backend:user:base:read")
):
    """仅返回 id/username/name/avatar_resource_id 四字段。

    供系统任务页头像映射与处理人/创建人过滤下拉使用，替代全字段 /users?limit=1000
    的大 payload 拉取（显著降低首屏传输与序列化开销）。
    """
    db = db_manager.get_db()
    try:
        user_records = db.query(UserDB).all()
        return [
            {
                "id": record.id,
                "username": record.username,
                "name": getattr(record, "name", None),
                "avatar_resource_id": getattr(record, "avatar_resource_id", None),
            }
            for record in user_records
        ]
    except Exception as e:
        print(f"获取用户精简列表失败:{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取用户精简列表失败: {str(e)}"
        )
    finally:
        db.close()

@router.get("/usp-username", summary="根据姓名生成去重的 USP 账户名")
async def generate_usp_username(
    name: str = Query(..., description="用户真实姓名"),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """将中文姓名转为拼音，与已有 USP 账户去重后返回合法账户名。"""
    name = name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="姓名不能为空")
    usp_username = chinese_to_pinyin(name)
    if not usp_username:
        raise HTTPException(status_code=400, detail="无法从姓名生成拼音")

    db = db_manager.get_db()
    try:
        existing_usernames = set()
        rows = db.query(UserDB.external_credentials).all()
        for (ec_json,) in rows:
            if not ec_json:
                continue
            try:
                import json
                ec = json.loads(ec_json)
                usp = ec.get("usp", {})
                if usp.get("username"):
                    existing_usernames.add(usp["username"])
            except Exception:
                continue

        # 排除当前用户已有的 USP 账户名（编辑自己资料时不视为冲突）
        # current_user 是 admin/api/auth 模块返回的 dict
        current_username = current_user.get("username", "") if isinstance(current_user, dict) else ""
        # 查当前用户已有的 USP 账户名
        current_usp = ""
        if current_username:
            current_db_user = db.query(UserDB).filter(UserDB.username == current_username).first()
            if current_db_user and current_db_user.external_credentials:
                try:
                    import json
                    ec = json.loads(current_db_user.external_credentials)
                    current_usp = ec.get("usp", {}).get("username", "")
                except Exception:
                    pass
        if current_usp and current_usp in existing_usernames:
            existing_usernames.discard(current_usp)

        if usp_username in existing_usernames:
            suffix = 2
            while f"{usp_username}{suffix}" in existing_usernames:
                suffix += 1
            usp_username = f"{usp_username}{suffix}"

        return {"usp_username": usp_username}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"生成 USP 账户名失败: {str(e)}"
        )
    finally:
        db.close()

ORG_WRITE_PERMISSION = 'backend:user:org:write'


def _department_requires_join_approval(department: Department, usp_department_id: str | None) -> bool:
    return (is_kb_department(department.id) or department.id == usp_department_id
            or department.name.strip().split('/')[-1] == '智能规划研究院')


@router.get("/options", summary="获取公司/部门可选项（主数据表，含审核状态）")
async def get_user_field_options(
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """从 companies/departments 主数据表返回可选项。
    - approved 的全部可见
    - pending 的仅提交者本人可见
    - departments 按公司分组返回
    """
    db = db_manager.get_db()
    try:
        user_id = current_user.get('username', '')

        # 公司：approved 全部 + 本人 pending
        approved_companies = db.query(Company).filter(
            Company.status == 'approved'
        ).order_by(Company.name).all()
        my_pending_companies = db.query(Company).filter(
            Company.status == 'pending',
            Company.created_by == user_id,
        ).order_by(Company.name).all()

        companies_list = [
            {"id": c.id, "name": c.name, "status": c.status}
            for c in approved_companies + my_pending_companies
        ]

        # 部门：approved 全部 + 本人 pending，按公司分组
        all_company_ids = [c.id for c in approved_companies + my_pending_companies]
        approved_depts = db.query(Department).filter(
            Department.status == 'approved',
            Department.company_id.in_(all_company_ids) if all_company_ids else text('1=1'),
        ).all()
        my_pending_depts = db.query(Department).filter(
            Department.status == 'pending',
            Department.created_by == user_id,
        ).all()

        # 构建 company_id → name 映射
        company_name_map = {c.id: c.name for c in approved_companies + my_pending_companies}

        # 按公司名分组
        departments_by_company: Dict[str, List[Dict[str, Any]]] = {}
        my_pending_dept_list = []
        usp_org = resolve_usp_organization(db)
        usp_department_id = usp_org.department_id if usp_org else None
        for d in approved_depts + my_pending_depts:
            comp_name = company_name_map.get(d.company_id, "未分类")
            if comp_name not in departments_by_company:
                departments_by_company[comp_name] = []
            departments_by_company[comp_name].append({
                "id": d.id,
                "name": d.name,
                "status": d.status,
                "requires_join_approval": d.status == 'approved' and _department_requires_join_approval(d, usp_department_id),
            })
            if d.status == 'pending':
                my_pending_dept_list.append({
                    "id": d.id,
                    "name": d.name,
                    "company_name": comp_name,
                })

        return {
            "companies": companies_list,
            "departments_by_company": departments_by_company,
            "my_pending": {
                "companies": [{"id": c.id, "name": c.name} for c in my_pending_companies],
                "departments": my_pending_dept_list,
            },
        }
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取可选项失败: {str(e)}"
        )
    finally:
        db.close()


# ===== 公司/部门/项目提交与审核 =====

# 审核工单默认处理人：拥有此权限的第一个用户（替代旧的 ADMIN_ASSIGNEE_ID="admin" 硬编码）
APPROVAL_MANAGER_PERMISSION = "backend:options:approve"


def ensure_approval_permission() -> None:
    """确保审核工单处理人权限已注册（幂等）。"""
    from app.services.identity_service import IdentityService
    IdentityService.add_permission(
        permission_id="perm_backend_options_approve",
        code=APPROVAL_MANAGER_PERMISSION,
        name="审核工单默认处理人",
        resource_type="backend",
        action="operate",
        description="公司/部门/项目等主数据录入审核工单的默认指派权限，拥有此权限的第一个活跃用户将被指派为处理人",
    )


def _resolve_approval_assignee() -> str:
    """返回审核工单应指派给谁（user_id），查不到则返回空串让派单 Worker 兜底。"""
    ensure_approval_permission()
    from app.services.permission_service import permission_service
    uid = permission_service.get_first_user_by_permission(APPROVAL_MANAGER_PERMISSION)
    return uid or ""


class DepartmentJoinRequest(BaseModel):
    department_id: str = Field(min_length=1, max_length=64)


@router.post('/organization-join-requests', summary='提交加入受限部门的申请')
async def request_department_join(
    data: DepartmentJoinRequest,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    db: AsyncSession = Depends(get_async_db),
):
    from app.services.permission_service import PermissionService

    user = db_manager.get_user(current_user['username'])
    if not user:
        raise HTTPException(status_code=404, detail='用户不存在')

    sync_db = db_manager.get_db()
    try:
        department = sync_db.get(Department, data.department_id)
        if not department or department.status != 'approved':
            raise HTTPException(status_code=400, detail='目标部门不存在或尚未审核通过')
        company = sync_db.get(Company, department.company_id) if department.company_id else None
        if not company or company.status != 'approved':
            raise HTTPException(status_code=400, detail='目标公司不存在或尚未审核通过')
        usp_org = resolve_usp_organization(sync_db)
        if not _department_requires_join_approval(department, usp_org.department_id if usp_org else None):
            raise HTTPException(status_code=400, detail='该部门无需申请，可直接保存')
        if (user.get('company_id'), user.get('department_id')) == (company.id, department.id):
            raise HTTPException(status_code=409, detail='你已属于该部门')
        company_id, company_name = company.id, company.name
        department_name = department.name
    finally:
        sync_db.close()

    assignee = PermissionService.get_first_user_by_permission(ORG_WRITE_PERMISSION)
    if not assignee:
        raise HTTPException(status_code=503, detail='暂无组织归属审核人，请联系管理员')
    ticket_data = TicketCreate(
        title=f'申请加入部门：{department_name}',
        description=(f"用户 {user['username']} 申请加入「{company_name} / {department_name}」。"
                     '审核通过后，请有权限的管理员在组织架构中调整申请人的归属。'),
        ticket_type=TaskType.OTHER,
        priority=TaskPriority.LOW,
        assigned_to=assignee,
        metadata_info={
            'approval_kind': 'department_join_request',
            'applicant_id': user['id'],
            'company_id': company_id,
            'department_id': data.department_id,
        },
    )
    ticket = await TicketService.create_ticket(db, ticket_data, user['id'], {})
    return {'ticket_id': ticket.id}


# ===== 部门职责画像（AI 派单 R2 部门分类用）=====

@router.get("/department-profiles", summary="读取全部已审核部门的职责画像")
async def list_department_profiles(
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """返回 [{id, name, company_id, profile_text, examples}]（仅 approved 部门）。"""
    db = db_manager.get_db()
    try:
        rows = db.query(Department).filter(
            Department.status == 'approved'
        ).order_by(Department.name).all()
        return [
            {
                "id": d.id,
                "name": d.name,
                "company_id": d.company_id,
                "profile_text": d.profile_text or "",
                "examples": d.examples or [],
            }
            for d in rows
        ]
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"获取部门职责失败: {str(e)}"
        )
    finally:
        db.close()


@router.put("/department-profiles", summary="批量更新部门职责画像并通知 AI 重载")
async def update_department_profiles(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """入参 {departments: [{id, profile_text, examples}]}。

    写库后通知 AI 重载部门画像（R2 LLM 部门分类 / R-Audit 用最新职责描述）。
    """
    items = payload.get("departments") or []
    db = db_manager.get_db()
    try:
        for it in items:
            dept_id = it.get("id")
            if not dept_id:
                continue
            dept = db.query(Department).filter(Department.id == dept_id).first()
            if not dept:
                continue
            if "profile_text" in it:
                dept.profile_text = (it.get("profile_text") or "").strip()
            if "examples" in it:
                dept.examples = it.get("examples") or []
        db.commit()
        if items:
            _notify_ai_personnel_reload()
        return {"code": 0, "message": "已保存", "updated": len(items)}
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"更新部门职责失败: {str(e)}"
        )
    finally:
        db.close()


@router.post("/options/company", summary="提交新公司（创建 pending 记录 + 审核工单）")
async def submit_new_company(
    data: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    db: AsyncSession = Depends(get_async_db),
):
    name = (data.get('name') or '').strip()
    if not name:
        raise HTTPException(status_code=400, detail="公司名称不能为空")

    # 检查是否已存在（任意状态）
    sync_db = db_manager.get_db()
    try:
        existing = sync_db.query(Company).filter(Company.name == name).first()
        if existing:
            if existing.status == 'approved':
                raise HTTPException(status_code=400, detail="该公司已存在")
            elif existing.status == 'pending':
                raise HTTPException(status_code=400, detail="该公司已提交审核，请等待管理员处理")
            else:
                raise HTTPException(status_code=400, detail="该公司曾被驳回，请联系管理员")
    finally:
        sync_db.close()

    # 创建 pending 记录
    company_id = str(uuid.uuid4())
    user_id = current_user.get('id', '')
    user_username = current_user.get('username', '')
    user_name = current_user.get('name') or user_username

    sync_db = db_manager.get_db()
    try:
        new_company = Company(
            id=company_id,
            name=name,
            status='pending',
            created_by=user_username,
        )
        sync_db.add(new_company)
        sync_db.commit()
    except Exception as e:
        sync_db.rollback()
        raise HTTPException(status_code=500, detail=f"创建公司记录失败: {str(e)}")
    finally:
        sync_db.close()

    # 创建审核工单
    ticket_data = TicketCreate(
        title=f"新公司录入审核：{name}",
        description=f"用户 {user_name} 申请新增公司「{name}」，请审核。",
        ticket_type=TaskType.OTHER,
        priority=TaskPriority.LOW,
        assigned_to=_resolve_approval_assignee(),
        metadata_info={
            "approval_type": "new_company",
            "target_table": "companies",
            "target_id": company_id,
            "target_name": name,
            "submitted_by": user_username,
        },
    )
    try:
        ticket = await TicketService.create_ticket(db, ticket_data, user_id, {})
    except Exception as e:
        # 工单创建失败不回滚公司记录，管理员可在管理页面手动处理
        pass

    return {"company": {"id": company_id, "name": name, "status": "pending"}, "ticket_id": ticket.id if ticket else None}


@router.post("/options/department", summary="提交新部门（创建 pending 记录 + 审核工单）")
async def submit_new_department(
    data: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    db: AsyncSession = Depends(get_async_db),
):
    name = (data.get('name') or '').strip()
    company_id = (data.get('company_id') or '').strip()
    if not name:
        raise HTTPException(status_code=400, detail="部门名称不能为空")
    if not company_id:
        raise HTTPException(status_code=400, detail="请选择所属公司")

    # 检查公司是否存在且可见（approved 或本人 pending）
    sync_db = db_manager.get_db()
    try:
        company = sync_db.query(Company).filter(Company.id == company_id).first()
        if not company:
            raise HTTPException(status_code=404, detail="所选公司不存在")
        if company.status == 'rejected':
            raise HTTPException(status_code=400, detail="所选公司已被驳回")

        # 检查部门是否已存在
        existing = sync_db.query(Department).filter(
            Department.name == name,
            Department.company_id == company_id,
        ).first()
        if existing:
            if existing.status == 'approved':
                raise HTTPException(status_code=400, detail="该部门已存在")
            elif existing.status == 'pending':
                raise HTTPException(status_code=400, detail="该部门已提交审核，请等待管理员处理")
            else:
                raise HTTPException(status_code=400, detail="该部门曾被驳回，请联系管理员")
    finally:
        sync_db.close()

    # 创建 pending 记录
    dept_id = str(uuid.uuid4())
    user_id = current_user.get('id', '')
    user_username = current_user.get('username', '')
    user_name = current_user.get('name') or user_username

    sync_db = db_manager.get_db()
    try:
        new_dept = Department(
            id=dept_id,
            name=name,
            company_id=company_id,
            status='pending',
            created_by=user_username,
        )
        sync_db.add(new_dept)
        sync_db.commit()
    except Exception as e:
        sync_db.rollback()
        raise HTTPException(status_code=500, detail=f"创建部门记录失败: {str(e)}")
    finally:
        sync_db.close()

    # 创建审核工单
    company_name = company.name if company else ""
    ticket_data = TicketCreate(
        title=f"新部门录入审核：{name}（{company_name}）",
        description=f"用户 {user_name} 申请新增部门「{name}」（所属公司：{company_name}），请审核。",
        ticket_type=TaskType.OTHER,
        priority=TaskPriority.LOW,
        assigned_to=_resolve_approval_assignee(),
        metadata_info={
            "approval_type": "new_department",
            "target_table": "departments",
            "target_id": dept_id,
            "target_name": name,
            "company_id": company_id,
            "company_name": company_name,
            "submitted_by": user_username,
        },
    )
    try:
        ticket = await TicketService.create_ticket(db, ticket_data, user_id, {})
    except Exception as e:
        pass

    return {"department": {"id": dept_id, "name": name, "status": "pending"}, "ticket_id": ticket.id if ticket else None}


@router.post("/options/project", summary="提交新项目（创建 pending 记录 + 可选审核工单）")
async def submit_new_project(
    data: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    db: AsyncSession = Depends(get_async_db),
    skip_ticket: bool = Query(False, description="为 True 时只建 pending 项目记录，不创建审核工单（ChatPanel 场景）"),
):
    name = (data.get('name') or '').strip()
    code = (data.get('code') or '').strip()
    customer = (data.get('customer') or '').strip()
    region = (data.get('region') or '').strip()
    description = (data.get('description') or '').strip()  # 用户原始问题/补充说明

    if not name:
        raise HTTPException(status_code=400, detail="项目名称不能为空")

    # 检查是否已存在（任意状态）
    sync_db = db_manager.get_db()
    try:
        existing = sync_db.query(Project).filter(Project.name == name).first()
        if existing:
            if existing.status == 'approved':
                raise HTTPException(status_code=400, detail="该项目已存在")
            elif existing.status == 'pending':
                raise HTTPException(status_code=400, detail="该项目已提交审核，请等待管理员处理")
            else:
                raise HTTPException(status_code=400, detail="该项目曾被驳回，请联系管理员")

        if code:
            existing_code = sync_db.query(Project).filter(Project.code == code).first()
            if existing_code:
                raise HTTPException(status_code=400, detail=f"项目代码「{code}」已存在")
    finally:
        sync_db.close()

    # 创建 pending 记录（id 与 code 一致；code 未指定时用 uuid 生成，后续管理员审核时可调整）
    if not code:
        code = str(uuid.uuid4())[:16]
    user_id = current_user.get('id', '')
    user_username = current_user.get('username', '')
    user_name = current_user.get('name') or user_username

    project_id = code

    sync_db = db_manager.get_db()
    try:
        new_project = Project(
            id=project_id,
            code=code,
            name=name,
            status='pending',
            project_contact=customer or None,
            project_region=region or None,
            description=description or None,
            created_by=user_username,
        )
        sync_db.add(new_project)
        sync_db.commit()
    except Exception as e:
        sync_db.rollback()
        raise HTTPException(status_code=500, detail=f"创建项目记录失败: {str(e)}")
    finally:
        sync_db.close()

    # 创建审核工单（skip_ticket=True 时跳过，由 ChatPanel 等前端自行调 createTicket 并带上完整 metadata_info）
    resp = {"project": {"id": project_id, "code": code, "name": name, "status": "pending"}}
    if not skip_ticket:
        ticket_title = f"新项目录入审核：{name}"
        ticket_desc = f"用户 {user_name} 申请新增项目「{name}」"
        if code:
            ticket_desc += f"（项目代码：{code}）"
        extra_parts = []
        if customer:
            extra_parts.append(f"客户信息：{customer}")
        if region:
            extra_parts.append(f"项目区域：{region}")
        if description:
            extra_parts.append(f"补充说明：{description}")
        if extra_parts:
            ticket_desc += "\n" + "\n".join(extra_parts)
        ticket_desc += "\n\n请审核后通过，通过后该项目将对所有用户可见。"

        ticket_data = TicketCreate(
            title=ticket_title,
            description=ticket_desc,
            ticket_type=TaskType.OTHER,
            priority=TaskPriority.LOW,
            assigned_to=_resolve_approval_assignee(),
            metadata_info={
                "approval_type": "new_project",
                "target_table": "project",
                "target_id": project_id,
                "target_name": name,
                "target_code": code,
                "customer": customer or None,
                "region": region or None,
                "submitted_by": user_username,
            },
        )
        try:
            ticket = await TicketService.create_ticket(db, ticket_data, user_id, {})
            if ticket:
                resp["ticket_id"] = ticket.id
        except Exception:
            # 工单创建失败不回滚项目记录，管理员可在管理页面手动处理
            pass
    return resp




def _assert_option_review_permission(
    current_user: Dict[str, Any],
    sync_db,
    target_type: str,
    target_id: str,
) -> None:
    """审核通过 / 驳回公司·部门·项目的权限校验。

    与前端 TaskDetailPage.tsx 按钮显示条件（isAssignee || hasPermission('backend:tasks:operate')）对齐：
      - 用户是对应审核工单的处理人（assigned_to），或
      - 拥有 backend:tasks:operate 权限
    """
    if has_permission_code(current_user, 'backend:tasks:operate'):
        return

    approval_type_map = {
        'company': 'new_company',
        'department': 'new_department',
        'project': 'new_project',
    }
    approval_type = approval_type_map.get(target_type)
    if approval_type:
        from sqlalchemy import text as sa_text
        row = sync_db.execute(
            sa_text("""
                SELECT assigned_to FROM tasks
                WHERE JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.target_id')) = :target_id
                  AND JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.approval_type')) = :approval_type
                LIMIT 1
            """),
            {'target_id': target_id, 'approval_type': approval_type},
        ).fetchone()
        if row and row[0]:
            username = current_user.get('username', '')
            user_id = current_user.get('id', '')
            if (username and row[0] == username) or (user_id and row[0] == user_id):
                return

    raise HTTPException(
        status_code=403,
        detail="无权限操作（需为审核工单处理人或拥有 backend:tasks:operate 权限）",
    )

@router.put("/options/{target_type}/{target_id}/approve", summary="管理员审核通过公司/部门/项目（可调整名称后通过）")
async def approve_option(
    target_type: str,
    target_id: str,
    data: Dict[str, Any] = Body(default={}),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """审核通过。管理员可在 body 中传入 new_name / new_code 调整后再通过。"""
    if target_type not in ('company', 'department', 'project'):
        raise HTTPException(status_code=400, detail="类型必须是 company / department / project")

    new_name = (data.get('new_name') or '').strip() if data else ''
    new_code = (data.get('new_code') or '').strip() if data else ''

    sync_db = db_manager.get_db()
    try:
        _assert_option_review_permission(current_user, sync_db, target_type, target_id)
        if target_type == 'company':
            obj = sync_db.query(Company).filter(Company.id == target_id).first()
        elif target_type == 'department':
            obj = sync_db.query(Department).filter(Department.id == target_id).first()
        else:
            obj = sync_db.query(Project).filter(Project.id == target_id).first()
        if not obj:
            raise HTTPException(status_code=404, detail="记录不存在")

        # 幂等：实体已被其他请求置为 approved（并发/重试/工单被 reopen 后的二次点击），
        # 跳过名称/代码调整（已终态不应再改名），继续走兜底关工单 + 返回，避免前端报 400
        already_approved = obj.status == 'approved'

        # 管理员可调整名称（仅实体尚未终态时允许）
        if not already_approved and new_name and new_name != obj.name:
            if target_type == 'company':
                existing = sync_db.query(Company).filter(Company.name == new_name).first()
            elif target_type == 'department':
                existing = sync_db.query(Department).filter(
                    Department.name == new_name,
                    Department.company_id == obj.company_id,
                ).first()
            else:
                existing = sync_db.query(Project).filter(Project.name == new_name).first()
            if existing:
                raise HTTPException(status_code=400, detail=f"名称「{new_name}」已存在")
            obj.name = new_name

        # 项目额外支持调整 code（同样仅在实体未终态时允许）
        if not already_approved and target_type == 'project' and new_code and new_code != obj.code:
            existing = sync_db.query(Project).filter(Project.code == new_code).first()
            if existing:
                raise HTTPException(status_code=400, detail=f"项目代码「{new_code}」已存在")
            obj.code = new_code

        # 仅在首次审核时写入状态/审核人/审核时间；幂等重试保留原始审计字段
        if not already_approved:
            obj.status = 'approved'
            obj.approved_by = current_user.get('username', '')
            if target_type == 'project':
                obj.approved_at = time.time()
            else:
                obj.approved_at = datetime.now()
            sync_db.commit()
        else:
            # 实体已是 approved，本次可能仍需要一次 commit（若上面名称/code 被跳过则为空事务，无副作用）
            sync_db.commit()

        # ── 实体审核通过后，自动关闭对应审核工单（兜底：防止前端两步请求时序不一致导致工单残留） ──
        approval_type_map = {'company': 'new_company', 'department': 'new_department', 'project': 'new_project'}
        approval_type = approval_type_map.get(target_type, '')
        if approval_type:
            sync_db.execute(text("""
                UPDATE tasks
                SET status = 'closed', closed_at = NOW()
                WHERE JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.target_id')) = :target_id
                  AND JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.approval_type')) = :approval_type
                  AND status NOT IN ('closed', 'archived', 'archiving', 'canceled', 'cancelled')
            """), {'target_id': target_id, 'approval_type': approval_type})
            sync_db.commit()

        resp = {"status": "approved", "id": target_id, "name": obj.name}
        if target_type == 'project':
            resp["code"] = obj.code
        return resp
    except HTTPException:
        raise
    except Exception as e:
        sync_db.rollback()
        raise HTTPException(status_code=500, detail=f"审核操作失败: {str(e)}")
    finally:
        sync_db.close()


@router.put("/options/{target_type}/{target_id}/reject", summary="管理员驳回公司/部门/项目")
async def reject_option(
    target_type: str,
    target_id: str,
    data: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    if target_type not in ('company', 'department', 'project'):
        raise HTTPException(status_code=400, detail="类型必须是 company / department / project")

    reason = (data.get('reason') or '').strip()

    sync_db = db_manager.get_db()
    try:
        _assert_option_review_permission(current_user, sync_db, target_type, target_id)
        if target_type == 'company':
            obj = sync_db.query(Company).filter(Company.id == target_id).first()
        elif target_type == 'department':
            obj = sync_db.query(Department).filter(Department.id == target_id).first()
        else:
            obj = sync_db.query(Project).filter(Project.id == target_id).first()
        if not obj:
            raise HTTPException(status_code=404, detail="记录不存在")

        # 幂等：实体已被其他请求置为 rejected（并发/重试/工单被 reopen 后的二次点击），
        # 跳过审计字段写入（保留原始驳回人/驳回时间/驳回原因），继续走兜底关工单 + 返回
        already_rejected = obj.status == 'rejected'

        if not already_rejected:
            obj.status = 'rejected'
            obj.approved_by = current_user.get('username', '')
            if target_type == 'project':
                obj.approved_at = time.time()
            else:
                obj.approved_at = datetime.now()
            obj.reject_reason = reason or None
            sync_db.commit()
        else:
            sync_db.commit()

        # ── 实体驳回后，自动关闭对应审核工单（兜底：防止前端两步请求时序不一致导致工单残留） ──
        approval_type_map = {'company': 'new_company', 'department': 'new_department', 'project': 'new_project'}
        approval_type = approval_type_map.get(target_type, '')
        if approval_type:
            sync_db.execute(text("""
                UPDATE tasks
                SET status = 'closed', closed_at = NOW()
                WHERE JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.target_id')) = :target_id
                  AND JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.approval_type')) = :approval_type
                  AND status NOT IN ('closed', 'archived', 'archiving', 'canceled', 'cancelled')
            """), {'target_id': target_id, 'approval_type': approval_type})
            sync_db.commit()

        return {"status": "rejected", "id": target_id, "name": obj.name, "reason": reason}
    except HTTPException:
        raise
    except Exception as e:
        sync_db.rollback()
        raise HTTPException(status_code=500, detail=f"驳回操作失败: {str(e)}")
    finally:
        sync_db.close()

@router.post("/", response_model=User)
async def create_user(
    user_data: UserCreate,
    current_user: Dict[str, Any] = require_permission("backend:user:base:write")
):
    if db_manager.get_user(user_data.username):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名已存在"
        )
    
    user_id = f"user_{uuid.uuid4().hex[:8]}"

    hashed_password = get_password_hash(user_data.password)
    # 初始化 USP 账户时，前端传入明文密码，此处走 pbkdf2_sha256 哈希后存储，
    # 与个人中心更新接口（PUT /users/{username}）的 USP 密码处理保持一致。
    external_credentials = user_data.external_credentials
    if external_credentials and "usp" in external_credentials:
        usp = external_credentials.get("usp") or {}
        if usp.get("password"):
            external_credentials["usp"]["password"] = get_password_hash(usp["password"])
    # 写入前清洗 None 值
    external_credentials = _normalize_external_credentials(external_credentials)
    success = db_manager.add_user(
        user_id=user_id,
        username=user_data.username,
        hashed_password=hashed_password,
        permissions=user_data.permissions,
        name=user_data.name,
        status=user_data.status,
        external_credentials=external_credentials,
        company=user_data.company,
        department=user_data.department,
        responsibility_modules=user_data.responsibility_modules,
        job_level=user_data.job_level,
        duty_text=user_data.duty_text,
        supervisor_id=user_data.supervisor_id,
        usp_product_visible=user_data.usp_product_visible,
        company_id=user_data.company_id or None,
        department_id=user_data.department_id or None,
    )
    
    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="创建用户失败"
        )
    
    default_role_id = "user"
    user_project_role_id = build_upr_id(user_id, None, default_role_id)
    db_manager.add_user_project_role(
        user_project_role_id,
        user_id,
        None,
        default_role_id
    )
    
    created_user = get_user_with_roles(user_data.username)
    return User(
        id=created_user['id'],
        username=created_user['username'],
        permissions=created_user['permissions'],
        roles=created_user['roles'],
        projectPermissions=created_user.get('projectPermissions', {}),
        name=created_user.get('name'),
        status=created_user.get('status', 'inactive'),
        usp_product_visible=created_user.get('usp_product_visible'),
        usp_product_access=created_user.get('usp_product_access', False),
        can_submit_usp_baseline=created_user.get('can_submit_usp_baseline', False),
        external_credentials=_mask_usp_password(created_user.get('external_credentials', {})),
        avatar_resource_id=created_user.get('avatar_resource_id'),
        company=created_user.get('company'),
        company_id=created_user.get('company_id'),
        department_id=created_user.get('department_id'),
        department=created_user.get('department'),
        supervisor_id=created_user.get('supervisor_id'),
    )

def _normalize_external_credentials(ec: Any) -> Dict[str, Dict[str, Any]]:
    """清洗 external_credentials 中嵌套的 None 值。

    历史存量数据可能包含 {"usp": {"username": null}} 之类的脏值；
    schema 已放宽为 Any 不再触发 Pydantic 校验，但前端期望字符串字段为 str，
    此处统一 pop 掉 None 值避免透传。
    """
    if not isinstance(ec, dict):
        return {}
    normalized: Dict[str, Dict[str, Any]] = {}
    for provider, creds in ec.items():
        if not isinstance(creds, dict):
            continue
        normalized[provider] = {
            k: v for k, v in creds.items() if v is not None
        }
    return normalized


def _mask_usp_password(external_credentials: Dict) -> Dict:
    """屏蔽 USP 密码哈希：已设置密码时返回 "-" 作为哨兵，未设置时保持为空"""
    ec = _normalize_external_credentials(external_credentials)
    if not ec:
        return ec
    usp = ec.get('usp', {})
    if usp and usp.get('password'):
        import copy
        masked = copy.deepcopy(ec)
        masked['usp']['password'] = '-'
        return masked
    return ec


def _collect_subordinate_ids(db, manager_id: str) -> list:
    """按 supervisor_id 向下递归收集所有子孙用户 id（BFS 层序遍历）。"""
    result: list[str] = []
    queue = [manager_id]
    while queue:
        batch = list(queue)
        queue.clear()
        children = db.query(UserDB.id).filter(UserDB.supervisor_id.in_(batch)).all()
        child_ids = [c[0] for c in children]
        result.extend(child_ids)
        queue.extend(child_ids)
    return result


@router.get("/{username}/detail", response_model=UserDetail, summary="获取用户详细信息")
async def get_user_detail(
    username: str,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    user = get_user_with_roles(username, use_cache=False)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在"
        )
    
    return UserDetail(
        id=user['id'],
        username=user['username'],
        permissions=user['permissions'],
        roles=user['roles'],
        can_manage_knowledge_challenges=user.get('can_manage_knowledge_challenges', False),
        projectPermissions=user.get('projectPermissions', {}),
        name=user.get('name'),
        status=user.get('status', 'inactive'),
        usp_product_visible=user.get('usp_product_visible'),
        usp_product_access=user.get('usp_product_access', False),
        can_submit_usp_baseline=user.get('can_submit_usp_baseline', False),
        external_credentials=_mask_usp_password(user.get('external_credentials', {})),
        avatar_resource_id=user.get('avatar_resource_id'),
        company=user.get('company'),
        department=user.get('department'),
        # 1204：知识库入口按部门可见，前端靠 detail 的 department_id 判定；
        # 之前漏传导致除 admin/超管外所有人都看不到「数据资源 → 知识库」。
        department_id=user.get('department_id'),
        responsibility_modules=user.get('responsibility_modules', {}),
        job_level=user.get('job_level', 1),
        duty_text=user.get('duty_text'),
        supervisor_id=user.get('supervisor_id'),
    )

@router.put("/{username}", response_model=User)
async def update_user(
    username: str,
    user_data: UserUpdate,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    is_self = current_user['username'] == username
    can_manage_users = (
        'admin' in current_user.get('permissions', [])
        or has_permission_code(current_user, 'backend:user:base:write')
    )
    # 允许修改他人的条件：本人操作 / 拥有 admin 权限 / 拥有 backend:user:base:write 权限码
    if not is_self and not can_manage_users:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="没有权限更新该用户信息"
        )

    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在"
        )
    
    update_data = {}
    if 'usp_product_visible' in user_data.model_fields_set:
        if not can_manage_users:
            raise HTTPException(status_code=403, detail='没有权限修改 USP 产品可见性')
        update_data['usp_product_visible'] = user_data.usp_product_visible
    if user_data.password:
        update_data["password_hash"] = get_password_hash(user_data.password)
        # 管理员重置密码即解锁该账号的登录失败锁（ORS-1521 限流联动）
        rate_limit.clear_login_locks(user['username'])
    if user_data.permissions is not None:
        if "admin" not in current_user.get('permissions', []):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="没有权限修改权限"
            )
        update_data["permissions"] = user_data.permissions
    if user_data.name is not None:
        update_data["name"] = user_data.name
    if user_data.status is not None:
        update_data["status"] = user_data.status
    if user_data.external_credentials is not None:
        external_creds = user_data.external_credentials
        if "usp" in external_creds:
            # 个人中心编辑 USP 账户时，未提供的字段需保留旧值，避免只改用户名却把已存储的密码哈希清空
            existing_ec = user.get('external_credentials', {}) or {}
            existing_usp = existing_ec.get('usp', {}) or {}
            if not external_creds["usp"].get("username"):
                existing_username = existing_usp.get("username")
                if existing_username is not None:
                    external_creds["usp"]["username"] = existing_username
            new_password = external_creds["usp"].get("password")
            if new_password:  # 提供新明文密码 → 哈希后存储
                external_creds["usp"]["password"] = get_password_hash(new_password)
            elif "password" in existing_usp:  # 未提供新密码 → 保留旧密码哈希
                external_creds["usp"]["password"] = existing_usp["password"]
        # 写入前清洗 None 值，避免脏数据循环污染
        update_data["external_credentials"] = _normalize_external_credentials(external_creds)
    if user_data.avatar_resource_id is not None:
        update_data["avatar_resource_id"] = user_data.avatar_resource_id
    if user_data.responsibility_modules is not None:
        update_data["responsibility_modules"] = user_data.responsibility_modules
    if user_data.job_level is not None:
        update_data["job_level"] = user_data.job_level
    if user_data.duty_text is not None:
        update_data["duty_text"] = user_data.duty_text
    if user_data.supervisor_id is not None:
        update_data["supervisor_id"] = user_data.supervisor_id or None

    org_fields_supplied = user_data.company_id is not None or user_data.department_id is not None
    can_edit_org = (
        'admin' in current_user.get('permissions', [])
        or has_permission_code(current_user, ORG_WRITE_PERMISSION)
    )
    if org_fields_supplied and not is_self and not can_edit_org:
        raise HTTPException(status_code=403, detail='没有权限修改用户组织归属（公司/部门）')

    # 检测是否修改了 USP 密码（导出的 user_list 包含 USP 密码，变更需 bump 项目导出版本）
    usp_password_changed = False
    if user_data.external_credentials is not None:
        external_creds = user_data.external_credentials
        if "usp" in external_creds and external_creds["usp"].get("password"):
            usp_password_changed = True

    if org_fields_supplied:
        sync_db = db_manager.get_db()
        try:
            target_user = sync_db.query(UserDB).filter(UserDB.id == user['id']).first()
            if not target_user:
                raise HTTPException(status_code=404, detail="目标用户不存在")

            old_company_id, old_department_id = target_user.company_id, target_user.department_id
            new_company_id = (user_data.company_id or None) if user_data.company_id is not None else old_company_id
            new_department_id = (user_data.department_id or None) if user_data.department_id is not None else (
                old_department_id if new_company_id == old_company_id else None
            )
            org_changed = (new_company_id, new_department_id) != (old_company_id, old_department_id)

            if org_changed and new_company_id:
                comp = sync_db.query(Company).filter(Company.id == new_company_id).first()
                if not comp:
                    raise HTTPException(status_code=400, detail="目标公司不存在")
                if comp.status != 'approved':
                    raise HTTPException(status_code=400, detail=f"目标公司尚未审核通过（状态: {comp.status}）")
            if org_changed and new_department_id:
                dept = sync_db.query(Department).filter(Department.id == new_department_id).first()
                if not dept:
                    raise HTTPException(status_code=400, detail="目标部门不存在")
                if dept.status != 'approved':
                    raise HTTPException(status_code=400, detail=f"目标部门尚未审核通过（状态: {dept.status}）")
                if dept.company_id != new_company_id:
                    raise HTTPException(
                        status_code=400,
                        detail=f"所选部门「{dept.name}」所属公司与目标公司不一致"
                    )
                if is_self and not can_edit_org:
                    usp_org = resolve_usp_organization(sync_db)
                    if _department_requires_join_approval(dept, usp_org.department_id if usp_org else None):
                        raise HTTPException(status_code=403, detail=f'加入「{dept.name}」需要提交申请')
            if org_changed and is_self and not can_edit_org and is_usp_org_reference_user(target_user.id):
                raise HTTPException(status_code=403, detail='该账号变更组织会调整 USP 授权范围，请联系组织管理员')

            if update_data and not db_manager.update_user(user['id'], **update_data):
                raise HTTPException(status_code=500, detail='更新用户失败')

            if org_changed:
                target_user.company_id = new_company_id
                target_user.department_id = new_department_id

                subordinate_ids = []
                job_level = user_data.job_level if user_data.job_level is not None else target_user.job_level
                if not is_self and (job_level or 1) >= 2:
                    subordinate_ids = _collect_subordinate_ids(sync_db, target_user.id)
                    if subordinate_ids:
                        sync_db.query(UserDB).filter(UserDB.id.in_(subordinate_ids)).update({
                            UserDB.company_id: new_company_id,
                            UserDB.department_id: new_department_id,
                        }, synchronize_session=False)

                sync_db.commit()
                from app.services.permission_service import invalidate_user_roles_cache
                from app.services.user_service import UserService
                invalidate_user_roles_cache()
                UserService.invalidate_cache()
                logger.info(
                    '[组织归属] 修改用户 %s (%s→%s, %s→%s), 级联 %d 人',
                    username, old_company_id, new_company_id,
                    old_department_id, new_department_id, len(subordinate_ids)
                )
        except HTTPException:
            sync_db.rollback()
            raise
        except Exception as e:
            sync_db.rollback()
            logger.error(f"级联更新组织归属失败: {e}", exc_info=True)
            raise HTTPException(status_code=500, detail=f"组织归属更新失败: {str(e)}")
        finally:
            sync_db.close()
    elif not db_manager.update_user(user['id'], **update_data):
        raise HTTPException(status_code=500, detail='更新用户失败')

    if usp_password_changed:
        from app.modules.admin.services.project_service import project_service
        project_service.bump_export_version_for_user(user['id'])
        # USP 密码即网页登录凭据（ORS-948 之后的登录口径），变更同样清除登录失败锁
        rate_limit.clear_login_locks(user['username'])

    updated_user = db_manager.get_user(username)
    return User(
        id=updated_user['id'],
        username=updated_user['username'],
        permissions=updated_user['permissions'],
        roles=user.get('roles', {}),
        name=updated_user.get('name'),
        status=updated_user.get('status', 'inactive'),
        usp_product_visible=updated_user.get('usp_product_visible'),
        usp_product_access=updated_user.get('usp_product_access', False),
        can_submit_usp_baseline=updated_user.get('can_submit_usp_baseline', False),
        external_credentials=_mask_usp_password(updated_user.get('external_credentials', {})),
        avatar_resource_id=updated_user.get('avatar_resource_id'),
        company_id=updated_user.get('company_id'),
        department_id=updated_user.get('department_id'),
        company=updated_user.get('company'),
        department=updated_user.get('department'),
        responsibility_modules=updated_user.get('responsibility_modules', {}),
        job_level=updated_user.get('job_level', 1),
        duty_text=updated_user.get('duty_text'),
        supervisor_id=updated_user.get('supervisor_id'),
    )

@router.delete("/{username}", response_model=SuccessResponse)
async def delete_user(
    username: str,
    current_user: Dict[str, Any] = require_permission("backend:user:base:delete")
):
    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在"
        )
    
    if user['username'] == current_user['username']:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能删除自己的账号"
        )
    
    success = db_manager.delete_user(user['id'])
    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="删除用户失败"
        )
    
    return SuccessResponse(message=f"用户 {username} 已删除")

@router.post("/{username}/roles", response_model=SuccessResponse, summary="为用户批量分配角色")
async def assign_role(
    username: str,
    role_data: RoleAssignment,
    current_user: Dict[str, Any] = require_permission("backend:user:role_project:write")
):
    # 防御：strip 掉 project_id 两端空白，避免 URL 编码残留 / 前端拼串错误
    project_id = role_data.project_id.strip() if role_data.project_id else role_data.project_id
    if project_id != role_data.project_id:
        logger.warning(f"[assign_role] project_id 含空白字符，已 strip: raw={role_data.project_id!r} → cleaned={project_id!r}")

    logger.info(f"[assign_role] 开始: username={username!r} project_id={project_id!r} role_ids={role_data.role_ids!r} report_to_id={role_data.report_to_id!r}")

    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    if not db_manager.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    
    if not role_data.role_ids:
        raise HTTPException(status_code=400, detail="角色ID列表不能为空")
    
    try:
        assigned_count = 0
        for role_id in role_data.role_ids:
            role_id = role_id.strip()
            role = db_manager.get_role(role_id)
            if not role:
                raise HTTPException(status_code=404, detail=f"角色 {role_id} 不存在")
            
            # build_upr_id 内部已做 strip + 长度兜底裁剪
            user_project_role_id = build_upr_id(user['id'], project_id, role_id)
            
            success = db_manager.add_user_project_role(
                user_project_role_id, 
                user['id'], 
                project_id, 
                role_id,
                report_to_id=role_data.report_to_id
            )
            if success:
                assigned_count += 1
        
        # 只要有角色被成功分配，就需要 bump 授权包版本（用 strip 后的 project_id）
        if assigned_count > 0:
            from app.modules.admin.services.project_service import project_service
            project_service.bump_export_version_for_user(user['id'])
            project_service.bump_export_version(project_id)
            logger.info(f"[assign_role] ✅ 分配完成: username={username!r} project_id={project_id!r} 新增 {assigned_count} 个角色，已 bump 版本")
        else:
            logger.info(f"[assign_role] 完成但无新增: username={username!r} project_id={project_id!r} (可能全部已存在)")

        return SuccessResponse(message=f"成功分配 {assigned_count} 个角色")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"角色分配失败: {str(e)}")

@router.post("/{username}/roles/remove", response_model=SuccessResponse, summary="批量删除用户在特定项目中的角色")
async def remove_user_roles_batch(
    username: str,
    role_data: RoleBatchRemoval,
    current_user: Dict[str, Any] = require_permission("backend:user:role_project:write")
):
    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    if not role_data.role_ids:
        raise HTTPException(status_code=400, detail="角色ID列表不能为空")
    
    try:
        removed_count = 0
        for role_id in role_data.role_ids:
            success = db_manager.remove_user_project_role(
                user['id'], 
                role_data.project_id, 
                role_id
            )
            if success:
                removed_count += 1
        
        return SuccessResponse(message=f"成功移除用户在项目中的{removed_count}个角色")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"批量移除角色失败: {str(e)}")

@router.get("/{username}/reporters", response_model=List[Dict[str, Any]], summary="获取用户在项目中的所有层级汇报人")
async def get_user_reporters(
    username: str,
    project_id: str = Query(..., description="项目ID"),
    current_user: Dict[str, Any] = require_permission("backend:user:base:read")
):
    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    
    if not db_manager.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    
    reporters = db_manager.get_all_reporters(username, project_id)
    
    return reporters

@router.post("/{username}/uspinfo", response_model=User)
async def update_user_uspinfo(
    username: str,
    user_data: UserUpdate,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    if current_user['username'] != username and "admin" not in current_user.get('permissions', []):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="没有权限更新该用户信息"
        )

    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="用户不存在"
        )
    
    update_data = {}
    usp_password = None
    if user_data.name is not None:
        update_data["name"] = user_data.name
        usp_name = chinese_to_pinyin(user_data.name)
        
        db = db_manager.get_db()
        try:
            unique_usp_name = check_and_generate_unique_usp_name(db, usp_name, exclude_user_id=user['id'])
            
            usp_password = generate_password(unique_usp_name)
            usp_password_hash = get_password_hash(usp_password)
            data = {"usp":{
            "username": unique_usp_name,
            "password": usp_password_hash
            }}
            update_data["external_credentials"] = data
        finally:
            db.close()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="姓名不能为空"
        )
    
    success = db_manager.update_user(user['id'], **update_data)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="更新用户失败"
        )

    # USP 账户重建（用户名 + 密码都刷新），需 bump 所属项目的授权包版本
    from app.modules.admin.services.project_service import project_service
    project_service.bump_export_version_for_user(user['id'])

    updated_user = db_manager.get_user(username)
    external_credentials = updated_user.get('external_credentials', {})
    if 'usp' in external_credentials and usp_password:
        external_credentials['usp']['password'] = usp_password
    external_credentials = _normalize_external_credentials(external_credentials)
    return User(
        id=updated_user['id'],
        username=updated_user['username'],
        permissions=updated_user['permissions'],
        roles=user.get('roles', {}),
        name=updated_user.get('name'),
        status=updated_user.get('status', 'inactive'),
        external_credentials=external_credentials,
        avatar_resource_id=updated_user.get('avatar_resource_id'),
        usp_product_visible=updated_user.get('usp_product_visible'),
        usp_product_access=updated_user.get('usp_product_access', False),
        can_submit_usp_baseline=updated_user.get('can_submit_usp_baseline', False),
    )


@router.get("/by-department", summary="按部门拉取用户列表（供「按组织批量分配项目角色」使用）")
async def get_users_by_department(
    department_id: str = Query(..., description="部门 ID"),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """返回指定部门下所有用户的轻量信息：id / username / name / company_id / department_id / USP 是否已配置。
    不做权限过滤（部门主数据是全局共享主数据），仅做登录拦截。"""
    dept_id = (department_id or '').strip()
    if not dept_id:
        raise HTTPException(status_code=400, detail="department_id 不能为空")

    db = db_manager.get_db()
    try:
        from sqlalchemy import text as sa_text
        # 同时抓 USP 配置状态（JSON_EXTRACT 返回字符串或 NULL）
        sql = sa_text("""
            SELECT id, username, name, company_id, department_id,
                   JSON_UNQUOTE(JSON_EXTRACT(external_credentials, '$.usp.username')) AS usp_username,
                   JSON_UNQUOTE(JSON_EXTRACT(external_credentials, '$.usp.password')) AS usp_password
            FROM users
            WHERE department_id = :dept_id
        """)
        rows = db.execute(sql, {"dept_id": dept_id}).mappings().all()
        result = []
        for r in rows:
            usp_username = (r["usp_username"] or "").strip() if r["usp_username"] else ""
            usp_password = r["usp_password"] or ""
            result.append({
                "id": r["id"],
                "username": r["username"],
                "name": r["name"] or r["username"],
                "company_id": r["company_id"],
                "department_id": r["department_id"],
                "usp_configured": bool(usp_username and usp_password),
            })
        logger.info(f"[by-department] dept_id={dept_id!r} 返回 {len(result)} 个用户")
        return result
    finally:
        db.close()


@router.post("/project/assign-roles", response_model=SuccessResponse, summary="为项目批量分配用户角色和汇报人")
async def batch_assign_project_roles(
    role_data: ProjectUserRoleAssignment,
    current_user: Dict[str, Any] = require_permission("backend:user:role_project:write")
):
    raw_project_id = role_data.project_id
    project_id = role_data.project_id.strip() if role_data.project_id else None
    if raw_project_id and raw_project_id != project_id:
        logger.warning(f"[batch_assign] project_id 含空白字符，已 strip: raw={raw_project_id!r} → cleaned={project_id!r}")

    logger.info(f"[batch_assign] 开始: project_id={project_id!r} 共 {len(role_data.organization_ids or [])} 条")
    
    if project_id and not db_manager.get_project(project_id):
        raise HTTPException(status_code=404, detail="项目不存在")
    
    if not role_data.organization_ids:
        raise HTTPException(status_code=400, detail="用户列表不能为空")
    
    try:
        roles_data = []
        affected_user_ids: set = set()
        for item in role_data.organization_ids:
            if "user_name" not in item or "role_id" not in item:
                raise HTTPException(status_code=400, detail="用户列表项必须包含 user_name 和 role_id")
            
            user = db_manager.get_user(item["user_name"].strip())
            if not user:
                raise HTTPException(status_code=404, detail=f"用户 {item['user_name']} 不存在")
            
            role_id = item["role_id"].strip()
            role = db_manager.get_role(role_id)
            if not role:
                raise HTTPException(status_code=404, detail=f"角色 {role_id} 不存在")
            
            # build_upr_id 内部已做 strip + None → "global" 处理 + 长度兜底
            user_project_role_id = build_upr_id(user['id'], project_id, role_id)

            # report_to_id 前端传的是 username，需解析为 user_id 以满足外键约束 ForeignKey('users.id')
            report_to_username = (item.get("report_to_id") or "").strip()
            report_to_id = None
            if report_to_username:
                superior = db_manager.get_user(report_to_username)
                if not superior:
                    raise HTTPException(status_code=404, detail=f"上级用户 {report_to_username} 不存在")
                report_to_id = superior['id']

            roles_data.append({
                "id": user_project_role_id,
                "user_id": user['id'],
                "project_id": project_id,
                "role_id": role_id,
                "report_to_id": report_to_id,
            })
            affected_user_ids.add(user['id'])

        # 每行独立事务：要么全部成功，要么部分成功 + RuntimeError（附带 success_count）
        try:
            assigned_count = db_manager.batch_add_user_project_roles(roles_data)
        except RuntimeError as batch_err:
            # 部分成功 → 也需要 bump 版本号
            assigned_count = getattr(batch_err, 'success_count', 0)
            logger.warning(f"[batch_assign] ⚠️ 部分成功: project_id={project_id!r} 成功={assigned_count} 错误详情={batch_err}")
            if assigned_count > 0 and project_id:
                from app.modules.admin.services.project_service import project_service
                project_service.bump_export_version(project_id)
                for uid in affected_user_ids:
                    project_service.bump_export_version_for_user(uid)
            # 返回混合状态：前端可看到成功数和失败详情
            raise HTTPException(
                status_code=207,  # Multi-Status
                detail=f"批量分配部分完成: {batch_err}"
            ) from batch_err

        # 全部成功 → bump 授权包版本
        if assigned_count > 0:
            from app.modules.admin.services.project_service import project_service
            if project_id:
                project_service.bump_export_version(project_id)
            for uid in affected_user_ids:
                project_service.bump_export_version_for_user(uid)
            logger.info(f"[batch_assign] ✅ 全部成功: project_id={project_id!r} 新增 {assigned_count} 个角色，已 bump 版本")

            # ── 可选：发送"账号授权通过提醒"微信模板消息（模板 12）
            # 由前端 TaskDetailPage 审核通过时触发（send_notify=true）
            # ProjectPeople 手动分配不传或传 false → 不发，避免干扰
            if role_data.send_notify:
                try:
                    from app.utils.notification_utils import NotificationUtils
                    from app.core.database import db_manager as _dbm

                    project_display = (
                        role_data.notify_project_name
                        or role_data.notify_project_code
                        or project_id
                        or "项目"
                    )
                    logger.info(f"[batch_assign] 📨 send_notify=true → 准备推送授权提醒，project={project_display}")

                    notified = []
                    for item in role_data.organization_ids:
                        user_name = item.get("user_name", "").strip()
                        if not user_name:
                            continue
                        u = _dbm.get_user(user_name)
                        if not u:
                            logger.warning(f"[batch_assign] send_notify 跳过: 用户 {user_name} 不存在")
                            continue
                        open_id = u.get("id", "").strip()
                        if not open_id:
                            logger.warning(f"[batch_assign] send_notify 跳过: 用户 {user_name}({u.get('name')}) 无 openid")
                            continue
                        success, _ = NotificationUtils.send_project_join_approved_notification(
                            open_id, project_display, ticket_id=role_data.notify_ticket_id
                        )
                        if success:
                            notified.append(user_name)

                    if notified:
                        logger.info(f"[batch_assign] 📨 授权提醒推送汇总: 成功 {len(notified)} 人 {notified}")
                except Exception as notify_setup_err:
                    logger.warning(f"[batch_assign] send_notify 初始化失败（不阻塞主流程）: {notify_setup_err}")
        else:
            logger.info(f"[batch_assign] 完成但无新增: project_id={project_id!r} (可能全部已存在)")

        scope = f"项目 {project_id}" if project_id else "全局"
        return SuccessResponse(message=f"成功为{scope}分配 {assigned_count} 个用户角色")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"角色分配失败: {str(e)}")

@router.delete("/project/role", response_model=SuccessResponse, summary="移除用户在项目中的角色绑定")
async def remove_user_project_role(
    user_id: str = Query(..., description="用户ID"),
    project_id: str = Query(..., description="项目ID（全局角色传 global）"),
    role_id: str = Query(..., description="角色ID"),
    current_user: Dict[str, Any] = require_permission("backend:user:role_project:write")
):
    # 'global' 是列表接口的占位值，底层存储用 None
    actual_project_id = None if project_id == 'global' else project_id
    if not db_manager.remove_user_project_role(user_id, actual_project_id, role_id):
        raise HTTPException(status_code=500, detail="移除用户项目角色失败")
    return SuccessResponse(message="已移除用户项目角色")

@router.post("/migrate-user", response_model=SuccessResponse, summary="迁移用户数据并删除源用户")
async def migrate_user(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = require_permission("backend:user:base:write")
):
    """迁移用户数据：
    入参 source_user_id（A用户）和 target_user_id（B用户）。
    1. 将assigned_to为A用户username的task改为B用户的username
    2. 将A用户的 department / responsibility_modules / job_level / duty_text 字段拷贝给B用户
    3. 删除A用户
    """
    source_user_id = payload.get("source_user_id")
    target_user_id = payload.get("target_user_id")

    if not source_user_id or not target_user_id:
        raise HTTPException(status_code=400, detail="source_user_id 和 target_user_id 不能为空")
    if source_user_id == target_user_id:
        raise HTTPException(status_code=400, detail="源用户和目标用户不能相同")

    db = db_manager.get_db()
    try:
        # 1. 查询A用户和B用户
        user_a = db.query(UserDB).filter(UserDB.id == source_user_id).first()
        user_b = db.query(UserDB).filter(UserDB.id == target_user_id).first()

        if not user_a:
            raise HTTPException(status_code=404, detail=f"源用户不存在: {source_user_id}")
        if not user_b:
            raise HTTPException(status_code=404, detail=f"目标用户不存在: {target_user_id}")

        # 2. 查询 assigned_to / created_by 为 A 的 username 或 id 的 tasks，迁到 B 的 users.id
        identity_a = [x for x in (user_a.username, user_a.id) if x]
        tasks_to_migrate = db.query(Task).filter(
            Task.assigned_to.in_(identity_a)
        ).all()
        created_to_migrate = db.query(Task).filter(
            Task.created_by.in_(identity_a)
        ).all()

        migrated_count = 0
        if tasks_to_migrate:
            for task in tasks_to_migrate:
                task.assigned_to = user_b.id
            migrated_count = len(tasks_to_migrate)
        created_migrated = 0
        if created_to_migrate:
            for task in created_to_migrate:
                task.created_by = user_b.id
            created_migrated = len(created_to_migrate)

        # 3. 将A用户的字段拷贝给B用户
        fields_copied = {}
        if user_a.department:
            user_b.department = user_a.department
            fields_copied["department"] = True
        if user_a.responsibility_modules:
            user_b.responsibility_modules = user_a.responsibility_modules
            fields_copied["responsibility_modules"] = True
        if user_a.job_level:
            user_b.job_level = user_a.job_level
            fields_copied["job_level"] = True
        if user_a.duty_text:
            user_b.duty_text = user_a.duty_text
            fields_copied["duty_text"] = True

        # 4. 迁移A用户的项目角色关联：
        #    a) user_id 为 A 的行（A 在各项目中的角色）→ 迁移到 B
        #       使用 INSERT ... ON DUPLICATE KEY UPDATE 处理 (user_id, project_id, role_id) 唯一约束冲突：
        #       若 B 已有相同 (project_id, role_id) 的角色行，则合并（用 A 的 report_to_id 补充），否则插入新行。
        #       注意：需在 DB 层存在 (user_id, project_id, role_id) 唯一索引，ON DUPLICATE KEY 才会触发合并。
        #    b) report_to_id 为 A 的行（原本向 A 汇报的人）→ 更新为 B 的 id
        a_role_rows = db.execute(
            user_project_roles.select().where(
                user_project_roles.c.user_id == source_user_id
            )
        ).fetchall()

        role_rows_migrated = 0   # 新插入到 B 的行数
        role_rows_merged = 0     # 合并到 B 已有行的数量
        for row in a_role_rows:
            new_id = str(uuid.uuid4())
            result = db.execute(
                text("""
                    INSERT INTO user_project_roles (id, user_id, project_id, role_id, report_to_id)
                    VALUES (:id, :user_id, :project_id, :role_id, :report_to_id)
                    ON DUPLICATE KEY UPDATE
                        report_to_id = COALESCE(VALUES(report_to_id), report_to_id)
                """),
                {
                    "id": new_id,
                    "user_id": target_user_id,
                    "project_id": row.project_id,
                    "role_id": row.role_id,
                    "report_to_id": row.report_to_id,
                }
            )
            # MySQL ON DUPLICATE KEY UPDATE: rowcount=1 → 新插入, 2 → 更新已有行, 0 → 无变化
            if result.rowcount == 1:
                role_rows_migrated += 1
            else:
                role_rows_merged += 1

        # 删除 A 的原始角色行（已迁移到 B 或合并到 B 已有行）
        db.execute(
            user_project_roles.delete().where(
                user_project_roles.c.user_id == source_user_id
            )
        )

        report_to_result = db.execute(
            user_project_roles.update().where(
                user_project_roles.c.report_to_id == source_user_id
            ).values(report_to_id=target_user_id)
        )
        report_to_rows_migrated = report_to_result.rowcount

        # 5. 删除A用户
        db.delete(user_a)
        db.commit()

        # 迁移会拷贝部门/模块等画像字段，通知 AI 失效派单画像缓存
        if fields_copied:
            _notify_ai_personnel_reload()

        return SuccessResponse(
            message=f"成功迁移用户 {user_a.username} → {user_b.username}，"
                    f"迁移处理人任务 {migrated_count} 个、提单人任务 {created_migrated} 个，拷贝字段 {len(fields_copied)} 项，"
                    f"迁移项目角色 {role_rows_migrated} 项、合并 {role_rows_merged} 项、"
                    f"汇报关系 {report_to_rows_migrated} 项，已删除源用户"
        )

    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        print(f"迁移用户失败:{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"迁移用户失败: {str(e)}"
        )
    finally:
        db.close()


@router.post(
    "/{username}/auto-hook-subordinates",
    response_model=SuccessResponse,
    summary="自动挂靠：将同公司同部门的其他用户挂到该部门管理员名下（设置 supervisor_id）",
)
async def auto_hook_subordinates_to_manager(
    username: str,
    current_user: Dict[str, Any] = require_permission("backend:user:base:write"),
):
    """将指定管理员（需有部门）的同公司+同部门用户，批量设置为其下级。
    - 跳过管理员本人
    - 跳过 supervisor_id 已是该管理员的用户（避免无意义 UPDATE）
    - 返回：本部门总人数 / 实际被更新的人数
    """
    db = db_manager.get_db()
    try:
        # 1. 取管理员并校验有部门
        manager = db.query(UserDB).filter(UserDB.username == username).first()
        if not manager:
            raise HTTPException(status_code=404, detail="管理员用户不存在")
        if not getattr(manager, "company_id", None) or not getattr(manager, "department_id", None):
            raise HTTPException(status_code=400, detail="该用户未分配公司/部门，无法作为部门管理员挂靠下级")

        # 2. 查同公司+同部门所有用户（含管理员本人）
        same_dept_users = db.query(UserDB).filter(
            UserDB.company_id == manager.company_id,
            UserDB.department_id == manager.department_id,
        ).all()
        total_in_dept = len(same_dept_users)

        # 3. 过滤出需要更新的：非本人 且 supervisor_id 不是本人
        to_update = [
            u for u in same_dept_users
            if u.id != manager.id and u.supervisor_id != manager.id
        ]

        for u in to_update:
            u.supervisor_id = manager.id

        updated_count = len(to_update)
        if updated_count > 0:
            db.commit()
            from app.services.user_service import UserService
            UserService.invalidate_cache()

        manager_name = getattr(manager, "name", None) or username
        return SuccessResponse(
            message=f"已将「{manager_name}」同部门人员批量挂靠到其名下：部门共 {total_in_dept} 人，本次更新 {updated_count} 人"
        )
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        print(f"自动挂靠失败:{traceback.format_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"自动挂靠失败: {str(e)}"
        )
    finally:
        db.close()


# ── 邀请码管理（ORS-1250 网页版邀请码注册）────────────────────────────

class InviteCreateRequest(BaseModel):
    """批量生成邀请码。max_uses>1 适合「一个客户公司一个码给多人用」。"""
    count: int = Field(1, ge=1, le=20, description="一次生成几张")
    max_uses: int = Field(1, ge=1, le=100, description="每张码最多使用次数")
    expires_days: Optional[int] = Field(None, ge=1, le=365, description="有效期（天，空=永不过期）")
    project_id: Optional[str] = Field(None, max_length=64, description="注册后自动加入的项目（可空）")
    note: str = Field("", max_length=255, description="备注（发给谁）")


def _gen_invite_code() -> str:
    """ORS-XXXX-XXXX：Crockford 风格字母数字（去 0O1IL），8 位随机约 2^40 组合。"""
    alphabet = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
    raw = "".join(secrets.choice(alphabet) for _ in range(8))
    return f"ORS-{raw[:4]}-{raw[4:]}"


@router.get("/invites", summary="邀请码列表")
def list_invites(current_user: Dict[str, Any] = require_permission("backend:user:base:read")):
    from app.core.db import SessionLocal
    from app.models.identity import RegisterInvite
    db = SessionLocal()
    try:
        rows = db.query(RegisterInvite).order_by(RegisterInvite.id.desc()).limit(200).all()
        now = datetime.utcnow()
        return [
            {
                "id": r.id,
                "code": r.code,
                "note": r.note,
                "project_id": r.project_id,
                "max_uses": r.max_uses,
                "used_count": r.used_count,
                "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                "is_active": bool(r.is_active),
                "status": ("停用" if not r.is_active else ("已过期" if (r.expires_at and r.expires_at < now) else ("已用尽" if r.used_count >= r.max_uses else "有效"))),
                "created_by": r.created_by,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
    finally:
        db.close()


@router.post("/invites", summary="批量生成邀请码")
def create_invites(
    req: InviteCreateRequest,
    current_user: Dict[str, Any] = require_permission("backend:user:base:write"),
):
    from app.core.db import SessionLocal
    from app.models.identity import RegisterInvite
    db = SessionLocal()
    codes: List[str] = []
    try:
        expires_at = None
        if req.expires_days:
            expires_at = datetime.utcnow() + timedelta(days=req.expires_days)
        creator = current_user.get("username") or current_user.get("id") or ""
        for _ in range(req.count):
            code = _gen_invite_code()
            while db.query(RegisterInvite).filter(RegisterInvite.code == code).first():
                code = _gen_invite_code()
            db.add(RegisterInvite(
                code=code, note=req.note or None, project_id=req.project_id or None,
                max_uses=req.max_uses, expires_at=expires_at, created_by=creator,
                created_at=datetime.utcnow(), is_active=1,
            ))
            codes.append(code)
        db.commit()
        logger.info(f"[invites] {creator} 生成 {len(codes)} 张邀请码 project={req.project_id!r} max_uses={req.max_uses}")
        return {"code": 200, "message": "已生成", "codes": codes}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"[invites] 生成失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="生成失败，请稍后再试")
    finally:
        db.close()


@router.delete("/invites/{invite_id}", summary="停用邀请码（软删留审计）")
def deactivate_invite(
    invite_id: int,
    current_user: Dict[str, Any] = require_permission("backend:user:base:write"),
):
    from app.core.db import SessionLocal
    from app.models.identity import RegisterInvite
    db = SessionLocal()
    try:
        updated = (
            db.query(RegisterInvite)
            .filter(RegisterInvite.id == invite_id, RegisterInvite.is_active == 1)
            .update({"is_active": 0}, synchronize_session=False)
        )
        db.commit()
        if updated == 0:
            raise HTTPException(status_code=404, detail="邀请码不存在或已停用")
        return {"code": 200, "message": "已停用"}
    finally:
        db.close()
