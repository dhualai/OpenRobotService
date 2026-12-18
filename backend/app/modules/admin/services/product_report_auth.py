import hashlib
import hmac
import json
from typing import Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.config import settings


def fail(status, code, message, fields=None, headers=None):
    raise HTTPException(status, detail={"code": code, "message": message, "fields": fields or []}, headers=headers)


def require_enabled():
    if not settings.PRODUCT_TEST_REPORTS_ENABLED:
        fail(503, "FEATURE_DISABLED", "自动化测试报告尚未启用，请联系管理员完成部署")


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source_id: str = Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")
    name: str = Field(min_length=1, max_length=200)
    token_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    products: list[Literal["usp", "ors"]] = Field(min_length=1)
    scopes: list[Literal["versions:read", "test-reports:write", "test-reports:read"]] = Field(min_length=1)


def machine_actor(request: Request, product: str, scope: str):
    require_enabled()
    if product not in {"usp", "ors"}:
        fail(404, "VERSION_NOT_FOUND", "产品不存在")
    authorization = request.headers.get("Authorization", "")
    token = authorization.removeprefix("Bearer ")
    if not authorization.startswith("Bearer orsr_") or len(token) > 256:
        fail(401, "UNAUTHENTICATED", "需要有效的测试程序专用令牌", headers={"WWW-Authenticate": "Bearer"})
    try:
        values = json.loads(settings.PRODUCT_TEST_REPORT_SOURCES)
        if not isinstance(values, list):
            raise ValueError
        sources = [Source.model_validate(item) for item in values]
        if len({item.source_id for item in sources}) != len(sources) or len({item.token_sha256 for item in sources}) != len(sources):
            raise ValueError
    except (ValueError, TypeError, ValidationError):
        fail(503, "SERVICE_UNAVAILABLE", "测试来源配置无效，请联系管理员")
    digest = hashlib.sha256(token.encode()).hexdigest()
    source = next((item for item in sources if hmac.compare_digest(item.token_sha256, digest)), None)
    if source is None:
        fail(401, "UNAUTHENTICATED", "令牌失效或已撤销", headers={"WWW-Authenticate": "Bearer"})
    if product not in source.products or scope not in source.scopes:
        fail(403, "FORBIDDEN", "令牌未获授权访问该产品或操作")
    return {"source_id": source.source_id, "name": source.name}


def limit_upload(actor):
    maximum = settings.PRODUCT_TEST_REPORT_RATE_LIMIT
    if maximum <= 0:
        return
    from app.core import rate_limit

    count = rate_limit._hit(f"ors:rl:product-report:{actor['source_id']}", 60)
    if count is None:
        fail(503, "SERVICE_UNAVAILABLE", "测试报告限流服务暂不可用，请稍后重试")
    if count > maximum:
        fail(429, "RATE_LIMITED", "上传过于频繁，请稍后重试", headers={"Retry-After": "60"})
