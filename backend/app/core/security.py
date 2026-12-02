from datetime import datetime, timedelta
from typing import Optional, Union, Any
from jose import JWTError, jwt
from passlib.context import CryptContext
from .config import settings
import uuid
import threading
import time
import logging

logger = logging.getLogger(__name__)

pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验密。空 hashed_password（NULL / 空串 / 缺失）一律视为密码未设置，返回 False 不抛异常。

    N1 修：passlib CryptContext.verify 收到 None 或空串会抛 TypeError，
    这里前置判空 + 兼容 hashed_password 为 dict 等异常形态（历史 ORM 兼容）。
    """
    if not hashed_password:
        return False
    if not isinstance(hashed_password, str):
        return False
    truncated_password = plain_password[:72]
    try:
        return pwd_context.verify(truncated_password, hashed_password)
    except Exception:
        # passlib 收到畸形 hash（非 pbkdf2_sha256 格式）会抛 ValueError/UnknownHashError；
        # 统一吞掉返回 False，让调用方拿到一致的"密码不匹配"语义
        return False


def get_password_hash(password: str) -> str:
    truncated_password = password[:72]
    return pwd_context.hash(truncated_password)


# ---------------------------------------------------------------------------
# Refresh token blacklist（#8 修）
#
# 设计：单实例 FastAPI，用进程内 dict 存 jti → 过期时间戳；
# 多实例部署需换成 Redis，此 blacklist 不跨进程。
# 每条 refresh token 自带 jti（唯一 ID）和 exp（过期时间）；
# 被刷新（rotation）时老 jti 进 blacklist，过期自动清除。
# ---------------------------------------------------------------------------

_refresh_blacklist: dict[str, float] = {}
_refresh_blacklist_lock = threading.Lock()
_refresh_blacklist_next_cleanup = 0.0
_REFRESH_BLACKLIST_CLEANUP_INTERVAL = 3600  # 1 小时扫一次


def _maybe_cleanup_blacklist() -> None:
    now = time.time()
    global _refresh_blacklist_next_cleanup
    if now < _refresh_blacklist_next_cleanup:
        return
    with _refresh_blacklist_lock:
        expired = [jti for jti, exp in _refresh_blacklist.items() if exp < now]
        for jti in expired:
            del _refresh_blacklist[jti]
    _refresh_blacklist_next_cleanup = now + _REFRESH_BLACKLIST_CLEANUP_INTERVAL


def blacklist_refresh_token(jti: str, exp_unix: float) -> None:
    """刷新成功后把老 refresh token 的 jti 注销，有效期到 exp_unix。"""
    if not jti:
        return
    with _refresh_blacklist_lock:
        _refresh_blacklist[jti] = exp_unix
    _maybe_cleanup_blacklist()
    logger.debug(f"[refresh_blacklist] added jti={jti} exp={exp_unix} active={len(_refresh_blacklist)}")


def is_refresh_token_blacklisted(jti: Optional[str]) -> bool:
    """检查 jti 是否已被注销。None 一律通过（access token 没 jti）。"""
    if not jti:
        return False
    _maybe_cleanup_blacklist()
    with _refresh_blacklist_lock:
        return jti in _refresh_blacklist


# ---------------------------------------------------------------------------
# JWT 签发
# ---------------------------------------------------------------------------


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    # #11 修：把 token 绑定到本服务的 iss/aud，防止 SECRET_KEY 被其他系统拿到后跨服务冒用
    to_encode.update({
        "exp": expire,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    })
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt


def create_refresh_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """签发 refresh token。自动注入 jti（唯一 ID，供 blacklist 用）、type=refresh、iss/aud。"""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    to_encode.update({
        "exp": expire,
        "type": "refresh",
        "jti": uuid.uuid4().hex,  # 唯一标识；refresh 轮换时老 jti 进 blacklist
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
    })
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt


def decode_token(token: str) -> Optional[dict]:
    try:
        # #11 修：强制校验 iss/aud；algorithms 锁单一值不再从 config 动态读
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            issuer=settings.JWT_ISSUER,
            audience=settings.JWT_AUDIENCE,
            options={"require": ["exp"]},  # exp 必填；iss/aud 已通过参数强制
        )

        # refresh token 必须检查 blacklist（access token 没 jti，跳过）
        if payload.get("type") == "refresh":
            jti = payload.get("jti")
            if is_refresh_token_blacklisted(jti):
                logger.warning(f"[jwt] 刷新令牌已被注销: jti={jti}")
                return None

        return payload
    except JWTError as e:
        logger.debug(f"[jwt] 解码失败: {e}")
        return None
