"""admin 数据导出 API（承接 DAS export）。

MIGRATION.md 阶段 3：从 `app/modules/das/api/export.py` 搬迁而来，
路由前缀从 `/api/DAS/export` 迁移到 `/api/admin/export`。
"""
from fastapi import APIRouter, Depends, Query, HTTPException, Request, Body, Header
from typing import Any, Optional, Dict, List
from pydantic import BaseModel
from app.core.config import settings
from app.modules.admin.utils_das.config import AUTH_SERVICE_BASE_URL
from app.modules.admin.services.project_service import project_service
from app.modules.admin.services.permission_service import PermissionService
from app.modules.admin.utils_das.mqtt import publish_to_mqtt
from app.modules.admin.api.auth import (
    has_permission_code,
)
from app.core.security import decode_token
from app.core.database import get_user_with_roles
from fastapi.responses import StreamingResponse
import gzip
import io
import json
from datetime import datetime
import requests

export_router = APIRouter(prefix="/export", tags=["admin-export"])

# 权限码：基于导出类型分别管控 license / 用户 / 完整授权导出与申请授权
PERM_LICENSE_EXPORT = "backend:project:license:export"
PERM_USER_EXPORT = "backend:project:user:export"
PERM_LICENSE_APPLY = "backend:project:license:apply"


def _verify_export_auth(
    request: Request,
    x_api_key: str = "",
    require_license: bool = True,
    require_users: bool = True,
) -> Optional[Dict[str, Any]]:
    """两种鉴权通道任选其一：
    1. X-API-Key 内部服务鉴权（配置 USP_PROJECT_SYNC_KEY）→ 跳过权限码
    2. JWT 用户鉴权 → 需通过对应 export 权限码

    返回 current_user（内部通道时为 None），鉴权失败直接抛 HTTPException。
    """
    internal_auth = bool(settings.USP_PROJECT_SYNC_KEY and x_api_key == settings.USP_PROJECT_SYNC_KEY)
    if internal_auth:
        return None

    # JWT 通道：只从 Authorization Header 取 —— 这个文件已有 X-API-Key Header 通道作为外部服务的替代，
    # 不再读 URL ?token=（#10 修，防止 JWT 进浏览器历史 / Nginx access log / Referer 头）
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    payload = decode_token(token) if token else None
    current_user = None
    if payload and payload.get("sub"):
        current_user = get_user_with_roles(payload["sub"])

    if not current_user:
        raise HTTPException(status_code=401, detail="未认证，请携带 JWT Token 或 X-API-Key")

    required_perms: List[str] = []
    if require_license:
        required_perms.append(PERM_LICENSE_EXPORT)
    if require_users:
        required_perms.append(PERM_USER_EXPORT)
    for perm in required_perms:
        if not has_permission_code(current_user, perm):
            raise HTTPException(status_code=403, detail=f"权限不足: 缺少 {perm}")

    return current_user


@export_router.post("/project/{project_code}", summary="导出项目数据")
async def export_project(
    request: Request,
    project_code: str,
    type: str = Query("all", description="导出类型: license, users, all；不传默认 all"),
    x_api_key: str = Header(default="", alias="X-API-Key"),
):
    if type not in ["license", "users", "all"]:
        raise HTTPException(status_code=400, detail="type参数必须是 'license', 'users' 或 'all'")

    _verify_export_auth(
        request, x_api_key,
        require_license=(type in ("license", "all")),
        require_users=(type in ("users", "all")),
    )

    export_data = {"project_code": project_code}

    # 导出授权包版本号（licence/人员变动自动 +1）
    project = project_service.get_project(project_code)
    export_data["version"] = str(project.get("export_version", 0) if project else 0)

    if type == "license" or type == "all":
        licenses = project_service.get_licenses_by_project_code(project_code, "all")
        if licenses:
            export_data["license_code"] = licenses[0].get("license_code", "")
        else:
            export_data["license_code"] = ""
    
    if type == "users" or type == "all":
        token = None
        token = request.headers.get("Authorization", "").replace("Bearer ", "")
        users = await PermissionService.get_project_uspinfo(request, token, project_code)
        export_data["user_list"] = users.get("user_list", [])
    
    json_data = json.dumps(export_data, ensure_ascii=False, indent=2).encode('utf-8')
    
    buffer = io.BytesIO()
    
    with gzip.GzipFile(fileobj=buffer, mode='w') as f:
        f.write(json_data)
    
    buffer.seek(0)
    
    filename = f"project_{project_code}_{type}_export.gz"
    
    return StreamingResponse(
        buffer,
        media_type="application/gzip",
        headers={
            "Content-Disposition": f"attachment; filename={filename}"
        }
    )


@export_router.get("/project/{project_code}/meta", summary="查询项目导出授权包元信息")
async def export_project_meta(
    request: Request,
    project_code: str,
    x_api_key: str = Header(default="", alias="X-API-Key"),
) -> Dict[str, Any]:
    """轻量查询：只返回版本号和最近变更时间，用于项目侧判断是否需要重新拉取完整授权包。

    鉴权与 POST /project/{project_code} 完全相同。
    """
    _verify_export_auth(request, x_api_key, require_license=True, require_users=True)

    project = project_service.get_project(project_code)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")

    result: Dict[str, Any] = {"version": str(project.get("export_version", 0) or 0)}
    ts = project.get("export_version_updated_at")
    if ts:
        from datetime import datetime, timezone
        result["updated_at"] = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return result


async def _resolve_apply_license_auth(
    request: Request,
    key: str,
    project_code: str = "",
) -> tuple[Dict[str, Any], bool]:
    """两种鉴权通道任选其一，返回 (current_user, is_key_auth)。

    通道 A（URL ?key=）：key 匹配 settings.LICENSE_APPLY_API_KEY，
      跳过 JWT 与权限码校验，返回占位用户 is_key_auth=True。
    通道 B（JWT）：
      - 先校验 PERM_LICENSE_APPLY 权限码，有则直接放行；
      - 若权限码缺失，回退检查「当前用户是否为该项目的 contact_person_id」，
        是则视为项目联系人自带申请资格，也可放行；
      - 两者都不满足时抛 403。
    """
    expected_key = settings.LICENSE_APPLY_API_KEY
    if key and expected_key and key == expected_key:
        return {"username": "api_key", "name": "API Key"}, True

    # 通道 B：JWT
    from app.modules.admin.api.auth import get_current_active_user_from_token
    try:
        current_user = await get_current_active_user_from_token(request)
    except HTTPException as e:
        if key and not expected_key:
            # 调用方传了 key 但后端未配置 LICENSE_APPLY_API_KEY，给出明确提示
            raise HTTPException(
                status_code=401,
                detail="LICENSE_APPLY_API_KEY 未配置，key 通道不可用；请走 JWT 鉴权",
            )
        raise e

    if has_permission_code(current_user, PERM_LICENSE_APPLY):
        return current_user, False

    # 权限码兜底：项目对接人自带申请资格
    if project_code:
        project = project_service.get_project_by_code(project_code)
        user_id = str(current_user.get("id", "") or "")
        project_cid = str((project or {}).get("contact_person_id", "") or "")
        if project_cid and user_id and project_cid == user_id:
            return current_user, False

    raise HTTPException(status_code=403, detail=f"权限不足: 缺少 {PERM_LICENSE_APPLY}")


@export_router.post("/apply_project_license", summary="申请项目授权")
async def apply_project_license(
    request: Request,
    project_code: str = Body(..., description="项目代码"),
    mac: str = Body(..., description="MAC 地址"),
    start_date: str = Body(..., description="开始日期"),
    end_date: str = Body(..., description="结束日期"),
    max_vehicles: int = Body(..., description="允许最大车数（必填）"),
    key: str = Query(default="", description="对外 API Key，匹配 LICENSE_APPLY_API_KEY 时跳过 JWT 鉴权"),
):
    current_user, is_key_auth = await _resolve_apply_license_auth(request, key, project_code=project_code)

    user = current_user.get("username", "")
    user_name = current_user.get("name") or user

    # 仅 JWT 通道尝试调用 AUTH 服务获取最新 name；key 通道用占位值即可
    token = request.headers.get("Authorization", "").replace("Bearer ", "")
    if not is_key_auth and user and token:
        try:
            url = f"{AUTH_SERVICE_BASE_URL}/users/{user}/detail"
            headers = {"Authorization": f"Bearer {token}"}
            response = requests.get(url, headers=headers, timeout=5)
            if response.status_code == 200:
                user_data = response.json()
                user_name = user_data.get("name", user_name)
        except Exception:
            pass

    data = {
        "project_code": project_code,
        "mac": mac,
        "user": user,
        "start_date": start_date,
        "end_date": end_date,
        "max_vehicles": max_vehicles
    }

    status = publish_to_mqtt(data, wait_for_status=True, timeout=60)

    if status.get('status') == 'approved':
        license_data = {
            "project_code": status.get("project_code", project_code),
            "machine_code": mac,
            "apply_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "expire_time": end_date,
            "license_code": status.get("license_content", ""),
            "applicant": user_name,
            "applicant_id": user,
            "max_vehicles": max_vehicles
        }
        project_service.create_license(license_data)
    
    return status