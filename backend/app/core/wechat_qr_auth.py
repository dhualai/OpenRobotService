"""微信开放平台网站应用扫码登录（ORS-1521 二期）。

链路：
  前端点击「微信扫码登录」→ POST /auth/wechat/qr/authorize 取 qrconnect 授权地址
  → 弹窗打开微信扫码页（scope=snsapi_login）→ 扫码确认后微信回调
  GET /auth/wechat/qr/callback?code&state → 后端 code 换 access_token/unionid
  → 按 unionid 匹配用户（未命中自动建号）→ 生成一次性短时效 ticket
  → 回调页 postMessage 回登录页 → POST /auth/wechat/qr/exchange 用 ticket 换双 token。

安全要点：
- state 与 ticket 均存 Redis（前缀 ors:wxqr:）且一次性消费（pipeline get+delete），
  前者防 CSRF，后者保证 token 不进 URL 且不可重放；
- Redis 不可用时 fail-closed（503），不允许绕过 state/ticket 校验；
- 不落库密码以外任何微信侧敏感信息，只保存 unionid / openid / 昵称。
"""
import copy
import json
import logging
import secrets
import uuid
from typing import Any, Dict, Optional
from urllib.parse import urlencode

from app.core.config import settings
from app.core.database import db_manager
from app.core.google_auth import resolve_default_role_id
from app.core.security import create_access_token, create_refresh_token, get_password_hash
from app.services.identity_service import IdentityService, build_upr_id

logger = logging.getLogger(__name__)

_KEY_PREFIX = "ors:wxqr:"
STATE_TTL_SEC = 600
TICKET_TTL_SEC = 120
QR_MESSAGE_TYPE = "ors-wechat-qr-result"
_QRCONNECT_ENDPOINT = "https://open.weixin.qq.com/connect/qrconnect"

_client = None


class WeChatQrAuthError(Exception):
    """扫码登录失败；status_code 透传给 HTTPException / 回调页。"""

    def __init__(self, detail: str, status_code: int = 401):
        self.detail = detail
        self.status_code = status_code
        super().__init__(detail)


def _get_client():
    """模块级懒加载 Redis 单例（与 rate_limit 同一实例、前缀隔离）。"""
    global _client
    if _client is None:
        import redis
        _client = redis.Redis.from_url(
            f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}",
            decode_responses=True,
            socket_connect_timeout=1.5,
            socket_timeout=1.5,
        )
    return _client


def qr_login_enabled() -> bool:
    """网站应用 AppID/Secret/回调地址齐备才启用扫码登录（缺省关闭，不暴露入口）。"""
    return bool(
        (settings.WECHAT_OPEN_APP_ID or "").strip()
        and (settings.WECHAT_OPEN_APP_SECRET or "").strip()
        and (settings.WECHAT_OPEN_QR_REDIRECT_URI or "").strip()
    )


def build_qrconnect_url(state: str) -> str:
    """拼微信开放平台 qrconnect 扫码授权地址。"""
    if not qr_login_enabled():
        raise WeChatQrAuthError("微信扫码登录未启用", status_code=503)
    params = urlencode(
        {
            "appid": settings.WECHAT_OPEN_APP_ID.strip(),
            "redirect_uri": settings.WECHAT_OPEN_QR_REDIRECT_URI.strip(),
            "response_type": "code",
            "scope": "snsapi_login",
            "state": state,
        }
    )
    return f"{_QRCONNECT_ENDPOINT}?{params}#wechat_redirect"


def _consume_once(key: str) -> Optional[str]:
    """原子读出并删除（一次性消费）。Redis 异常 fail-closed 抛 503。"""
    try:
        client = _get_client()
        pipe = client.pipeline()
        pipe.get(key)
        pipe.delete(key)
        value, _ = pipe.execute()
        return value
    except Exception as exc:
        logger.warning(f"[wechat_qr] Redis 不可用，拒绝扫码登录: {exc}")
        raise WeChatQrAuthError("登录服务暂不可用，请稍后再试", status_code=503)


def create_state() -> str:
    state = secrets.token_urlsafe(24)
    try:
        _get_client().set(f"{_KEY_PREFIX}state:{state}", "1", ex=STATE_TTL_SEC)
    except Exception as exc:
        logger.warning(f"[wechat_qr] 写入 state 失败: {exc}")
        raise WeChatQrAuthError("登录服务暂不可用，请稍后再试", status_code=503)
    return state


def consume_state(state: Optional[str]) -> bool:
    value = (state or "").strip()
    if not value:
        return False
    return _consume_once(f"{_KEY_PREFIX}state:{value}") == "1"


def create_ticket(username: str) -> str:
    ticket = secrets.token_urlsafe(32)
    try:
        _get_client().set(f"{_KEY_PREFIX}ticket:{ticket}", username, ex=TICKET_TTL_SEC)
    except Exception as exc:
        logger.warning(f"[wechat_qr] 写入 ticket 失败: {exc}")
        raise WeChatQrAuthError("登录服务暂不可用，请稍后再试", status_code=503)
    return ticket


def consume_ticket(ticket: Optional[str]) -> Optional[str]:
    value = (ticket or "").strip()
    if not value:
        return None
    return _consume_once(f"{_KEY_PREFIX}ticket:{value}")


def _merge_wechat_cred(user: Dict[str, Any], fields: Dict[str, str]) -> None:
    """把指定字段合并进 external_credentials.wechat（仅变更时写库）。"""
    creds = copy.deepcopy(user.get("external_credentials") or {})
    wechat_cred = creds.get("wechat")
    if not isinstance(wechat_cred, dict):
        wechat_cred = {}
    changed = False
    for key, value in fields.items():
        if value and wechat_cred.get(key) != value:
            wechat_cred[key] = value
            changed = True
    if not changed:
        return
    creds["wechat"] = wechat_cred
    if db_manager.update_user(user["id"], external_credentials=creds):
        user["external_credentials"] = creds


def _create_qr_user(unionid: str, website_openid: str, nickname: Optional[str]) -> Dict[str, Any]:
    """扫码登录未命中存量用户：按 unionid 自动建号（默认 user 角色、随机密码）。"""
    username = f"wxqr_{unionid[:10]}"
    if len(username) > 32 or db_manager.get_user(username):
        username = f"wxqr_{uuid.uuid4().hex[:12]}"
    user_id = f"user_{uuid.uuid4().hex[:8]}"
    wechat_cred: Dict[str, str] = {"unionid": unionid}
    if website_openid:
        wechat_cred["website_openid"] = website_openid
    name = (str(nickname or "").strip() or None)
    if name:
        name = name[:128]
    success = db_manager.add_user(
        user_id=user_id,
        username=username,
        hashed_password=get_password_hash(secrets.token_urlsafe(24)),
        permissions=["user"],
        name=name,
        status="active",
        external_credentials={"wechat": wechat_cred},
    )
    if not success:
        raise WeChatQrAuthError("注册失败，请稍后再试", status_code=500)
    default_role_id = resolve_default_role_id()
    try:
        db_manager.add_user_project_role(
            build_upr_id(user_id, None, default_role_id), user_id, None, default_role_id
        )
    except Exception as role_err:
        logger.error(
            f"[wechat_qr] 新用户默认角色分配失败（不阻塞）: user_id={user_id!r} "
            f"role_id={default_role_id!r} err={role_err}"
        )
    user = db_manager.get_user(username)
    if not user:
        raise WeChatQrAuthError("注册失败，请稍后再试", status_code=500)
    logger.info(f"[wechat_qr] 扫码首登自动建号: username={username!r} unionid={unionid[:8]}***")
    return user


def resolve_or_create_user_by_unionid(
    unionid: str, website_openid: str = "", nickname: Optional[str] = None
) -> Dict[str, Any]:
    """按 unionid 匹配用户；未命中自动建号；账号停用直接拒绝。"""
    uid = (unionid or "").strip()
    if not uid:
        raise WeChatQrAuthError("未获取到微信统一身份（unionid），请稍后重试", status_code=400)
    user = IdentityService.get_user_by_wechat_unionid(uid)
    if user is None:
        user = _create_qr_user(uid, (website_openid or "").strip(), nickname)
    elif website_openid:
        # 公众号侧回填的老用户没有网站应用 openid，顺手补齐（仅首次写库）
        _merge_wechat_cred(user, {"website_openid": website_openid.strip()})
    if (user.get("status") or "active") != "active":
        raise WeChatQrAuthError("账号未启用，请联系管理员", status_code=403)
    return user


def issue_login_result(user: Dict[str, Any]) -> Dict[str, Any]:
    """签发与 /auth/google 同构的登录响应。"""
    username = user["username"]
    return {
        "access_token": create_access_token(data={"sub": username, "name": user.get("name") or username}),
        "refresh_token": create_refresh_token(data={"sub": username}),
        "token_type": "bearer",
        "expires_in": settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        "username": username,
        "name": user.get("name") or "",
        "avatar_resource_id": user.get("avatar_resource_id"),
    }


def login_by_ticket(ticket: Optional[str]) -> Dict[str, Any]:
    """一次性 ticket 换取登录态。"""
    username = consume_ticket(ticket)
    if not username:
        raise WeChatQrAuthError("二维码登录已失效，请重新扫码", status_code=401)
    user = db_manager.get_user(username)
    if not user:
        raise WeChatQrAuthError("登录凭据无效", status_code=401)
    if (user.get("status") or "active") != "active":
        raise WeChatQrAuthError("账号未启用，请联系管理员", status_code=403)
    return issue_login_result(user)


def render_callback_html(ticket: Optional[str] = None, error: Optional[str] = None) -> str:
    """回调结果页：同源 postMessage 回登录页并自关弹窗（token/ticket 不落日志）。"""
    payload = json.dumps(
        {"type": QR_MESSAGE_TYPE, "ticket": ticket or "", "error": error or ""},
        ensure_ascii=False,
    ).replace("</", "<\\/")
    ok_text = json.dumps("微信扫码登录成功，请返回原窗口", ensure_ascii=False)
    err_text = json.dumps(error or "微信扫码登录失败，请返回原窗口重试", ensure_ascii=False)
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        "<title>微信扫码登录</title>"
        "<style>body{margin:0;min-height:90vh;display:flex;align-items:center;justify-content:center;"
        "font:15px/1.6 system-ui,-apple-system,'PingFang SC','Microsoft YaHei',sans-serif;color:#475569;"
        "background:#fff;text-align:center;padding:24px;box-sizing:border-box}</style></head><body>"
        "<div id=\"msg\"></div>"
        "<script>(function(){var msg=" + payload + ";"
        "var el=document.getElementById('msg');"
        "el.textContent=msg.ticket?" + ok_text + ":" + err_text + ";"
        "try{if(window.opener){window.opener.postMessage(msg,window.location.origin);}}catch(e){}"
        "setTimeout(function(){try{window.close();}catch(e){}},300);})();</script>"
        "</body></html>"
    )
