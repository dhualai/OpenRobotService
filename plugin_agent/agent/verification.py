"""USP 验证环境对接：登录、版本检查与插件生成后的环境验证。"""
from __future__ import annotations

import base64
import datetime as _dt
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import AI_ENV_PATH, CATALOG_VERSIONS_DIR

DEFAULT_VERIFY_BASE_URL = "http://8.152.219.181:8100"
DEFAULT_VERIFY_USERNAME = "hujiannan"
DEFAULT_VERIFY_USP_VERSION = "2.11.4"


def _file_env() -> Dict[str, str]:
    env: Dict[str, str] = {}
    path = Path(AI_ENV_PATH)
    if not path.exists():
        return env
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        return {}
    return env


def _setting(*keys: str, default: str = "") -> str:
    file_env = _file_env()
    for key in keys:
        val = os.environ.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
        val = file_env.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return default


@dataclass
class VerifyEnvConfig:
    base_url: str
    username: str
    password: str
    usp_version: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.username and self.password)

    def public_dict(self) -> Dict[str, Any]:
        return {
            "base_url": self.base_url,
            "username": self.username,
            "usp_version": self.usp_version,
            "configured": self.configured,
        }


def load_verify_env_config() -> VerifyEnvConfig:
    return VerifyEnvConfig(
        base_url=_setting(
            "PLUGIN_CENTER_VERIFY_BASE_URL", "USP_VERIFY_BASE_URL",
            default=DEFAULT_VERIFY_BASE_URL,
        ).rstrip("/"),
        username=_setting(
            "PLUGIN_CENTER_VERIFY_USERNAME", "USP_VERIFY_USERNAME",
            default=DEFAULT_VERIFY_USERNAME,
        ),
        password=_setting(
            "PLUGIN_CENTER_VERIFY_PASSWORD", "USP_VERIFY_PASSWORD", "USP_VERIFY_PASS",
            default="",
        ),
        usp_version=_setting(
            "PLUGIN_CENTER_VERIFY_USP_VERSION", "USP_VERIFY_USP_VERSION",
            default=DEFAULT_VERIFY_USP_VERSION,
        ),
    )


def _normalize_version(value: Any) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("v"):
        text = text[1:]
    return text


def _http_json(method: str, url: str, payload: Any = None, token: Optional[str] = None,
               timeout: float = 12.0) -> Dict[str, Any]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            data = json.loads(raw) if raw else {}
            return {"status": resp.status, "data": data}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if hasattr(exc, "read") else ""
        return {"status": exc.code, "data": raw}


def _encrypt_password(public_key_pem: str, password: str) -> str:
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("缺少 cryptography 依赖，无法加密验证环境登录密码") from exc
    key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
    cipher = key.encrypt(password.encode("utf-8"), padding.PKCS1v15())
    return base64.b64encode(cipher).decode("ascii")


def login_to_verify_env(config: VerifyEnvConfig, *, timeout: float = 12.0) -> Dict[str, Any]:
    base = config.base_url.rstrip("/")
    pk = _http_json("GET", f"{base}/monitorPlatform/auth/public-key", timeout=timeout)
    if pk.get("status") != 200 or not isinstance(pk.get("data"), dict):
        raise RuntimeError(f"获取验证环境公钥失败: HTTP {pk.get('status')}")
    public_key = ((pk["data"].get("data") or {}).get("public_key") if isinstance(pk["data"].get("data"), dict) else None)
    if not public_key:
        raise RuntimeError("验证环境公钥为空")
    encrypted = _encrypt_password(public_key, config.password)
    resp = _http_json(
        "POST", f"{base}/monitorPlatform/auth/login",
        {"username": config.username, "password": encrypted}, timeout=timeout,
    )
    if resp.get("status") != 200 or not isinstance(resp.get("data"), dict):
        raise RuntimeError(f"验证环境登录请求失败: HTTP {resp.get('status')}")
    payload = resp["data"]
    if payload.get("code") != 0:
        raise RuntimeError(f"验证环境登录失败: {payload.get('msg') or payload.get('message') or payload.get('code')}")
    login_data = payload.get("data") or {}
    token = login_data.get("token")
    if not token:
        raise RuntimeError("验证环境登录响应缺少 token")
    return {
        "token": token,
        "username": login_data.get("username") or config.username,
        "name": login_data.get("name") or "",
        "roles": login_data.get("roles") or [],
    }


def fetch_env_version(config: VerifyEnvConfig, token: str, *, timeout: float = 12.0) -> str:
    resp = _http_json("GET", f"{config.base_url.rstrip('/')}/monitorPlatform/admin/version", token=token, timeout=timeout)
    if resp.get("status") != 200 or not isinstance(resp.get("data"), dict):
        raise RuntimeError(f"读取验证环境版本失败: HTTP {resp.get('status')}")
    payload = resp["data"]
    if payload.get("code") not in (0, "0", None):
        raise RuntimeError(f"读取验证环境版本失败: {payload.get('msg') or payload.get('code')}")
    data = payload.get("data")
    if isinstance(data, dict):
        return _normalize_version(data.get("version"))
    return _normalize_version(data)


def verify_against_environment(target_version: str, *, timeout: float = 12.0) -> Dict[str, Any]:
    """登录验证环境并校验版本匹配；结果用于 Skill 强制验证步骤与交付报告。"""
    config = load_verify_env_config()
    target = _normalize_version(target_version)
    checked_at = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")
    result: Dict[str, Any] = {
        "ok": False,
        "configured": config.configured,
        "base_url": config.base_url,
        "username": config.username,
        "env_version": config.usp_version,
        "target_version": target,
        "version_match": None,
        "checks": [],
        "checked_at": checked_at,
    }
    if not config.configured:
        result["checks"].append({
            "name": "verification_env_configured",
            "ok": False,
            "detail": "验证环境未配置：请在 ai/.env 或环境变量设置 PLUGIN_CENTER_VERIFY_PASSWORD",
        })
        result["error"] = "验证环境未配置（缺少 PLUGIN_CENTER_VERIFY_PASSWORD）"
        return result

    try:
        login = login_to_verify_env(config, timeout=timeout)
        result["checks"].append({"name": "verification_env_reachable", "ok": True, "detail": config.base_url})
        result["checks"].append({
            "name": "verification_env_login", "ok": True,
            "detail": f"登录成功：{login.get('name') or login.get('username')}",
        })
        result["user"] = login.get("name") or login.get("username") or config.username
    except Exception as exc:  # noqa: BLE001
        result["checks"].append({"name": "verification_env_reachable", "ok": False, "detail": str(exc)})
        result["error"] = str(exc)
        return result

    try:
        env_version = fetch_env_version(config, login["token"], timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        result["checks"].append({"name": "verification_env_version", "ok": False, "detail": str(exc)})
        result["error"] = str(exc)
        return result

    version_match = bool(env_version) and env_version == target
    result["env_version"] = env_version or config.usp_version
    result["version_match"] = version_match
    result["checks"].append({
        "name": "verification_env_version_match",
        "ok": version_match,
        "detail": (
            f"验证环境版本 {env_version} 与目标版本 {target} 一致"
            if version_match else
            f"验证环境版本 {env_version} 与目标版本 {target} 不一致：仅完成环境连通/登录验证，真机结果以验证环境版本为准"
        ),
    })
    result["ok"] = True
    return result


def available_catalog_versions(versions_dir: Path = CATALOG_VERSIONS_DIR) -> List[str]:
    from .catalog_store import list_versions
    return list_versions(versions_dir)


def default_target_version(versions_dir: Path = CATALOG_VERSIONS_DIR) -> str:
    """默认目标 USP 版本：优先验证环境配置版本，其次目录最新版本。"""
    from .catalog_store import latest_version, list_versions
    versions = list_versions(versions_dir)
    configured = _normalize_version(load_verify_env_config().usp_version)
    if configured and configured in versions:
        return configured
    return latest_version(versions_dir) or configured
