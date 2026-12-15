"""基于 Redis 的公网认证限流（ORS-1521）。

口径（2026-12-15 用户评审定稿）：
- 登录（/auth/login、/auth/google）：同 IP 每 5 分钟最多 20 次；
  同账号连续失败 5 次锁定 15 分钟。只锁账号不锁 IP——办公室共享出口 IP，
  一人失误不应锁全公司；管理员后台重置该用户密码即解锁。
- 注册（/auth/register）：同 IP 每小时最多 10 次（自 ORS-1250 的进程内内存
  实现迁移，迁 Redis 后进程重启不再清零）。
- 先查后写：已超限的请求直接拒绝、不再写入，被撞库时写入量有硬上限。
- fail-open：Redis 不可达时放行并记 WARNING——限流组件自身故障不能挡登录。
- key 全部带 ors:rl: 前缀。本实例与 GitLab 内置 Redis 共用（db 隔离），
  任务队列同库（tasks 模块），前缀互不冲突。

不覆盖微信 OAuth 通道（/api/wechat/*）：公众号回调触发的登录是微信侧行为，
限流会误伤正常关注/打开流程；扫码轮询二期接入时按同前缀扩展。
"""
import logging
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)

_KEY_PREFIX = "ors:rl:"

LOGIN_IP_WINDOW_SEC = 300
LOGIN_IP_MAX = 20
LOGIN_FAIL_LOCK_SEC = 900
LOGIN_FAIL_MAX = 5
REGISTER_WINDOW_SEC = 3600
REGISTER_MAX_PER_WINDOW = 10

_client = None


def _get_client():
    """模块级懒加载单例（同步客户端：调用方都是线程池内的 def 端点）。"""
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


def _hit(key: str, ttl: int) -> Optional[int]:
    """INCR + 首次过期；返回当前计数，Redis 不可用返回 None（调用方 fail-open）。"""
    try:
        client = _get_client()
        pipe = client.pipeline()
        pipe.incr(key)
        pipe.ttl(key)
        count, ttl_left = pipe.execute()
        if ttl_left is None or int(ttl_left) < 0:
            client.expire(key, ttl)
        return int(count)
    except Exception as exc:
        logger.warning(f"[rate_limit] Redis 不可用，fail-open: {exc}")
        return None


def _peek(key: str) -> Optional[int]:
    try:
        val = _get_client().get(key)
        return int(val) if val is not None else 0
    except Exception as exc:
        logger.warning(f"[rate_limit] Redis 不可用，fail-open: {exc}")
        return None


def _clear(key: str) -> None:
    try:
        _get_client().delete(key)
    except Exception as exc:
        logger.warning(f"[rate_limit] 清理计数失败（忽略）: {exc}")


def _login_ip_key(client_ip: str) -> str:
    return f"{_KEY_PREFIX}login:ip:{client_ip}"


def _login_fail_key(username: str) -> str:
    return f"{_KEY_PREFIX}login:fail:{(username or '').strip().lower()}"


def login_ip_would_exceed(client_ip: str) -> bool:
    """先查：该 IP 当前窗口是否已超限（超限则调用方直接 429，不再写入）。"""
    count = _peek(_login_ip_key(client_ip))
    return count is not None and count >= LOGIN_IP_MAX


def login_ip_hit(client_ip: str) -> bool:
    """允许尝试时写入计数；返回 True=写入后已超限（调用方仍应拒绝，双保险）。"""
    count = _hit(_login_ip_key(client_ip), LOGIN_IP_WINDOW_SEC)
    return count is not None and count > LOGIN_IP_MAX


def login_account_locked(username: str) -> bool:
    count = _peek(_login_fail_key(username))
    return count is not None and count >= LOGIN_FAIL_MAX


def login_record_failure(username: str) -> None:
    _hit(_login_fail_key(username), LOGIN_FAIL_LOCK_SEC)


def login_record_success(username: str) -> None:
    _clear(_login_fail_key(username))


def clear_login_locks(username: str) -> None:
    """管理员重置该用户密码后调用：清除账号失败锁（IP 窗口不清理）。"""
    if username:
        _clear(_login_fail_key(username))


def register_ip_would_exceed(client_ip: str) -> bool:
    count = _peek(f"{_KEY_PREFIX}register:ip:{client_ip}")
    return count is not None and count >= REGISTER_MAX_PER_WINDOW


def register_ip_hit(client_ip: str) -> bool:
    count = _hit(f"{_KEY_PREFIX}register:ip:{client_ip}", REGISTER_WINDOW_SEC)
    return count is not None and count > REGISTER_MAX_PER_WINDOW
