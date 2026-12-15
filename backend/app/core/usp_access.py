from typing import Any


def has_usp_product_access(user: Any) -> bool:
    from app.modules.admin.api.kb_scope import KB_DEPT_ID

    def field(name: str):
        return user.get(name) if isinstance(user, dict) else getattr(user, name, None)

    if field('status') != 'active':
        return False
    if field('username') == 'admin':
        return True
    override = field('usp_product_visible')
    if override is not None:
        return override is True
    return str(field('department_id') or '') == KB_DEPT_ID
