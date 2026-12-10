from fastapi import APIRouter, HTTPException, Depends, Query, Request, UploadFile, File, Form, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Optional, Dict, Any
from app.core.config import settings
from app.core.database import get_async_db as get_db, get_user_with_roles
from app.core.security import decode_token
from app.modules.admin.resource_manager.schemas.resource import SyncBuildDeployRequest, ResourceResponse, ResourceUpdate, ResourceStats
from app.modules.admin.resource_manager.services.resource_service import ResourceService
from app.modules.admin.resource_manager.models.resource import Resource, ResourceType, StorageType
from app.utils.minio_client import minio_client
from app.modules.admin.api.auth import (
    require_permission,
    get_current_active_user_from_token,
    has_permission_code,
)

router = APIRouter(prefix="/resources", tags=["resources"])

# 权限码：基于 RBAC，对资源管理做接口级细粒度管控
# read  = 查看/检索资源与统计
# download = 下载资源/获取分享链接（含缩略图、预览 URL）
# write  = 创建/更新资源
# delete = 删除资源
# sync   = OSS ↔ DB 同步、构建部署同步（仅管理员/同步权限持有者）
PERM_READ = "backend:resource:base:read"
PERM_DOWNLOAD = "backend:resource:base:download"
PERM_WRITE = "backend:resource:base:write"
PERM_DELETE = "backend:resource:base:delete"
PERM_SYNC = "backend:resource:base:sync"


def ensure_oss_download_permission(resource: Resource, current_user: Dict[str, Any]) -> None:
    """下载类端点的条件鉴权：仅 OSS 资源（资源管理/文件浏览页的构建产物）要求
    PERM_DOWNLOAD；头像、项目文档等 MINIO 普通资源登录用户即可获取。

    背景：头像等资源经 <img src>/window.open 访问，浏览器原生请求带不上 Authorization
    头（token 走 ?token= 查询参数），且普通业务用户不应被授予资源下载权限码。
    """
    if resource.storage_type == StorageType.OSS and not has_permission_code(current_user, PERM_DOWNLOAD):
        raise HTTPException(status_code=403, detail=f"权限不足: 缺少 {PERM_DOWNLOAD}")


@router.get("/", response_model=List[ResourceResponse])
async def get_all_resources(
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_all_resources(db, skip=skip, limit=limit)


@router.get("/recent", response_model=List[ResourceResponse])
async def get_recent_resources(
    limit: int = Query(10, ge=1, le=100, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_recent_resources(db, limit=limit)


@router.get("/stats/summary", response_model=ResourceStats)
async def get_resource_stats(
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_resource_stats(db)


@router.get("/stats/daily", response_model=Dict[str, Any])
async def get_resource_stats_by_date(
    days: int = Query(14, ge=1, le=90, description="统计天数，默认14天，最多90天"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_resource_stats_by_date(db, days=days)


@router.get("/{resource_id}", response_model=ResourceResponse)
async def get_resource(
    resource_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    resource = await ResourceService.get_resource_by_id(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")
    return resource


@router.get("/hash/{hash_code}", response_model=ResourceResponse)
async def get_resource_by_hash(
    hash_code: str,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    resource = await ResourceService.get_resource_by_hash_code(db, hash_code)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")
    return resource


@router.get("/owner/{owner_id}", response_model=List[ResourceResponse])
async def get_resources_by_owner(
    owner_id: str,
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_resources_by_owner(db, owner_id, skip=skip, limit=limit)


@router.get("/type/{resource_type}", response_model=List[ResourceResponse])
async def get_resources_by_type(
    resource_type: ResourceType,
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_resources_by_type(db, resource_type, skip=skip, limit=limit)


@router.get("/category/{category}", response_model=List[ResourceResponse])
async def get_resources_by_category(
    category: str,
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.get_resources_by_category(db, category, skip=skip, limit=limit)


@router.get("/search/query", response_model=List[ResourceResponse])
async def search_resources(
    q: str = Query(..., min_length=1, description="搜索关键词"),
    skip: int = Query(0, ge=0, description="跳过的记录数"),
    limit: int = Query(100, ge=1, le=1000, description="返回的最大记录数"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    return await ResourceService.search_resources(db, q, skip=skip, limit=limit)


@router.post("/", response_model=ResourceResponse, status_code=201)
async def create_resource(
    file: UploadFile = File(...),
    folder_id: Optional[str] = Form(None),
    category: Optional[str] = Form(None),
    description: Optional[str] = Form(None),
    resource_labels: Optional[str] = Form(None),
    owner_id: str = Form(...),
    resource_type: ResourceType = Form(...),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_WRITE),
):
    try:
        import json
        labels = json.loads(resource_labels) if resource_labels else []
        return await ResourceService.create_resource(
            db,
            file=file,
            folder_id=folder_id,
            category=category,
            description=description,
            resource_labels=labels,
            owner_id=owner_id,
            resource_type=resource_type
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/{resource_id}", response_model=ResourceResponse)
async def update_resource(
    resource_id: int,
    resource_data: ResourceUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_WRITE),
):
    resource = await ResourceService.update_resource(db, resource_id, resource_data)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")
    return resource


@router.delete("/{resource_id}")
async def delete_resource(
    resource_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_DELETE),
):
    success = await ResourceService.delete_resource(db, resource_id)
    if not success:
        raise HTTPException(status_code=404, detail="资源未找到")
    return {"message": "资源已成功删除"}


@router.post("/{resource_id}/download-count")
async def download_resource(
    resource_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_DOWNLOAD),
):
    resource = await ResourceService.increment_download_count(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")
    return {"message": "下载成功", "download_count": resource.download_count}


@router.get("/{resource_id}/download")
async def proxy_download_resource(
    resource_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    # 先查资源类型，再决定鉴权方式（Depends 会在路由前执行，无法先查 resource）
    resource = await ResourceService.get_resource_by_id(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")

    if not resource.is_available:
        raise HTTPException(status_code=403, detail="资源不可用")

    # 鉴权策略（#10 修：ALLOW_JWT_QUERY_PARAM=False 后 download 端点仍可用）：
    # - OSS（文件浏览构建产物）：严格遵守全局开关；前端已改成 fetch + Authorization Header
    # - MINIO（头像、普通文档）：放行 query param 回退 —— 因为 <img src> / window.open 等
    #   浏览器原生请求无法带自定义 Header，头像 URL 带 token 的敏感度低可接受
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    elif not token:
        allow_query = (
            resource.storage_type != StorageType.OSS   # MINIO 独立放行（头像/普通资源）
            or settings.ALLOW_JWT_QUERY_PARAM           # 全局开关（dev 默认 True）
        )
        if allow_query:
            token = request.query_params.get("token", "")
            if token and resource.storage_type == StorageType.MINIO:
                import logging as _logging
                _logging.getLogger("DAS").debug(
                    "[download] MINIO 资源通过 URL ?token= 回退（头像/普通资源场景）"
                    f" path={request.url.path} client={request.client.host if request.client else '-'}"
                )

    payload = decode_token(token) if token else None
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证凭据",
            headers={"WWW-Authenticate": "Bearer"},
        )
    username: str = payload.get("sub")
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证凭据",
            headers={"WWW-Authenticate": "Bearer"},
        )
    current_user = get_user_with_roles(username)
    if current_user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    # 仅 OSS 资源（文件浏览页的构建产物）需要 download 权限；头像、项目文档等
    # MINIO 普通资源登录用户即可获取
    ensure_oss_download_permission(resource, current_user)

    try:
            from minio.error import S3Error
            from urllib.parse import quote
            import mimetypes
            import asyncio

            if resource.storage_type == StorageType.OSS:
                from app.utils.oss_client import oss_client
                import alibabacloud_oss_v2 as oss

                bucket_name = resource.resource_url.split('/')[0]
                object_name = '/'.join(resource.resource_url.split('/')[1:])

                object_info = await asyncio.to_thread(
                    oss_client.get_file_info, resource.resource_url
                )
                if not object_info:
                    raise HTTPException(status_code=404, detail="文件不存在")

                content_type = getattr(object_info, 'content_type', None)
                if not content_type:
                    content_type, _ = mimetypes.guess_type(resource.resource_name)
                    if not content_type:
                        content_type = 'application/octet-stream'

                file_size = getattr(object_info, 'content_length', 0)

                get_result = await asyncio.to_thread(
                    oss_client.client.get_object,
                    oss.GetObjectRequest(bucket=bucket_name, key=object_name)
                )
                body = get_result.body

                # alibabacloud_oss_v2 的 StreamBodyReader 是 file-like 对象，
                # 没有 iter_chunks()；用 read(chunk_size) 循环生成流式响应。
                def _oss_stream(chunk_size: int = 64 * 1024):
                    try:
                        while True:
                            data = body.read(chunk_size)
                            if not data:
                                break
                            yield data
                    finally:
                        close_fn = getattr(body, "close", None)
                        if callable(close_fn):
                            try:
                                close_fn()
                            except Exception:
                                pass

                filename = quote(resource.resource_name, safe='')
                content_disposition = f'inline; filename="{filename}"'

                return StreamingResponse(
                    content=_oss_stream(),
                    media_type=content_type,
                    headers={
                        "Content-Disposition": content_disposition,
                        "Content-Length": str(file_size),
                        "Content-Type": content_type,
                        "Cache-Control": "no-cache",
                        "Accept-Ranges": "bytes"
                    }
                )
            else:
                bucket_name = resource.resource_url.split('/')[0]
                object_name = '/'.join(resource.resource_url.split('/')[1:])

                object_info = await asyncio.to_thread(
                    minio_client.client.stat_object, bucket_name, object_name
                )

                content_type = object_info.content_type
                if not content_type:
                    content_type, _ = mimetypes.guess_type(resource.resource_name)
                    if not content_type:
                        content_type = 'application/octet-stream'

                response = await asyncio.to_thread(
                    minio_client.client.get_object, bucket_name, object_name
                )

                filename = quote(resource.resource_name, safe='')
                content_disposition = f'inline; filename="{filename}"'

                return StreamingResponse(
                    content=response.stream(64 * 1024),
                    media_type=content_type,
                    headers={
                    "Content-Disposition": content_disposition,
                    "Content-Length": str(object_info.size),
                    "Content-Type": content_type,
                    "Cache-Control": "no-cache",
                    "Accept-Ranges": "bytes"
                }
            )
    except S3Error as e:
        if e.code == 'NoSuchKey':
            raise HTTPException(status_code=404, detail="文件不存在")
        else:
            raise HTTPException(status_code=500, detail=f"下载失败: {str(e)}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"服务器错误: {str(e)}")


@router.get("/{resource_id}/download-url")
async def get_resource_download_url(
    resource_id: int,
    expires_minutes: int = Query(settings.RESOURCE_DOWNLOAD_URL_EXPIRES_MINUTES, ge=1, le=10080, description="URL有效期（分钟），默认读取 .env RESOURCE_DOWNLOAD_URL_EXPIRES_MINUTES，最大10080分钟（7天）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    resource = await ResourceService.get_resource_by_id(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")

    ensure_oss_download_permission(resource, current_user)

    download_url = ResourceService.get_download_url(resource, expires_minutes)
    return {
        "resource_id": resource.id,
        "resource_name": resource.resource_name,
        "download_url": download_url,
        "expires_in_minutes": expires_minutes
    }


@router.get("/{resource_id}/thumbnail-url")
async def get_resource_thumbnail_url(
    resource_id: int,
    expires_minutes: int = Query(5, ge=1, le=10080, description="URL有效期（分钟），默认5分钟，最大10080分钟（7天）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    resource = await ResourceService.get_resource_by_id(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")

    ensure_oss_download_permission(resource, current_user)

    if not resource.thumbnail_url:
        raise HTTPException(status_code=404, detail="该资源没有缩略图")

    thumbnail_url = ResourceService.get_thumbnail_url(resource, expires_minutes)
    return {
        "resource_id": resource.id,
        "resource_name": resource.resource_name,
        "thumbnail_url": thumbnail_url,
        "expires_in_minutes": expires_minutes
    }


@router.get("/{resource_id}/preview-url")
async def get_resource_preview_url(
    resource_id: int,
    expires_minutes: int = Query(5, ge=1, le=10080, description="URL有效期（分钟），默认5分钟，最大10080分钟（7天）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    resource = await ResourceService.get_resource_by_id(db, resource_id)
    if not resource:
        raise HTTPException(status_code=404, detail="资源未找到")

    ensure_oss_download_permission(resource, current_user)

    if not resource.preview_url:
        raise HTTPException(status_code=404, detail="该资源没有预览")

    preview_url = ResourceService.get_preview_url(resource, expires_minutes)
    return {
        "resource_id": resource.id,
        "resource_name": resource.resource_name,
        "preview_url": preview_url,
        "expires_in_minutes": expires_minutes
    }


@router.post("/{resource_id}/like", response_model=Dict[str, Any])
async def like_resource(
    resource_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_READ),
):
    result = await ResourceService.toggle_like(db, resource_id)
    if not result:
        raise HTTPException(status_code=404, detail="资源未找到")
    return result


@router.post("/sync-build-deploy")
async def sync_build_deploy(
    request: SyncBuildDeployRequest,
    current_user: Dict[str, Any] = require_permission(PERM_SYNC),
):
    try:
        return await ResourceService.sync_md_files_and_build(
            execute_nginx_reload=request.execute_nginx_reload
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/sync-oss")
async def sync_oss_resources(
    folder_id: Optional[int] = Query(None, description="文件夹ID，如果为None则同步所有OSS文件"),
    owner_id: str = Query("system", description="资源所有者ID，默认为system"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = require_permission(PERM_SYNC),
):
    try:
        return await ResourceService.sync_oss_resources(db, folder_id=folder_id, owner_id=owner_id)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))