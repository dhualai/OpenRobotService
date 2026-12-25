"""用户契约（Pydantic）。"""
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, EmailStr

# 责任模块：旧单责任树口径的兼容字段，目标结构 {产品: {界面: [功能]}}。
# 兼容旧两层 {产品: [模块]} 与旧扁平列表；故类型用宽松 Dict[str, Any]，
# 避免 Pydantic 对嵌套值严格校验而拒绝历史数据。
ResponsibilityModules = Dict[str, Any]

class UserBase(BaseModel):
    username: str
    name: Optional[str] = None
    status: Optional[str] = "inactive"
    avatar_resource_id: Optional[int] = None
    usp_product_visible: Optional[bool] = None

class UserCreate(UserBase):
    user_id: Optional[str] = None
    password: str
    permissions: List[str] = []
    name: Optional[str] = None
    status: Optional[str] = "inactive"
    external_credentials: Optional[Dict[str, Dict[str, Any]]] = {}
    company: Optional[str] = None
    department: Optional[str] = None
    company_id: Optional[str] = None
    department_id: Optional[str] = None
    responsibility_modules: Optional[ResponsibilityModules] = None
    job_level: Optional[int] = 1
    duty_text: Optional[str] = None
    supervisor_id: Optional[str] = None

class UserUpdate(BaseModel):
    usp_product_visible: Optional[bool] = None
    password: Optional[str] = None
    permissions: Optional[List[str]] = None
    name: Optional[str] = None
    status: Optional[str] = None
    external_credentials: Optional[Dict[str, Dict[str, Any]]] = None
    avatar_resource_id: Optional[int] = None
    company: Optional[str] = None
    department: Optional[str] = None
    company_id: Optional[str] = None
    department_id: Optional[str] = None
    responsibility_modules: Optional[ResponsibilityModules] = None
    job_level: Optional[int] = None
    duty_text: Optional[str] = None
    supervisor_id: Optional[str] = None

class UserInDB(UserBase):
    id: str
    hashed_password: str
    permissions: List[str]
    roles: Dict[str, List[str]] = {}
    name: Optional[str] = None
    status: str = "inactive"
    external_credentials: Dict[str, Dict[str, Any]] = {}
    company: Optional[str] = None
    department: Optional[str] = None
    company_id: Optional[str] = None
    department_id: Optional[str] = None
    responsibility_modules: Optional[ResponsibilityModules] = None
    job_level: Optional[int] = 1
    duty_text: Optional[str] = None
    supervisor_id: Optional[str] = None
    class Config:
        from_attributes = True

class User(UserBase):
    usp_product_access: bool = False
    can_submit_usp_baseline: bool = False
    id: str
    permissions: List[str]
    roles: Dict[str, List[str]] = {}
    projectPermissions: Dict[str, Dict[str, List[str]]] = {}
    name: Optional[str] = None
    status: str = "inactive"
    external_credentials: Dict[str, Dict[str, Any]] = {}
    company: Optional[str] = None
    department: Optional[str] = None
    company_id: Optional[str] = None
    department_id: Optional[str] = None
    responsibility_modules: Optional[ResponsibilityModules] = None
    job_level: Optional[int] = 1
    duty_text: Optional[str] = None
    supervisor_id: Optional[str] = None
    # 微信关注时间（user_info 快照里该 openid 的 subscribe_time，秒级 Unix 时间戳）。
    # 仅用户管理列表（GET /admin/users/）填充；无微信关系/无快照的数据行为 None。
    subscribe_time: Optional[int] = None
    # 用户在项目中的角色关系（含汇报人 report_to_id），用于前端构建汇报树
    project_role_relations: List[Dict[str, Any]] = []
    class Config:
        from_attributes = True

class UserDetail(User):
    can_view_knowledge_contribution: bool = True
    can_manage_knowledge_challenges: bool = False

    class Config:
        from_attributes = True

class UserLogin(BaseModel):
    username: str
    password: str
