from fastapi import Depends, HTTPException, Request, status
from typing import Dict, Any, Optional

from starlette.concurrency import run_in_threadpool

from app.core.database import get_user_with_roles
from app.core.security import decode_token


async def get_request_actor_optional(request: Request) -> Dict[str, Optional[str]]:
    """尽力识别当前操作人（供操作记录用），**不强制鉴权**。

    信息树节点接口沿用「网关管控」的现状、未挂鉴权依赖，这里只把能识别到的用户
    （JWT sub + 显示名）带出来；无 token / token 无效 / 用户查不到时返回空，
    调用方照常执行业务，只是记录里的人员为空（前端显示「未知用户」）。
    """
    raw = request.headers.get("Authorization", "")
    token = raw[7:] if raw[:7].lower() == "bearer " else raw.strip()
    payload = decode_token(token) if token else None
    username = (payload or {}).get("sub")
    if not username:
        return {"username": None, "name": None}

    name: Optional[str] = None
    try:
        user = await run_in_threadpool(get_user_with_roles, username)
        if user:
            display = user.get("name")
            if isinstance(display, str) and display.strip():
                name = display.strip()
    except Exception:
        # 用户服务波动不阻断业务写入，记录里只留登录名
        name = None
    return {"username": username, "name": name or username}


async def get_current_active_user_from_token(request: Request) -> Dict[str, Any]:
    # #10 修：与 app.core.auth_routes 保持一致：
    # - 生产环境 ALLOW_JWT_QUERY_PARAM=False 时，只从 Header 取，拒绝 URL ?token= 回退；
    # - dev 环境开关默认 True，每次 URL 回退都打 WARNING 以便定位依赖路由；
    # - export.py 已单独收紧（它有 X-API-Key 替代），这里是通用 Depends。
    from app.core.config import settings
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    elif not token and settings.ALLOW_JWT_QUERY_PARAM:
        token = request.query_params.get("token", "")
        if token:
            import logging as _logging
            _logging.getLogger("DAS").warning(
                "[jwt-admin] 通过 URL ?token= 回退（ALLOW_JWT_QUERY_PARAM=True）—— "
                f"path={request.url.path} client={request.client.host if request.client else '-'} "
                "生产请设 ALLOW_JWT_QUERY_PARAM=False 并用显式依赖替代"
            )

    payload = decode_token(token)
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

    user = get_user_with_roles(username)
    if user is None:
        raise HTTPException(status_code=404, detail="用户不存在")

    return user


def _match_permission(perm_pattern: str, required_perm: str) -> bool:
    """匹配权限码，支持通配符 *（段数需一致）。"""
    if perm_pattern == required_perm:
        return True

    pattern_parts = perm_pattern.split(":")
    required_parts = required_perm.split(":")

    if len(pattern_parts) != len(required_parts):
        return False

    for pattern_part, required_part in zip(pattern_parts, required_parts):
        if pattern_part != "*" and pattern_part != required_part:
            return False

    return True


def has_permission_code(current_user: Dict[str, Any], required_permission: str) -> bool:
    """检查用户是否拥有指定权限码（通配符匹配 + 角色继承）。

    与前端 auth.ts hasPermission 逻辑对齐：permissions 列表里含 'admin' 即直通所有码；
    其他用户按 role_permissions 表显式绑定逐段匹配。
    返回布尔值而非抛出异常，适用于同一端点内对部分操作做条件鉴权的场景
    （如仅当修改他人时才要求权限）。
    """
    if 'permissions' in current_user and isinstance(current_user['permissions'], (list, set)):
        # admin 通配：与前端 hasPermission 对齐，见 auth.ts:338-354
        if 'admin' in current_user['permissions']:
            return True
        for perm in current_user['permissions']:
            if _match_permission(perm, required_permission):
                return True

    if 'roles' in current_user and isinstance(current_user['roles'], dict):
        for role_permissions in current_user['roles'].values():
            if isinstance(role_permissions, (list, set)):
                for rp in role_permissions:
                    if _match_permission(rp, required_permission):
                        return True

    return False


def require_permission(required_permission: str, project_id: str = None):
    async def permission_dependency(
        request: Request,
        current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
    ):
        if has_permission_code(current_user, required_permission):
            return current_user

        if project_id and 'projectPermissions' in current_user and isinstance(current_user['projectPermissions'], dict):
            project_perms = current_user['projectPermissions'].get(project_id, {})
            for role_id, role_permissions in project_perms.items():
                if isinstance(role_permissions, (list, set)):
                    for perm in role_permissions:
                        if _match_permission(perm, required_permission):
                            return current_user

        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足"
        )

    return Depends(permission_dependency)
