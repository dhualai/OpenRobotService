"""摇人吧 Skill 生成文件的鉴权下载。"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_async_db as get_db
from app.modules.call.api.auth import get_current_active_user_from_token
from app.modules.call.services.conversation_service import ConversationService
from app.modules.call.services.message_service import MessageService
from app.utils.attachment_proxy import minio_ranged_response
from app.utils.data_utils import safe_json_loads
from app.utils.minio_client import minio_client

router = APIRouter(prefix="/artifacts", tags=["call-artifacts"])

_ARTIFACT_ID_RE = re.compile(r"^[a-f0-9]{32}$")
_OBJECT_PREFIX = "artifacts/qr_map"


def _parse_metadata(raw: str | None) -> dict[str, Any]:
    value = safe_json_loads(raw)
    if isinstance(value, str):
        value = safe_json_loads(value)
    return value if isinstance(value, dict) else {}


def _find_artifact(metadata: dict[str, Any], artifact_id: str) -> dict[str, Any] | None:
    artifacts = metadata.get("artifacts")
    if not isinstance(artifacts, list):
        return None
    for item in artifacts:
        if isinstance(item, dict) and item.get("id") == artifact_id:
            return item
    return None


@router.get("/{message_id}/{artifact_id}", summary="下载 Skill 生成文件")
async def download_artifact(
    message_id: int,
    artifact_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict[str, Any] = Depends(get_current_active_user_from_token),
):
    if not _ARTIFACT_ID_RE.fullmatch(artifact_id):
        raise HTTPException(status_code=404, detail="文件不存在")

    message = await MessageService.get_message(db, message_id)
    if not message:
        raise HTTPException(status_code=404, detail="文件不存在")
    conversation = await ConversationService.get_conversation(db, message.conversation_id)
    if not conversation:
        raise HTTPException(status_code=404, detail="文件不存在")

    is_admin = "admin" in (current_user.get("permissions") or [])
    if not is_admin and str(conversation.user_id) != str(current_user.get("id")):
        raise HTTPException(status_code=404, detail="文件不存在")

    artifact = _find_artifact(_parse_metadata(message.metadata_), artifact_id)
    if not artifact or artifact.get("skill") != "usp_to_keti_landmark":
        raise HTTPException(status_code=404, detail="文件不存在")

    filename = Path(str(artifact.get("name") or "landmark.json")).name or "landmark.json"
    object_name = f"{_OBJECT_PREFIX}/{artifact_id}.json"
    object_path = f"{settings.MINIO_BUCKET}/{object_name}"
    stat = minio_client.get_file_info(object_path)
    if stat is None:
        raise HTTPException(status_code=404, detail="文件不存在")

    disposition = f"attachment; filename*=UTF-8''{quote(filename)}"
    response = minio_ranged_response(
        settings.MINIO_BUCKET,
        object_name,
        int(stat.size),
        request.headers.get("range"),
        "application/json; charset=utf-8",
        disposition,
        cache_control="private, no-store",
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
