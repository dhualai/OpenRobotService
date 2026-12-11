import re

import httpx
from fastapi import HTTPException

from app.core.config import settings


MAX_FILE_BYTES = 30 * 1024 * 1024
ALLOWED_EXTENSIONS = {"docx", "pdf", "md", "markdown", "txt"}
SOURCE_PATH = re.compile(r"kb-supplement-doc/[a-f0-9]{12}/original/[^/\\\x00-\x1f]+")


def source_key(path):
    if not isinstance(path, str):
        raise HTTPException(502, detail="原件引用无效")
    key = path.removeprefix(f"{settings.COMMENT_BUCKET}/")
    if not SOURCE_PATH.fullmatch(key):
        raise HTTPException(502, detail="原件未成功保留，请重新上传；现有正文未修改")
    return key


def safe_filename(filename):
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f<>:"|?*]', "_", name).strip(" .")[:160]
    if not name or name.rsplit(".", 1)[-1].lower() not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, detail="仅支持 DOCX、文字 PDF、Markdown 和 TXT 文件")
    return name


async def convert_upload(filename, data, authorization):
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            response = await client.post(
                f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/kb/convert-document",
                headers={"Authorization": authorization},
                files={"file": (filename, data, "application/octet-stream")},
            )
        if response.status_code in (400, 413, 422):
            detail = response.json().get("detail")
            raise HTTPException(response.status_code, detail=detail if isinstance(detail, str) else "文件转换失败，请检查格式与大小")
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") not in (0, None) or not isinstance(payload.get("data"), dict):
            raise ValueError("invalid conversion response")
        return payload["data"]
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(504, detail="文档转换超时，原有文档未修改，请稍后重试") from None
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, detail="文档转换服务暂不可用，原有文档未修改") from None


def original_bytes(source):
    from app.utils.minio_client import _local_safe_key, minio_client

    path = source.get("object_path", "")
    if not SOURCE_PATH.fullmatch(path):
        raise HTTPException(400, detail="原件引用无效")
    try:
        response = minio_client.client.get_object(settings.COMMENT_BUCKET, _local_safe_key(path))
        try:
            data = response.read(MAX_FILE_BYTES + 1)
        finally:
            response.close()
            response.release_conn()
        if len(data) > MAX_FILE_BYTES:
            raise HTTPException(413, detail="原件超过 30MB")
        return data
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, detail="无法读取原件，请稍后重试") from None
