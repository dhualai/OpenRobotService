"""只向登录用户提供已确认的 USP 客户发布说明。"""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_async_db
from app.models.usp_version import UspVersion
from app.modules.call.api.auth import get_current_active_user_from_token

router = APIRouter(tags=["call-usp"], dependencies=[Depends(get_current_active_user_from_token)])


@router.get("/usp-releases")
async def published_usp_releases(db: AsyncSession = Depends(get_async_db)):
    meta = UspVersion.version_meta
    published = meta["customer_release_state"]
    statement = select(
        UspVersion.version_id, published["published_at"].as_string(), published["content"].as_string(),
    ).where(
        ~UspVersion.version_id.ilike("ors:%"),
        published["source"].as_string() == "usp_editor",
        published["published_at"].as_string().is_not(None),
        meta["schedule_superseded"].as_boolean().is_not(True),
    ).order_by(published["published_at"].as_string().desc(), UspVersion.version_id.desc())
    return {"items": [
        {"version_id": version, "published_at": date, "content": content}
        for version, date, content in await db.execute(statement)
        if date and content and content.strip()
    ]}
