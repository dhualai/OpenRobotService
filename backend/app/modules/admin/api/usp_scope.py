from typing import Any, Dict

from fastapi import Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.usp_access import has_usp_product_access, resolve_usp_organization
from app.models.identity import UserDB
from app.modules.admin.api.auth import get_current_active_user_from_token


def require_usp_access(
    actor: Dict[str, Any] = Depends(get_current_active_user_from_token),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    current = db.execute(select(
        UserDB.id, UserDB.username, UserDB.name, UserDB.status,
        UserDB.company_id, UserDB.department_id, UserDB.usp_product_visible,
    ).where(UserDB.id == str(actor.get('id') or ''))).mappings().first()
    if current is None or not has_usp_product_access(dict(current), resolve_usp_organization(db)):
        raise HTTPException(status_code=403, detail='无权访问 USP 调度产品')
    return {**actor, **current, 'usp_product_access': True}
