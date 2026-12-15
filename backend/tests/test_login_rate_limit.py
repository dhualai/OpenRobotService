"""登录/注册 Redis 限流（ORS-1521）。

FakeRedis 内存桩替代真实 Redis；端点级用例直接以普通函数调用 FastAPI 端点
（login/register 均为 def，FastAPI 线程池执行，函数直调语义一致）。
"""
import pytest
from fastapi import HTTPException


class _FakePipe:
    def __init__(self, r):
        self._r = r
        self._cmds = []

    def incr(self, key):
        self._cmds.append(("incr", key))
        return self

    def ttl(self, key):
        self._cmds.append(("ttl", key))
        return self

    def execute(self):
        return [getattr(self._r, op)(key) for op, key in self._cmds]


class FakeRedis:
    """内存版 redis 客户端，仅覆盖 rate_limit 用到的命令；fail=True 模拟 Redis 不可达。"""

    def __init__(self, fail: bool = False):
        self._data = {}
        self._ttl = {}
        self.fail = fail

    def _check(self):
        if self.fail:
            raise ConnectionError("redis down")

    def get(self, key):
        self._check()
        return self._data.get(key)

    def incr(self, key):
        self._check()
        self._data[key] = int(self._data.get(key, 0)) + 1
        return self._data[key]

    def ttl(self, key):
        self._check()
        return self._ttl.get(key, -1)

    def expire(self, key, seconds):
        self._check()
        self._ttl[key] = seconds
        return True

    def delete(self, key):
        self._check()
        self._data.pop(key, None)
        self._ttl.pop(key, None)
        return 1

    def pipeline(self):
        return _FakePipe(self)


def _request(ip: str = "1.2.3.4"):
    from starlette.requests import Request
    return Request({"type": "http", "client": (ip, 5000)})


# ── 函数级：IP 窗口 ──

def test_login_ip_window_allows_twenty_then_exceeds(monkeypatch):
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())
    for _ in range(20):
        assert rate_limit.login_ip_hit("1.2.3.4") is False
    assert rate_limit.login_ip_would_exceed("1.2.3.4") is True
    assert rate_limit.login_ip_hit("1.2.3.4") is True


def test_login_account_locks_after_five_failures(monkeypatch):
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())
    for _ in range(4):
        rate_limit.login_record_failure("admin")
    assert rate_limit.login_account_locked("admin") is False
    rate_limit.login_record_failure("admin")
    assert rate_limit.login_account_locked("admin") is True


def test_login_success_clears_fail_lock(monkeypatch):
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())
    for _ in range(5):
        rate_limit.login_record_failure("admin")
    assert rate_limit.login_account_locked("admin") is True
    rate_limit.login_record_success("admin")
    assert rate_limit.login_account_locked("admin") is False


def test_admin_reset_password_clears_lock(monkeypatch):
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())
    for _ in range(5):
        rate_limit.login_record_failure("admin")
    rate_limit.clear_login_locks("admin")
    assert rate_limit.login_account_locked("admin") is False


def test_register_window_ten_per_hour(monkeypatch):
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())
    for _ in range(10):
        assert rate_limit.register_ip_hit("1.2.3.4") is False
    assert rate_limit.register_ip_would_exceed("1.2.3.4") is True


def test_fail_open_when_redis_down(monkeypatch):
    """Redis 不可达：所有判定放行、记录静默，绝不把登录打死。"""
    from app.core import rate_limit
    monkeypatch.setattr(rate_limit, "_client", FakeRedis(fail=True))
    assert rate_limit.login_ip_would_exceed("1.2.3.4") is False
    assert rate_limit.login_ip_hit("1.2.3.4") is False
    assert rate_limit.login_account_locked("admin") is False
    rate_limit.login_record_failure("admin")
    rate_limit.login_record_success("admin")
    rate_limit.clear_login_locks("admin")
    assert rate_limit.register_ip_would_exceed("1.2.3.4") is False


# ── 端点级：/auth/login 401 计数 + 锁定 429 ──

def test_login_endpoint_records_failures_and_locks(monkeypatch):
    from app.core import auth_routes, rate_limit
    from app.core.auth_routes import AuthServiceError
    from app.schemas.user import UserLogin
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())

    def _reject(username, password):
        raise AuthServiceError(status_code=401, detail="用户名或密码错误")

    monkeypatch.setattr(auth_routes.AuthService, "login", staticmethod(_reject))
    body = UserLogin(username="admin", password="bad")

    for _ in range(5):
        with pytest.raises(HTTPException) as exc:
            auth_routes.login(body, _request())
        assert exc.value.status_code == 401

    with pytest.raises(HTTPException) as exc:
        auth_routes.login(body, _request())
    assert exc.value.status_code == 429
    assert "频繁" in exc.value.detail


def test_login_endpoint_success_resets_fail_counter(monkeypatch):
    from app.core import auth_routes, rate_limit
    from app.schemas.user import UserLogin
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())

    def _ok(username, password):
        return {"access_token": "t", "refresh_token": "r", "token_type": "bearer", "expires_in": 60}

    monkeypatch.setattr(auth_routes.AuthService, "login", staticmethod(_ok))
    body = UserLogin(username="admin", password="good")
    token = auth_routes.login(body, _request())
    assert token.access_token == "t"
    assert rate_limit.login_account_locked("admin") is False


def test_register_endpoint_moves_limit_to_redis(monkeypatch):
    """注册限流迁移 Redis：前 10 次走到邀请码校验（400），第 11 次在进业务前就被 429。"""
    from app.core import auth_routes, rate_limit
    from app.core.auth_routes import RegisterRequest
    monkeypatch.setattr(rate_limit, "_client", FakeRedis())

    def _reject_invite(code):
        raise HTTPException(status_code=400, detail="邀请码无效或已失效")

    monkeypatch.setattr(auth_routes, "_consume_invite", _reject_invite)
    body = RegisterRequest(username="tester", password="longenough8", invite_code="X", name="", email="")

    for _ in range(10):
        with pytest.raises(HTTPException) as exc:
            auth_routes.register(body, _request())
        assert exc.value.status_code == 400

    with pytest.raises(HTTPException) as exc:
        auth_routes.register(body, _request())
    assert exc.value.status_code == 429
