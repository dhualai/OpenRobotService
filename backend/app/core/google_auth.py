"""Google Identity Services 登录验签与建号（ORS-1521）。

链路：前端 GIS 按钮拿 ID token（JWT）→ POST /auth/google → 本模块验签 →
匹配/自动建号 → 签发平台 token。本模块只信任验签结果，不信任任何未验签内容：
- JWKS 拉取：默认 Google 官方端点；境内服务器出网不通（2026-12-15 实测三个
  Google 端点全部超时），经 settings.GOOGLE_JWKS_URL 配置中继。中转的是
  Google 公开证书（非敏感数据），URL 在后端配置里写死，不存在注入面。
- 验签：algorithms 锁死 RS256 + aud=GOOGLE_OAUTH_CLIENT_ID +
  issuer=accounts.google.com + 强制要求 exp/iat/iss/aud/sub。
- kid 缓存 6 小时；未知 kid（Google 轮换密钥）时强制刷新一次，刷新失败回退
  旧缓存再试一次，仍失败才报 503/401。
- 时钟容差 30 秒（leeway）：2026-12-30 事故——服务器时钟漂移慢 11.9 秒，
  Google token 的 iat 被判为“尚未生效”（ImmatureSignatureError），验签全挂
  但对外只显示「登录凭据无效」。服务器已接 NTP；代码上加 leeway 兜住小偏差。
- 自动建号（2026-12-15 用户确认）：首登按 external_credentials.google.sub →
  users.email（仅 email_verified 时）匹配存量用户，都未命中则自动建号
  （默认 user 角色，status=active）；密码为随机值，该账号不走账密通道。
"""
import logging
import secrets
import time
import uuid
from typing import Any, Dict, Optional

import httpx
import jwt as pyjwt

from app.core.config import settings
from app.core.database import db_manager
from app.core.security import (
    create_access_token, create_refresh_token, get_password_hash,
)
from app.services.identity_service import IdentityService, build_upr_id

logger = logging.getLogger(__name__)

_GOOGLE_ISSUER = "https://accounts.google.com"
_JWKS_CACHE_TTL = 6 * 3600
# 验签时钟容差：服务器时钟漂移时 Google 的 iat 会被判为“未来时间”，
# 16 ppm 级漂移几天就能超 1 秒，给 30 秒容差兜底（2026-12-30 生产/测试双环境事故）。
_CLOCK_SKEW_LEEWAY_SECONDS = 30
# 默认角色解析（2026-12-17 修）：此前硬编码 role_e9351224，但各环境 roles 表里都没有这个 id
# （prod 普通用户=role_1af8c2d2、test 普通用户=role_ef0c8cf7，后 8 位随机生成），
# 导致 google 首登自动建号的默认角色分配恒失败（被 catch 不阻塞，但新号没有任何角色）。
# 解析顺序：① roles 中 name='普通用户'（各环境真实角色）→ ② 系统角色 'user'（两环境均有，
# 管理员建号/微信首登同口径）→ ③ 兜底 None（仅记日志，不阻塞登录）。
_DEFAULT_ROLE_NAME = "普通用户"
_FALLBACK_ROLE_ID = "user"


def resolve_default_role_id() -> str:
    """动态解析新用户默认全局角色 ID（不硬编码各环境随机生成的 role_*）。

    roles 表按环境随机生成 id，不能写死；优先「普通用户」角色，缺失则退回系统角色 user。
    查询异常时返回空串，由调用方降级处理（记日志、不阻塞注册/登录）。
    """
    try:
        roles = db_manager.get_all_roles() or []
    except Exception as exc:
        logger.warning(f"[google_auth] 解析默认角色失败，退回系统角色: {exc}")
        return _FALLBACK_ROLE_ID
    for role in roles:
        if (role.get("name") or "").strip() == _DEFAULT_ROLE_NAME:
            return role.get("id") or _FALLBACK_ROLE_ID
    return _FALLBACK_ROLE_ID


_jwks_cache: Dict[str, Any] = {"keys": None, "fetched_at": 0.0}


class GoogleAuthError(Exception):
    """验签/建号失败；status_code 透传给 HTTPException。"""

    def __init__(self, detail: str, status_code: int = 401):
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def _fetch_jwks(force: bool = False) -> list:
    """拉取 Google JWKS（公开证书）。force=True 用于 kid 未命中时的强制刷新。"""
    now = time.time()
    cached = _jwks_cache["keys"]
    if not force and cached and now - _jwks_cache["fetched_at"] < _JWKS_CACHE_TTL:
        return cached
    url = (settings.GOOGLE_JWKS_URL or "").strip() or "https://www.googleapis.com/oauth2/v3/certs"
    headers = {}
    if url.startswith("https://api.github.com/"):
        headers["Accept"] = "application/vnd.github.raw+json"
    try:
        resp = httpx.get(url, timeout=10.0, follow_redirects=True, headers=headers)
        resp.raise_for_status()
        keys = (resp.json() or {}).get("keys") or []
    except Exception as exc:
        # 强制刷新失败时回退旧缓存（Google 新旧密钥有并存期，旧缓存可能仍能验签）
        if force and cached:
            logger.warning(f"[google_auth] JWKS 强制刷新失败，回退旧缓存: {exc}")
            return cached
        logger.warning(f"[google_auth] JWKS 拉取失败: {exc}")
        raise GoogleAuthError("登录服务暂不可用，请稍后再试", status_code=503)
    if not keys:
        raise GoogleAuthError("登录服务暂不可用，请稍后再试", status_code=503)
    _jwks_cache["keys"] = keys
    _jwks_cache["fetched_at"] = now
    return keys


def verify_google_id_token(credential: str) -> Dict[str, Any]:
    """验签 Google ID token，返回 claims（sub/email/email_verified/name/picture）。"""
    if not (settings.GOOGLE_OAUTH_CLIENT_ID or "").strip():
        raise GoogleAuthError("谷歌登录未启用", status_code=503)
    try:
        header = pyjwt.get_unverified_header(credential)
    except Exception:
        raise GoogleAuthError("登录凭据无效")
    if header.get("alg") != "RS256":
        raise GoogleAuthError("登录凭据无效")

    last_err = ""
    for force in (False, True):
        keys = _fetch_jwks(force=force)
        jwk = next((k for k in keys if k.get("kid") == header.get("kid")), None)
        if jwk is None:
            last_err = f"kid 未命中: {header.get('kid')!r}"
            continue
        try:
            key = pyjwt.PyJWK.from_dict(jwk).key
            claims = pyjwt.decode(
                credential,
                key=key,
                algorithms=["RS256"],
                audience=settings.GOOGLE_OAUTH_CLIENT_ID.strip(),
                issuer=_GOOGLE_ISSUER,
                leeway=_CLOCK_SKEW_LEEWAY_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
            return claims
        except pyjwt.ExpiredSignatureError:
            raise GoogleAuthError("登录凭据已过期，请刷新页面重试")
        except pyjwt.ImmatureSignatureError as exc:
            # 签名/aud 已通过，只是 iat 超前服务器时钟（时钟漂移）
            last_err = f"服务器时钟偏差: {exc}"
            continue
        except pyjwt.InvalidAudienceError:
            raise GoogleAuthError("登录凭据与站点不匹配")
        except pyjwt.PyJWTError as exc:
            last_err = str(exc)
    logger.warning(f"[google_auth] ID token 验签失败: {last_err}")
    raise GoogleAuthError("登录凭据无效")


def _create_google_user(claims: Dict[str, Any], sub: str, email: str) -> Dict[str, Any]:
    """谷歌首登自动建号：默认 user 角色、status=active，密码为随机值（不走账密通道）。"""
    username = f"google_{sub}"
    if len(username) > 32 or db_manager.get_user(username):
        # 极端冲突兜底（用户自注册占用了 google_ 前缀名）：随机后缀
        username = f"google_{uuid.uuid4().hex[:12]}"
    external_credentials: Dict[str, Any] = {"google": {"sub": sub}}
    if email:
        external_credentials["google"]["email"] = email
    user_id = f"user_{uuid.uuid4().hex[:8]}"
    hashed_password = get_password_hash(secrets.token_urlsafe(24))
    name = (str(claims.get("name") or "").strip() or None)
    success = db_manager.add_user(
        user_id=user_id,
        username=username,
        hashed_password=hashed_password,
        permissions=["user"],
        name=name,
        status="active",
        external_credentials=external_credentials,
    )
    if not success:
        raise GoogleAuthError("注册失败，请稍后再试", status_code=500)
    if email:
        db_manager.update_user(user_id, email=email)
    # 默认角色分配失败不阻塞登录（与邀请码注册口径一致，管理员可后台补授权）。
    # 角色 ID 按当前库动态解析（普通用户 → 系统角色 user），不再写死 role_e9351224。
    default_role_id = resolve_default_role_id()
    try:
        db_manager.add_user_project_role(
            build_upr_id(user_id, None, default_role_id), user_id, None, default_role_id
        )
    except Exception as role_err:
        logger.error(f"[google_auth] 新用户默认角色分配失败（不阻塞）: user_id={user_id!r} role_id={default_role_id!r} err={role_err}")
    user = db_manager.get_user(username)
    if not user:
        raise GoogleAuthError("注册失败，请稍后再试", status_code=500)
    logger.info(f"[google_auth] 谷歌首登自动建号: username={username!r} email={email or '-'}")
    return user


def google_login_sync(credential: str) -> Dict[str, Any]:
    """验签 → 匹配存量用户/自动建号 → 签发 token。

    同步实现（DB 与 JWKS 拉取均为同步调用），由端点用 run_in_threadpool 调度。
    """
    claims = verify_google_id_token(credential)
    sub = str(claims.get("sub") or "").strip()
    if not sub:
        raise GoogleAuthError("登录凭据无效")
    email = str(claims.get("email") or "").strip()
    email_verified = claims.get("email_verified") is True

    # 匹配优先级：google.sub 精确绑定 → email（仅 email_verified，Google 已验证邮箱所有权）
    user = IdentityService.get_user_by_google_sub(sub)
    if user is None and email_verified and email:
        user = IdentityService.get_user_by_email(email)

    if user is None:
        user = _create_google_user(claims, sub, email)

    if (user.get("status") or "active") != "active":
        raise GoogleAuthError("账号未启用，请联系管理员", status_code=403)

    username = user["username"]
    return {
        "access_token": create_access_token(data={"sub": username, "name": user.get("name") or username}),
        "refresh_token": create_refresh_token(data={"sub": username}),
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "username": username,
        "name": user.get("name") or "",
        "avatar_resource_id": user.get("avatar_resource_id"),
        "picture": str(claims.get("picture") or ""),
    }


class _InMemoryUploadFile:
    """适配 ResourceService.create_resource 的内存文件对象（同 wechat 模块的做法）。"""

    def __init__(self, content: bytes, filename: str, content_type: str):
        self._content = content
        self.filename = filename
        self.content_type = content_type

    async def read(self):
        return self._content


async def _create_avatar_resource(owner: str, image_bytes: bytes, content_type: str) -> Optional[int]:
    """把头像字节建成一条 resources 记录；失败返回 None。"""
    try:
        from app.core.db import AsyncSessionLocal
        from app.modules.admin.resource_manager.services.resource_service import ResourceService
        from app.modules.admin.resource_manager.models.resource import ResourceType
        ext_map = {'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/png': 'png',
                   'image/gif': 'gif', 'image/webp': 'webp', 'image/bmp': 'bmp'}
        ext = ext_map.get(content_type.split(';')[0].strip().lower(), 'jpg')
        filename = f"{owner}_avatar.{ext}"
        upload_file = _InMemoryUploadFile(image_bytes, filename, content_type)
        async with AsyncSessionLocal() as db:
            resource = await ResourceService.create_resource(
                db,
                file=upload_file,
                owner_id=owner,
                resource_type=ResourceType.IMAGE,
                category='avatar',
                description=f'谷歌头像：{owner}',
            )
        return getattr(resource, 'id', None)
    except Exception as e:
        logger.error(f'[google_auth] 创建头像资源失败: {e}', exc_info=True)
        return None


async def store_google_avatar_async(username: str, picture_url: str) -> None:
    """把 Google 头像下载转存为本站 resources（fire-and-forget）。

    境内服务器访问 Google 图床（lh3.googleusercontent.com）大概率超时，失败静默；
    仅在用户尚无头像时由端点调度，成功后写回 avatar_resource_id。
    """
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(picture_url)
            resp.raise_for_status()
        content_type = resp.headers.get("content-type", "image/jpeg")
        resource_id = await _create_avatar_resource(username, resp.content, content_type)
        if resource_id:
            user = db_manager.get_user(username)
            if user:
                db_manager.update_user(user["id"], avatar_resource_id=resource_id)
                logger.info(f"[google_auth] 谷歌头像转存成功: username={username!r} resource_id={resource_id}")
    except Exception as exc:
        logger.info(f"[google_auth] 头像转存失败（忽略，用户可在个人中心上传）: {exc}")
