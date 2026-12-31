from __future__ import annotations

import pytest

from plugin_agent.agent import verification
from plugin_agent.agent.verification import VerifyEnvConfig, verify_against_environment


def _cfg(password="secret"):
    return VerifyEnvConfig(
        base_url="http://verify.example:8100", username="hujiannan",
        password=password, usp_version="2.11.4",
    )


def test_unconfigured_environment_fails(monkeypatch):
    monkeypatch.setattr(verification, "load_verify_env_config", lambda: _cfg(password=""))
    res = verify_against_environment("2.11.4")
    assert res["ok"] is False
    assert res["configured"] is False
    assert any(c["name"] == "verification_env_configured" and not c["ok"] for c in res["checks"])


def test_verify_success_and_version_mismatch(monkeypatch):
    monkeypatch.setattr(verification, "load_verify_env_config", lambda: _cfg())
    monkeypatch.setattr(verification, "_encrypt_password", lambda pub, pwd: "encrypted")
    calls = []

    def fake_http(method, url, payload=None, token=None, timeout=12.0):
        calls.append((method, url, token))
        if url.endswith("/monitorPlatform/auth/public-key"):
            return {"status": 200, "data": {"code": 0, "data": {"public_key": "PEM"}}}
        if url.endswith("/monitorPlatform/auth/login"):
            assert payload["password"] == "encrypted"
            return {"status": 200, "data": {"code": 0, "data": {"token": "T", "username": "hujiannan", "name": "胡健楠"}}}
        if url.endswith("/monitorPlatform/admin/version"):
            assert token == "T"
            return {"status": 200, "data": {"code": 0, "data": {"version": "v2.11.4", "modules": []}}}
        raise AssertionError(url)

    monkeypatch.setattr(verification, "_http_json", fake_http)
    ok = verify_against_environment("2.11.4")
    assert ok["ok"] is True
    assert ok["version_match"] is True
    assert ok["env_version"] == "2.11.4"
    assert ok["user"] == "胡健楠"

    # 目标现场版本与验证环境版本不同：连通/登录成功，但 version_match=false
    mismatch = verify_against_environment("2.11.2")
    assert mismatch["ok"] is True
    assert mismatch["version_match"] is False
    assert mismatch["env_version"] == "2.11.4" and mismatch["target_version"] == "2.11.2"


def test_verify_login_failure(monkeypatch):
    monkeypatch.setattr(verification, "load_verify_env_config", lambda: _cfg())
    monkeypatch.setattr(verification, "_encrypt_password", lambda pub, pwd: "encrypted")

    def fake_http(method, url, payload=None, token=None, timeout=12.0):
        if url.endswith("/public-key"):
            return {"status": 200, "data": {"code": 0, "data": {"public_key": "PEM"}}}
        if url.endswith("/login"):
            return {"status": 200, "data": {"code": 1001, "msg": "用户名或密码错误"}}
        raise AssertionError(url)

    monkeypatch.setattr(verification, "_http_json", fake_http)
    res = verify_against_environment("2.11.4")
    assert res["ok"] is False
    assert "登录失败" in (res.get("error") or "")
