import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, false, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.identity import UserDB
from app.models.organization import Company, Department

USP_PRODUCT_NAME = "USP产品"
USP_PRODUCT_CODE = "000"
USP_BASELINE_TICKET_TYPES = ("requirement", "fix")
# USP 版本参与人员中属于「研发」的角色（含历史一级分组角色名）。
USP_TICKET_SUBMITTER_ROLES = ("研发", "前端", "后端", "算法", "数据")
# USP 产品的需求单与 Bug 单（含版本待定的 feature/bug 与入基线的 requirement/fix）。
USP_DEVELOPER_TICKET_TYPES = ("bug", "fix", "feature", "requirement")
USP_DEVELOPER_REQUIRED_MESSAGE = "USP 产品的需求单和 Bug 单仅限 USP 研发人员提交"

_VERSION_RE = re.compile(r"[vV]?(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class UspOrganization:
    company_id: str
    department_id: str
    department_name: str


def is_usp_org_reference_user(user_id: str | None) -> bool:
    return bool(user_id) and user_id == settings.USP_ORG_REFERENCE_USER_ID


def _reference_org_query():
    reference_user_id = settings.USP_ORG_REFERENCE_USER_ID
    if not reference_user_id:
        return None
    return (
        select(UserDB.id.label("user_id"), Company.id.label("company_id"),
               Department.id.label("department_id"), Department.name.label("department_name"))
        .select_from(UserDB)
        .join(Company, Company.id == UserDB.company_id)
        .join(Department, and_(Department.id == UserDB.department_id, Department.company_id == Company.id))
        .where(UserDB.id == reference_user_id, UserDB.status == "active",
               Company.status == "approved", Department.status == "approved")
    )


def _reference_org(row) -> UspOrganization | None:
    if row is None or not is_usp_org_reference_user(row.user_id):
        return None
    return UspOrganization(row.company_id, row.department_id, row.department_name)


def resolve_usp_organization(db: Session, *, lock: bool = False) -> UspOrganization | None:
    query = _reference_org_query()
    if query is None:
        return None
    if lock:
        query = query.with_for_update()
    return _reference_org(db.execute(query).first())


def usp_member_filter(org: UspOrganization | None):
    if org is None:
        return false()
    return and_(UserDB.status == "active", UserDB.company_id == org.company_id,
                UserDB.department_id == org.department_id)


def eligible_usp_member_ids(db: Session, user_ids: set[str]) -> set[str]:
    if not user_ids:
        return set()
    org = resolve_usp_organization(db, lock=True)
    if org is None:
        return set()
    query = (select(UserDB.id).where(UserDB.id.in_(user_ids), usp_member_filter(org))
             .order_by(UserDB.id).with_for_update())
    return set(db.scalars(query))


def _field(user: Any, name: str):
    return user.get(name) if isinstance(user, dict) else getattr(user, name, None)


def is_usp_org_member(user: Any, org: UspOrganization | None) -> bool:
    return (org is not None and _field(user, "status") == "active"
            and _field(user, "company_id") == org.company_id
            and _field(user, "department_id") == org.department_id)


def has_usp_product_access(user: Any, org: UspOrganization | None) -> bool:
    if _field(user, 'status') != 'active':
        return False
    if _field(user, 'username') == 'admin':
        return True
    override = _field(user, 'usp_product_visible')
    if override is not None:
        return override is True
    return is_usp_org_member(user, org)


async def can_submit_usp_baseline(db: AsyncSession, user: Any) -> bool:
    """Apply current product access from the database, not cached token claims."""
    user_id = _field(user, "id") or _field(user, "user_id")
    if not user_id:
        return False
    query = _reference_org_query()
    org = _reference_org((await db.execute(query)).first()) if query is not None else None
    current = (await db.execute(select(
        UserDB.username, UserDB.status, UserDB.company_id, UserDB.department_id, UserDB.usp_product_visible,
    ).where(UserDB.id == user_id))).first()
    return has_usp_product_access(current, org)


def _ticket_type_value(ticket_type: Any) -> str:
    return str(getattr(ticket_type, 'value', ticket_type) or '').strip().lower()


def is_usp_product_project(project_name: Any, project_id: Any = None) -> bool:
    return (str(project_name or '').strip() == USP_PRODUCT_NAME
            or str(project_id or '').strip() == USP_PRODUCT_CODE)


def is_usp_baseline_ticket(project_name: Any, project_id: Any, ticket_type: Any) -> bool:
    """USP产品 的入基线需求（requirement）/ 基线缺陷（fix）工单。"""
    return (is_usp_product_project(project_name, project_id)
            and _ticket_type_value(ticket_type) in USP_BASELINE_TICKET_TYPES)


def is_usp_requirement_or_bug_ticket(project_name: Any, project_id: Any, ticket_type: Any) -> bool:
    """USP产品 的需求单 / Bug 单（含版本待定的 feature/bug 与基线 requirement/fix）。"""
    return (is_usp_product_project(project_name, project_id)
            and _ticket_type_value(ticket_type) in USP_DEVELOPER_TICKET_TYPES)


def _usp_version_key(version_id: Any) -> tuple[int, int, int] | None:
    match = _VERSION_RE.fullmatch(str(version_id or "").strip())
    if not match:
        return None
    parts = tuple(int(part) for part in match.groups())
    return parts if parts[1] < 12 else None  # type: ignore[return-value]


def _canonical_usp_version(version_id: Any) -> str | None:
    parts = _usp_version_key(version_id)
    return ".".join(map(str, parts)) if parts else None


def _latest_usp_version_id(version_ids) -> str | None:
    """取后台已维护的最新 USP 版本（版本参与人员随继承同步到当前/未来版本）。"""
    best: tuple[tuple[int, int, int], str] | None = None
    for version_id in version_ids:
        parts = _usp_version_key(version_id)
        if not parts:
            continue
        canonical = ".".join(map(str, parts))
        key = (parts, canonical)
        if best is None or key > best:
            best = key
    return best[1] if best else None


def usp_developer_user_ids(db: Session) -> set[str]:
    """最新 USP 版本「版本参与人员」里的研发角色 user_id 集合（活跃判断在调用方）。"""
    try:
        from app.models.usp_version import UspVersion, UspVersionMember

        rows = db.execute(
            select(UspVersionMember.version_id, UspVersionMember.role, UspVersionMember.user_id)
        ).all()
        version_ids = set(db.scalars(select(UspVersion.version_id)).all())
        version_ids.update(row.version_id for row in rows)
        latest = _latest_usp_version_id(version_ids)
        if not latest:
            return set()
        return {
            row.user_id for row in rows
            if row.role in USP_TICKET_SUBMITTER_ROLES
            and _canonical_usp_version(row.version_id) == latest
        }
    except Exception:
        # 部分轻量单测的临时库未建 USP 版本表；无名单视为无研发资格（管理端仍兜底）。
        return set()


async def usp_developer_user_ids_async(db: AsyncSession) -> set[str]:
    try:
        from app.models.usp_version import UspVersion, UspVersionMember

        rows = (await db.execute(
            select(UspVersionMember.version_id, UspVersionMember.role, UspVersionMember.user_id)
        )).all()
        version_ids = set((await db.execute(select(UspVersion.version_id))).scalars().all())
        version_ids.update(row.version_id for row in rows)
        latest = _latest_usp_version_id(version_ids)
        if not latest:
            return set()
        return {
            row.user_id for row in rows
            if row.role in USP_TICKET_SUBMITTER_ROLES
            and _canonical_usp_version(row.version_id) == latest
        }
    except Exception:
        return set()


def has_usp_ticket_submit_access(user: Any, org: UspOrganization | None,
                                 developer_ids: set[str]) -> bool:
    """USP 需求单 / Bug 单提交权限：有效产品访问 + 最新 USP 版本研发名单（admin 兜底）。"""
    if not has_usp_product_access(user, org):
        return False
    if _field(user, "username") == "admin":
        return True
    user_id = _field(user, "id") or _field(user, "user_id")
    if not user_id:
        return False
    return str(user_id) in (developer_ids or set())


async def can_submit_usp_ticket(db: AsyncSession, user: Any) -> bool:
    """按数据库当前状态校验 USP 需求单 / Bug 单提交权限，不信任缓存 token 声明。"""
    user_id = _field(user, "id") or _field(user, "user_id")
    if not user_id:
        return False
    query = _reference_org_query()
    org = _reference_org((await db.execute(query)).first()) if query is not None else None
    current = (await db.execute(select(
        UserDB.id, UserDB.username, UserDB.status, UserDB.company_id,
        UserDB.department_id, UserDB.usp_product_visible,
    ).where(UserDB.id == user_id))).first()
    if not has_usp_product_access(current, org):
        return False
    if _field(current, "username") == "admin":
        return True
    developer_ids = await usp_developer_user_ids_async(db)
    return str(_field(current, "id") or user_id) in developer_ids
