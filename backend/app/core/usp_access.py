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
