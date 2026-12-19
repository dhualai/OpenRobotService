import hashlib
import hmac
import re
import time
from pathlib import PurePath
from uuid import uuid4

from fastapi import HTTPException
from minio.error import S3Error
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.models.learning import LearningArticle
from app.modules.admin.api.auth import has_permission_code
from app.modules.admin.services.learning_content import ArticleMedia
from app.services.permission_service import PERM_LEARNING
from app.utils.attachment_proxy import minio_ranged_response
from app.utils.minio_client import minio_client


IMAGE_LIMIT = 10 * 1024 * 1024
VIDEO_LIMIT = 100 * 1024 * 1024
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".mp4": "video/mp4", ".webm": "video/webm"}


def object_path(article_id, media_id):
    if not re.fullmatch(r"[a-f0-9]{32}", article_id) or not re.fullmatch(
            r"[a-f0-9]{32}\.(?:png|jpg|jpeg|gif|webp|mp4|webm)", media_id):
        raise HTTPException(422, "无效的文章媒体标识")
    return f"{settings.COMMENT_BUCKET}/learning/{article_id}/{media_id}"


async def validate_media(article_id, media):
    for item in media:
        path = object_path(article_id, item["id"])
        bucket, name = path.split("/", 1)
        try:
            await run_in_threadpool(minio_client.client.stat_object, bucket, name)
        except S3Error as error:
            raise HTTPException(422 if error.code in ("NoSuchKey", "NoSuchBucket", "NoSuchObject") else 502,
                "图片或视频不存在或暂不可用，请重新上传") from error
        except Exception as error:
            raise HTTPException(502, "媒体存储暂不可用，请稍后重试") from error


async def review_content(db, actor, article_id, review_id, *, editing=False):
    from app.services import learning_reviews

    task, _identities = await learning_reviews.visible_task(db, actor, review_id)
    if (task.metadata_info or {}).get("article_id") != article_id:
        raise HTTPException(404, "媒体不属于当前审核工单")
    detail = await learning_reviews.detail(db, actor, review_id)
    if editing and not detail["can_review"]:
        raise HTTPException(403, "只有当前有效工单的接单人可以上传媒体")
    return detail["article"] or {}


async def upload(db, actor, article_id, file, review_id=None):
    article = await db.get(LearningArticle, article_id)
    if not article or article.deleted_at is not None:
        raise HTTPException(404, "知识点文章不存在")
    if review_id is not None:
        await review_content(db, actor, article_id, review_id, editing=True)
    elif has_permission_code(actor, PERM_LEARNING):
        if article.draft is None:
            raise HTTPException(409, "请先创建文章修改草稿再上传媒体")
    else:
        raise HTTPException(403, "没有文章媒体上传权限")
    filename = (file.filename or "").strip()
    extension = PurePath(filename).suffix.lower()
    if not filename or len(filename) > 255 or any(ord(character) < 32 or character in "/\\" for character in filename):
        raise HTTPException(422, "无效的文件名")
    if extension not in MEDIA_TYPES:
        raise HTTPException(422, "仅支持 PNG、JPG、GIF、WebP 图片及 MP4、WebM 视频")
    kind = "video" if extension in (".mp4", ".webm") else "image"
    limit = VIDEO_LIMIT if kind == "video" else IMAGE_LIMIT
    raw = await file.read(limit + 1)
    if not raw:
        raise HTTPException(422, "不能上传空文件")
    if len(raw) > limit:
        raise HTTPException(413, "视频不能超过100MB" if kind == "video" else "图片不能超过10MB")
    valid = {
        ".png": raw.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": raw.startswith(b"\xff\xd8\xff"), ".jpeg": raw.startswith(b"\xff\xd8\xff"),
        ".gif": raw.startswith((b"GIF87a", b"GIF89a")),
        ".webp": raw.startswith(b"RIFF") and raw[8:12] == b"WEBP",
        ".mp4": raw[4:8] == b"ftyp" and len(raw) >= 16,
        ".webm": raw.startswith(b"\x1aE\xdf\xa3") and b"webm" in raw[:4096],
    }[extension]
    if not valid:
        raise HTTPException(422, "文件内容与格式不符，请上传有效图片或视频")
    item = ArticleMedia(id=f"{uuid4().hex}{extension}", kind=kind, name=filename).model_dump()
    try:
        success = await run_in_threadpool(minio_client.upload_bytes, raw,
            object_path(article_id, item["id"]), MEDIA_TYPES[extension])
    except Exception as error:
        raise HTTPException(502, "媒体上传失败，请稍后重试") from error
    if not success:
        raise HTTPException(502, "媒体上传失败，请稍后重试")
    return item


async def url(db, actor, article_id, media_id, review_id=None):
    path = object_path(article_id, media_id)
    if has_permission_code(actor, PERM_LEARNING):
        article = await db.get(LearningArticle, article_id)
        if not article or article.deleted_at is not None:
            raise HTTPException(404, "知识点文章不存在")
    else:
        if review_id is not None:
            content = await review_content(db, actor, article_id, review_id)
        else:
            from app.modules.tasks.services import learning_learner_service

            detail = await learning_learner_service.get_article(db, actor, article_id)
            content = detail["article"]["content"]
        if media_id not in {item["id"] for item in content.get("media", [])}:
            raise HTTPException(404, "媒体不存在或不属于可见文章版本")
    expires = int(time.time()) + 3600
    signature = media_signature(path, expires)
    return {"url": f"/learning/articles/{article_id}/media/{media_id}/content?exp={expires}&sig={signature}",
        "expires_in": 3600}


def media_signature(path, expires):
    if not settings.SECRET_KEY:
        raise HTTPException(503, "媒体访问签名暂不可用")
    return hmac.new(settings.SECRET_KEY.encode("utf-8"),
        f"learning-media\n{path}\n{expires}".encode("utf-8"), hashlib.sha256).hexdigest()


def download(article_id, media_id, expires, signature, range_header=None):
    path = object_path(article_id, media_id)
    if expires <= int(time.time()) or not hmac.compare_digest(signature, media_signature(path, expires)):
        raise HTTPException(403, "媒体链接无效或已过期，请重新加载")
    bucket, name = path.split("/", 1)
    try:
        stat = minio_client.client.stat_object(bucket, name)
        response = minio_ranged_response(bucket, name, int(stat.size), range_header,
            MEDIA_TYPES[PurePath(media_id).suffix], "inline", cache_control="private, no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
    except HTTPException:
        raise
    except S3Error as error:
        raise HTTPException(404 if error.code in ("NoSuchKey", "NoSuchBucket", "NoSuchObject") else 502,
            "媒体不存在或暂不可用，请重新加载") from error
    except Exception as error:
        raise HTTPException(502, "媒体存储暂不可用，请稍后重试") from error
