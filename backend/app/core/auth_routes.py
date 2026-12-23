from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import copy
import re
import uuid
import logging
import asyncio

from fastapi.concurrency import run_in_threadpool
from app.core.database import db_manager, get_user_with_roles
from app.core.db import SessionLocal
from app.core.security import verify_password, create_access_token, create_refresh_token, decode_token, get_password_hash
from app.core.config import settings
from app.core.auth_service import AuthService, AuthServiceError, usp_password_hash
from app.core import rate_limit
from app.core.google_auth import (
    GoogleAuthError,
    google_login_sync,
    resolve_default_role_id,
    store_google_avatar_async,
)
from app.models.identity import RegisterInvite
from app.schemas.token import Token, RefreshToken
from app.schemas.user import User, UserLogin, UserCreate
from app.schemas.response import SuccessResponse
from app.services.working_time_service import WorkingTimeService, SYSTEM_DEFAULT_TIMEZONE
from app.services.identity_service import build_upr_id

logger = logging.getLogger(__name__)

from app.core import wechat_qr_auth

router = APIRouter()

# ── 邀请码注册（ORS-1250）────────────────────────────────────────────
# 注册接口历史上是无门槛开放端点（无验证无限流）——网页版上线后公网暴露面变大，
# 借邀请码注册改造一并收紧：邀请码必填 + 按 IP 限流 + 用户名/密码规则。
_USERNAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{2,31}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LEN = 8
# 注册限流（ORS-1521）：自 ORS-1250 的进程内内存实现迁 Redis（app/core/rate_limit.py），
# 进程重启不再清零；登录/谷歌登录共用同 IP 窗口口径，见 rate_limit 模块头注释。


def _consume_invite(code: str) -> RegisterInvite:
    """校验并原子消费一次邀请码（行级 UPDATE 防并发超用）。

    统一错误语不区分「不存在/已用尽/过期/停用」，避免泄露码的存在性。
    """
    db = SessionLocal()
    try:
        row = db.query(RegisterInvite).filter(RegisterInvite.code == (code or "").strip()).first()
        if row is None:
            raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        # 过期/停检在应用层判断（naive UTC 约定与项目其余时间列一致）
        if not row.is_active:
            raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        if row.expires_at is not None:
            expires = row.expires_at if row.expires_at.tzinfo is None else row.expires_at.astimezone(timezone.utc).replace(tzinfo=None)
            if expires < datetime.utcnow():
                raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        # 原子消费：UPDATE ... WHERE used_count < max_uses（并发下只有一个请求成功）
        updated = (
            db.query(RegisterInvite)
            .filter(RegisterInvite.id == row.id, RegisterInvite.used_count < RegisterInvite.max_uses)
            .update({"used_count": RegisterInvite.used_count + 1}, synchronize_session=False)
        )
        db.commit()
        if updated == 0:
            raise HTTPException(status_code=400, detail="邀请码无效或已失效")
        db.refresh(row)
        return row
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.error(f"[register] 邀请码校验异常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="注册失败，请稍后再试")
    finally:
        db.close()


class RegisterRequest(BaseModel):
    """网页版邀请码注册（ORS-1250）。

    与 UserCreate（管理员建号）分离：注册者不可自选 permissions/status，
    email 可选收集（仅存不发），邀请码必填。
    """
    username: str = Field(..., max_length=32, description="账号名：字母开头，3~32 位字母/数字/下划线/连字符")
    password: str = Field(..., min_length=8, max_length=64, description="密码：至少 8 位")
    invite_code: str = Field(..., max_length=64, description="管理员发放的邀请码")
    name: str = Field("", max_length=128, description="显示名（可选）")
    email: str = Field("", max_length=128, description="邮箱（可选，仅收集不验证）")


class ChangePasswordRequest(BaseModel):
    """自助修改登录密码（ORS-1250）：旧密码验证通过才允许改。"""
    old_password: str = Field(..., max_length=64)
    new_password: str = Field(..., min_length=8, max_length=64)

async def get_current_active_user_from_token(request: Request) -> Dict[str, Any]:
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        token = token[7:]
    elif not token and settings.ALLOW_JWT_QUERY_PARAM:
        # #10 修：仅当 config 开关打开时才从 URL 回退。
        # 回退用在 <a href> / window.open / <img src> 等无法自定义 Header 的场景；
        # 但 JWT 进 URL 会落浏览器历史 / Nginx access log / Referer，这里每次都打 WARNING 以便定位依赖路由。
        token = request.query_params.get("token", "")
        if token:
            import logging as _logging
            _logging.getLogger("DAS").warning(
                "[jwt] 通过 URL ?token= 回退（ALLOW_JWT_QUERY_PARAM=True）—— "
                f"path={request.url.path} client={request.client.host if request.client else '-'} "
                "生产请设 ALLOW_JWT_QUERY_PARAM=False 并用显式依赖替代"
            )
    elif not token and not settings.ALLOW_JWT_QUERY_PARAM:
        # 生产模式：直接拒绝 URL 回退，让依赖它的路由 401
        pass
    
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="无效的认证凭据",
            headers={"WWW-Authenticate": "Bearer"},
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

def require_permission(required_permission: str, project_id: str = None):
    def _match_permission(perm_pattern: str, required_perm: str) -> bool:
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
    
    async def permission_dependency(
        request: Request,
        current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
    ):
        if 'permissions' in current_user and isinstance(current_user['permissions'], (list, set)):
            if "admin" in current_user['permissions']:
                return current_user
            for perm in current_user['permissions']:
                if _match_permission(perm, required_permission):
                    return current_user
        
        if 'roles' in current_user and isinstance(current_user['roles'], dict):
            if "admin" in current_user['roles']:
                return current_user
            for role_permissions in current_user['roles'].values():
                if isinstance(role_permissions, (list, set)) and "admin" in role_permissions:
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

@router.post("/register", response_model=Token, summary="网页版邀请码注册")
def register(user_data: RegisterRequest, request: Request):
    """邀请码注册（ORS-1250）：校验邀请码 → 建号（status=active，permissions=["user"]）
    → 可选邮箱落库 → 可选自动加入邀请码绑定的项目 → 直接签发登录态（免二次登录）。

    用户名规则：字母开头 3~32 位（排除 wechat_ 前缀——那是微信 openid HMAC 账号的命名空间）；
    密码 ≥8 位；同 IP 每小时最多 10 次尝试。
    """
    client_ip = request.client.host if request.client else "unknown"
    # 注册限流（ORS-1521）：同 IP 一小时最多 10 次，先查后写；fail-open 由 rate_limit 兜底
    if rate_limit.register_ip_would_exceed(client_ip) or rate_limit.register_ip_hit(client_ip):
        raise HTTPException(status_code=429, detail="注册尝试过于频繁，请稍后再试")

    username = user_data.username.strip()
    if not _USERNAME_RE.match(username):
        raise HTTPException(status_code=400, detail="账号名需字母开头、3~32 位字母/数字/下划线/连字符")
    if username.lower().startswith("wechat"):
        raise HTTPException(status_code=400, detail="该账号名不可用")
    if len(user_data.password) < MIN_PASSWORD_LEN:
        raise HTTPException(status_code=400, detail="密码至少 8 位")
    email = (user_data.email or "").strip()
    if email and not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")

    invite = _consume_invite(user_data.invite_code)

    if db_manager.get_user(username):
        raise HTTPException(status_code=400, detail="账号名已被使用")

    user_id = f"user_{uuid.uuid4().hex[:8]}"
    hashed_password = get_password_hash(user_data.password)
    # 注册用户直接 active（inactive 是管理员建号的默认待启用态；邀请码注册即用）
    success = db_manager.add_user(
        user_id=user_id,
        username=username,
        hashed_password=hashed_password,
        permissions=["user"],
        name=(user_data.name or "").strip() or None,
        status="active",
    )
    if not success:
        raise HTTPException(status_code=500, detail="注册失败，请稍后再试")

    if email:
        # users.email 为可空新列（schema_sync 自动同步）；update_user 动态 setattr 支持
        db_manager.update_user(user_id, email=email)

    # 默认角色动态解析（普通用户 → 系统角色 user）；此前硬编码 role_e9351224 在各环境都不存在
    default_role_id = resolve_default_role_id()
    user_project_role_id = build_upr_id(user_id, None, default_role_id)
    try:
        db_manager.add_user_project_role(user_project_role_id, user_id, None, default_role_id)
    except Exception as role_err:
        logger.error(f"[register] 新用户默认角色分配失败（不阻塞注册）: user_id={user_id!r} role_id={default_role_id!r} err={role_err}")

    # 邀请码绑定了项目 → 自动加入（role=user；失败不阻塞注册，管理员可后台补授权）
    if invite.project_id:
        try:
            db_manager.add_user_project_role(
                build_upr_id(user_id, invite.project_id, "user"), user_id, invite.project_id, "user"
            )
        except Exception as bind_err:
            logger.error(f"[register] 邀请码绑定项目失败（不阻塞注册）: user_id={user_id!r} project={invite.project_id!r} err={bind_err}")

    logger.info(f"[register] 邀请码注册成功: username={username!r} invite_id={invite.id} ip={client_ip}")

    # 注册即登录：直接签发与 /login 同构的 token，前端免二次输入
    return Token(
        access_token=create_access_token(data={"sub": username, "name": (user_data.name or "").strip() or username}),
        refresh_token=create_refresh_token(data={"sub": username}),
        token_type="bearer",
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        username=username,
    )


@router.post("/change-password", summary="自助修改登录密码")
async def change_password(
    data: ChangePasswordRequest,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """登录态下自助改密。旧密码按这次登录会核对的那一列来验。

    配了 USP 密码的，网页登录读的是 external_credentials.usp.password，
    所以新密码写回这一列，改完立刻生效。没有 USP 密码的账号仍只改 password_hash。
    """
    username: str = current_user.get("username") or ""
    user = db_manager.get_user(username)
    if not user:
        raise HTTPException(status_code=404, detail="用户不存在")
    stored_usp = usp_password_hash(user)
    old_hash = stored_usp or user.get("password_hash") or ""
    if not verify_password(data.old_password, old_hash):
        raise HTTPException(status_code=400, detail="当前密码不正确")
    if len(data.new_password) < MIN_PASSWORD_LEN:
        raise HTTPException(status_code=400, detail="新密码至少 8 位")
    new_hash = get_password_hash(data.new_password)
    updates: Dict[str, Any] = {"password_hash": new_hash}
    if stored_usp:
        creds = copy.deepcopy(user.get("external_credentials") or {})
        usp = creds.get("usp")
        if not isinstance(usp, dict):
            usp = {}
            creds["usp"] = usp
        usp["password"] = new_hash
        updates["external_credentials"] = creds
    if not db_manager.update_user(user["id"], **updates):
        raise HTTPException(status_code=500, detail="修改失败，请稍后再试")
    return {"code": 200, "message": "密码已更新"}

@router.post("/login", response_model=Token, summary="用户登录")
def login(user_data: UserLogin, request: Request):
    """登录限流（ORS-1521）：同 IP 5 分钟 20 次 + 同账号连续失败 5 次锁 15 分钟。

    先查后写：超限请求直接 429、不产生写入；Redis 不可达时 fail-open 放行
    （限流组件故障不能挡登录）。账号失败锁由管理员后台重置密码清除（admin users 更新接口）。
    """
    client_ip = request.client.host if request.client else "unknown"
    if rate_limit.login_ip_would_exceed(client_ip) or rate_limit.login_account_locked(user_data.username):
        raise HTTPException(status_code=429, detail="尝试过于频繁，请稍后再试")
    rate_limit.login_ip_hit(client_ip)
    try:
        result = AuthService.login(user_data.username, user_data.password)
    except AuthServiceError as e:
        if e.status_code == 401:
            rate_limit.login_record_failure(user_data.username)
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    rate_limit.login_record_success(user_data.username)
    return Token(**result)


class GoogleLoginRequest(BaseModel):
    """谷歌登录（ORS-1521）：前端 Google Identity Services 按钮返回的 ID token。"""
    credential: str = Field(..., max_length=4096, description="Google ID token（JWT）")


@router.post("/google", summary="谷歌登录")
async def google_login(data: GoogleLoginRequest, request: Request):
    """谷歌账号登录：GIS ID token 验签 → 匹配/自动建号 → 签发与 /login 同构登录态。

    限流与 /login 共用同 IP 窗口；验签与建号（同步 DB/JWKS 调用）跑线程池不阻塞事件循环；
    响应额外带 username/name/avatar_resource_id，前端登录后回填 store 与头像。
    头像转存 fire-and-forget（境内服务器访问 Google 图床可能超时，失败静默）。
    """
    client_ip = request.client.host if request.client else "unknown"
    if rate_limit.login_ip_would_exceed(client_ip) or rate_limit.login_ip_hit(client_ip):
        raise HTTPException(status_code=429, detail="尝试过于频繁，请稍后再试")
    try:
        result = await run_in_threadpool(google_login_sync, data.credential)
    except GoogleAuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    if not result.get("avatar_resource_id") and result.get("picture"):
        asyncio.create_task(store_google_avatar_async(result["username"], result["picture"]))
    result.pop("picture", None)
    return result

class WeChatQrTicketRequest(BaseModel):
    """微信扫码登录：回调成功页 postMessage 回传的一次性 ticket。"""
    ticket: str = Field(..., max_length=512, description="微信扫码登录一次性票据")


@router.get("/wechat/qr/status", summary="微信扫码登录可用状态")
def wechat_qr_status():
    """供登录页判断是否展示「微信扫码登录」入口（AppID/Secret/回调地址缺省即关闭）。"""
    return {"enabled": wechat_qr_auth.qr_login_enabled()}


@router.post("/wechat/qr/authorize", summary="获取微信扫码登录授权地址")
def wechat_qr_authorize():
    """生成一次性 state 并返回开放平台 qrconnect 授权地址（前端弹窗打开）。"""
    try:
        state = wechat_qr_auth.create_state()
        url = wechat_qr_auth.build_qrconnect_url(state)
    except wechat_qr_auth.WeChatQrAuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    return {"url": url}


@router.get("/wechat/qr/callback", response_class=HTMLResponse, summary="微信扫码登录回调")
async def wechat_qr_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
):
    """微信开放平台扫码授权回调：校验 state → code 换 unionid → 匹配/建号 → 发一次性 ticket。

    响应是极简 HTML 回调页：同源 postMessage 把 ticket（或错误文案）回登录页并自动关闭弹窗；
    真正的 token 由 /wechat/qr/exchange 用 ticket 换取，不出现在 URL 里。
    """
    def _render_error(message: str) -> HTMLResponse:
        return HTMLResponse(wechat_qr_auth.render_callback_html(error=message))

    # 延迟导入：app.wechat 包初始化会导入 wechat.py，而 wechat.py 又导入本模块，顶层导入会循环
    from app.wechat.services.wechat_service import wechat_service

    try:
        if not wechat_qr_auth.qr_login_enabled():
            return _render_error("微信扫码登录未启用")
        try:
            state_ok = await run_in_threadpool(wechat_qr_auth.consume_state, state)
        except wechat_qr_auth.WeChatQrAuthError as e:
            return _render_error(e.detail)
        if not state_ok:
            return _render_error("登录会话已失效，请重新扫码")
        if not code:
            return _render_error("微信授权已取消，请重新扫码")

        app_id = (settings.WECHAT_OPEN_APP_ID or "").strip()
        app_secret = (settings.WECHAT_OPEN_APP_SECRET or "").strip()
        logger.info(f"[wechat_qr] 收到扫码授权回调 ip={request.client.host if request.client else '-'}")
        auth_result = await wechat_service.get_openid(code, app_id, app_secret)
        if not auth_result or "openid" not in auth_result:
            logger.warning(f"[wechat_qr] code 换 openid 失败: {auth_result}")
            return _render_error("微信授权失败，请重试")

        openid = str(auth_result.get("openid") or "").strip()
        unionid = str(auth_result.get("unionid") or "").strip()
        nickname = ""
        if not unionid:
            # 部分情况下 access_token 响应不带 unionid，需再调 sns/userinfo 获取
            userinfo = await wechat_service.get_sns_userinfo(auth_result.get("access_token"), openid)
            if userinfo and "openid" in userinfo:
                unionid = str(userinfo.get("unionid") or "").strip()
                nickname = str(userinfo.get("nickname") or "")
        if not unionid:
            logger.warning("[wechat_qr] 未获取到 unionid（确认公众号与网站应用同开放平台账号）")
            return _render_error("未获取到微信统一身份（unionid），请确认公众号与网站应用已绑定同一开放平台账号")

        try:
            user = await run_in_threadpool(
                wechat_qr_auth.resolve_or_create_user_by_unionid,
                unionid,
                openid,
                nickname or None,
            )
            ticket = await run_in_threadpool(wechat_qr_auth.create_ticket, user["username"])
        except wechat_qr_auth.WeChatQrAuthError as e:
            return _render_error(e.detail)
        logger.info(f"[wechat_qr] 扫码回调匹配用户成功 username={user['username']!r}")
        return HTMLResponse(wechat_qr_auth.render_callback_html(ticket=ticket))
    except Exception as exc:
        logger.error(f"[wechat_qr] 扫码回调异常: {exc}", exc_info=True)
        return _render_error("微信扫码登录失败，请稍后重试")


@router.post("/wechat/qr/exchange", summary="微信扫码票据换取登录凭证")
async def wechat_qr_exchange(data: WeChatQrTicketRequest):
    """用回调页带回的一次性 ticket 换平台双 token（一次性消费，短时效）。"""
    try:
        return await run_in_threadpool(wechat_qr_auth.login_by_ticket, data.ticket)
    except wechat_qr_auth.WeChatQrAuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/refresh", response_model=Token, summary="刷新访问令牌")
def refresh(refresh_token_data: RefreshToken):
    try:
        result = AuthService.refresh_token(refresh_token_data.refresh_token)
        return Token(**result)
    except AuthServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)

@router.get("/me", response_model=User, summary="获取当前用户信息")
async def get_current_user(request: Request):
    token = request.headers.get("Authorization", "")
    token = token[7:]
    try:
        result = AuthService.get_user_info(token)
        return User(**result)
    except AuthServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


def _resolve_user_id(current_user: Dict[str, Any]) -> str:
    """当前用户 users.id：token 载荷形态不一，统一回查一次。"""
    user_id = current_user.get("id") or current_user.get("user_id")
    if user_id:
        return user_id
    username = current_user.get("username")
    user = db_manager.get_user(username) if username else None
    if not user:
        raise HTTPException(status_code=400, detail="无法定位当前用户")
    return user["id"]


class TimezoneUpdate(BaseModel):
    """用户自助更新时区。

    locked=True 表示锁定，锁定后前端自动上报（每次登录检测不一致就覆盖）不再生效，
    适用于外派/长期跨时区办公人员。

    source 用于溯源：浏览器静默上报为 browser，用户在个人中心手工选择为 manual。
    """
    timezone: str
    locked: bool = False
    source: str = "manual"


@router.patch("/me/timezone", summary="更新当前用户时区（可锁定）")
async def update_my_timezone(
    data: TimezoneUpdate,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    tz_name = (data.timezone or "").strip()
    if not tz_name:
        raise HTTPException(status_code=400, detail="时区不能为空")
    try:
        ZoneInfo(tz_name)
    except Exception:
        raise HTTPException(status_code=400, detail=f"非法时区: {tz_name}")

    source = (data.source or "manual").strip().lower()
    if source not in ("browser", "manual", "system"):
        source = "manual"

    user_id = _resolve_user_id(current_user)
    ok = db_manager.update_user(
        user_id,
        timezone=tz_name,
        timezone_locked=1 if data.locked else 0,
        timezone_source=source,
        timezone_updated_at=datetime.utcnow(),
    )
    if not ok:
        raise HTTPException(status_code=500, detail="更新时区失败")

    return {
        "code": 200,
        "message": "时区已更新",
        "timezone": tz_name,
        "locked": bool(data.locked),
    }


@router.get("/me/timezone", summary="获取当前用户时区设置")
async def get_my_timezone(
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    user_id = _resolve_user_id(current_user)
    user = db_manager.get_user_by_id(user_id) if user_id else None
    return {
        "timezone": (user or {}).get("timezone"),
        "locked": bool((user or {}).get("timezone_locked")),
        "source": (user or {}).get("timezone_source"),
        "updated_at": (user or {}).get("timezone_updated_at"),
        "system_default": SYSTEM_DEFAULT_TIMEZONE,
        "detected": None,
    }

