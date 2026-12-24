from typing import Dict, Any
from datetime import timedelta

from app.core.database import db_manager, get_user_with_roles
from app.core.security import (
    verify_password, create_access_token, create_refresh_token,
    decode_token, get_password_hash, blacklist_refresh_token,
)
from app.core.config import settings


class AuthServiceError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(str(detail))


def usp_password_hash(user: Dict[str, Any]) -> str:
    """登录要核对的 USP 密码哈希。未配置、空串、以及 /me 的掩码 "-" 都视为没有。"""
    creds = user.get("external_credentials") or {}
    if not isinstance(creds, dict):
        return ""
    usp = creds.get("usp")
    if not isinstance(usp, dict):
        return ""
    raw = usp.get("password")
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    if not raw or raw == "-":
        return ""
    return raw


class AuthService:
    @staticmethod
    def login(username: str, password: str) -> Dict[str, Any]:
        """双轨凭证登录（USP 优先，2026-12-16 合入 origin/test 谷歌登录分支）。

        用户输入框接受两类账号：
        1. **USP 外部账号**（external_credentials.usp.username）+ USP 密码哈希
        2. **系统账号**（users.username）+ 系统密码（users.password_hash）

        JWT 签发一律用 users.username（主账号），后续所有鉴权路径无需感知 USP 别名。
        """
        # USP 优先：网页上输入的账户名先到 external_credentials 里找
        user = db_manager.get_user_by_usp_username(username)
        if user:
            if not verify_password(password, usp_password_hash(user)):
                raise AuthServiceError(status_code=401, detail="用户名或密码错误")
        else:
            # USP 没命中 → 按系统账号核对（admin、邀请码注册等）
            user = db_manager.get_user(username)
            if not user or not verify_password(password, user['password_hash']):
                raise AuthServiceError(status_code=401, detail="用户名或密码错误")

        return AuthService._issue_token(user)

    @staticmethod
    def _issue_token(user: Dict[str, Any]) -> Dict[str, Any]:
        """为已校验通过的用户签发 JWT（系统账号 / USP 路径统一）。"""
        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        access_token = create_access_token(
            data={"sub": user['username'], "name": user.get('name') or user['username']}, expires_delta=access_token_expires
        )
        refresh_token = create_refresh_token(data={"sub": user['username']})
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "username": user['username'],  # 系统主账号；USP 登录场景下与前端输入的账号不同
        }

    @staticmethod
    def refresh_token(refresh_token: str) -> Dict[str, Any]:
        payload = decode_token(refresh_token)
        if payload is None:
            # decode_token 内部已处理 blacklist 校验 + 日志
            raise AuthServiceError(status_code=401, detail="无效的刷新令牌")

        if payload.get("type") != "refresh":
            raise AuthServiceError(status_code=401, detail="无效的刷新令牌类型")

        username: str = payload.get("sub")
        if username is None:
            raise AuthServiceError(status_code=401, detail="无效的刷新令牌")

        user = db_manager.get_user(username)
        if not user:
            raise AuthServiceError(status_code=404, detail="用户不存在")

        # 关键：老 refresh token 轮换后立即注销 jti —— 泄露的老 token 再次使用会被 blacklist 拦住
        old_jti = payload.get("jti")
        old_exp = payload.get("exp")
        if old_jti and isinstance(old_exp, (int, float)):
            blacklist_refresh_token(old_jti, float(old_exp))

        access_token_expires = timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        access_token = create_access_token(
            data={"sub": user['username'], "name": user.get('name') or user['username']}, expires_delta=access_token_expires
        )

        new_refresh_token = create_refresh_token(data={"sub": user['username']})

        return {
            "access_token": access_token,
            "refresh_token": new_refresh_token,
            "token_type": "bearer",
            "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
            "username": user['username'],
        }

    @staticmethod
    def get_user_info(access_token: str) -> Dict[str, Any]:
        payload = decode_token(access_token)
        if payload is None:
            raise AuthServiceError(status_code=401, detail="无效的认证凭据")

        username: str = payload.get("sub")
        if username is None:
            raise AuthServiceError(status_code=401, detail="无效的认证凭据")

        user = get_user_with_roles(username, use_cache=False)
        if user is None:
            raise AuthServiceError(status_code=404, detail="用户不存在")

        external_credentials = user.get('external_credentials', {})
        # 屏蔽 USP 密码哈希：已设置密码时返回 "-" 作为哨兵，未设置时保持为空
        if external_credentials:
            usp = external_credentials.get('usp', {})
            if usp and usp.get('password'):
                usp['password'] = '-'

        return {
            "id": user['id'],
            "username": user['username'],
            "name": user.get('name'),
            "status": user.get('status', 'inactive'),
            "usp_product_visible": user.get('usp_product_visible'),
            "usp_product_access": user.get('usp_product_access', False),
            "can_submit_usp_baseline": user.get('can_submit_usp_baseline', False),
            "permissions": user['permissions'],
            "projectPermissions": user.get('projectPermissions', {}),
            "roles": user['roles'],
            "external_credentials": external_credentials,
            "avatar_resource_id": user.get('avatar_resource_id'),
            "company_id": user.get('company_id'),
            "department_id": user.get('department_id'),
            "company": user.get('company'),
            "department": user.get('department'),
        }
