from typing import Any

USP_PRODUCT_NAME = "USP产品"
USP_PRODUCT_CODE = "000"
USP_BASELINE_DEPT_NAME = "智能规划研究院"
USP_BASELINE_TICKET_TYPES = ("requirement", "fix")


def _field(user: Any, name: str):
    return user.get(name) if isinstance(user, dict) else getattr(user, name, None)


def has_usp_product_access(user: Any) -> bool:
    from app.modules.admin.api.kb_scope import KB_DEPT_ID

    if _field(user, 'status') != 'active':
        return False
    if _field(user, 'username') == 'admin':
        return True
    override = _field(user, 'usp_product_visible')
    if override is not None:
        return override is True
    return str(_field(user, 'department_id') or '') == KB_DEPT_ID


def is_usp_baseline_dept_member(user: Any) -> bool:
    """是否智能规划研究院成员：USP 能进基线的需求/缺陷（requirement/fix）仅本部门可提。"""
    from app.modules.admin.api.kb_scope import KB_DEPT_ID

    dept_id = str(_field(user, 'department_id') or '').strip()
    dept_name = str(_field(user, 'department') or '').strip()
    return dept_id == KB_DEPT_ID or dept_name == USP_BASELINE_DEPT_NAME


def _ticket_type_value(ticket_type: Any) -> str:
    return str(getattr(ticket_type, 'value', ticket_type) or '').strip().lower()


def is_usp_product_project(project_name: Any, project_id: Any = None) -> bool:
    return (str(project_name or '').strip() == USP_PRODUCT_NAME
            or str(project_id or '').strip() == USP_PRODUCT_CODE)


def is_usp_baseline_ticket(project_name: Any, project_id: Any, ticket_type: Any) -> bool:
    """USP产品 的入基线需求（requirement）/ 基线缺陷（fix）工单。"""
    return (is_usp_product_project(project_name, project_id)
            and _ticket_type_value(ticket_type) in USP_BASELINE_TICKET_TYPES)
