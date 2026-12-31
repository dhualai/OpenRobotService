"""USP HTTP 客户端：负责拼接地址、拆响应信封 {code,data,message}、有限重试。

只调用接口目录中登记过的接口；不要在此文件里加入业务逻辑。
"""
from __future__ import annotations

import time
from typing import Any, Optional

import requests


class ApiError(Exception):
    """USP 接口调用失败（网络错误 / 非 2xx / 业务 code 非 "0"）。"""

    def __init__(self, method: str, path: str, *, status: Optional[int] = None,
                 payload: Any = None, message: Optional[str] = None):
        self.method = method
        self.path = path
        self.status = status
        self.payload = payload
        self.message = message or f"{method} {path} 调用失败"
        super().__init__(f"{self.message} (method={method}, path={path}, status={status}, payload={payload!r})")


class UspClient:
    def __init__(self, base_url: str, *, token: Optional[str] = None,
                 timeout: float = 10.0, max_retries: int = 2,
                 session: Optional[requests.Session] = None):
        if not (base_url or "").strip():
            raise ValueError("usp_base_url 不能为空")
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.session = session or requests.Session()
        self.session.headers.setdefault("Content-Type", "application/json")
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def request(self, method: str, path: str, *, params: Optional[dict] = None,
                json_body: Any = None) -> Any:
        url = self.base_url + path
        resp: Optional[requests.Response] = None
        last_exc: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self.session.request(
                    method.upper(), url, params=params, json=json_body, timeout=self.timeout
                )
                break
            except requests.RequestException as exc:  # 网络层错误才重试
                last_exc = exc
                if attempt >= self.max_retries:
                    raise ApiError(method, path, message=f"请求异常: {exc}") from exc
                time.sleep(0.3 * (attempt + 1))
        if resp is None:
            raise ApiError(method, path, message=f"请求未完成: {last_exc}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ApiError(method, path, status=resp.status_code,
                           message=f"响应非 JSON: {resp.text[:200]}") from exc
        if resp.status_code >= 400:
            msg = (payload.get("message") or payload.get("msg")) if isinstance(payload, dict) else None
            raise ApiError(method, path, status=resp.status_code, payload=payload,
                           message=msg or f"HTTP {resp.status_code}")
        if isinstance(payload, dict) and "code" in payload and str(payload.get("code")) != "0":
            msg = payload.get("message") or payload.get("msg") or f"code={payload.get('code')}"
            err = payload.get("error")
            if err:
                msg = f"{msg} (error={err})"
            raise ApiError(method, path, status=resp.status_code, payload=payload, message=str(msg))
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload
