import hashlib
import json
import logging
from datetime import datetime, timezone

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.modules.admin.api import auth
from app.modules.admin.api.usp_scope import require_usp_access


operation_logger = logging.getLogger('AAS.operation')


def fail(status, code, message, fields=None, headers=None):
    raise HTTPException(status, detail={"code": code, "message": message, "fields": fields or []}, headers=headers)


def require_enabled():
    if not settings.PRODUCT_TEST_REPORTS_ENABLED:
        fail(503, "FEATURE_DISABLED", "自动化测试报告尚未启用，请联系管理员完成部署")


async def account_actor(request: Request, product: str, db):
    require_enabled()
    if product not in {"usp", "ors"}:
        fail(404, "VERSION_NOT_FOUND", "产品不存在")
    authorization = request.headers.get("Authorization", "")
    if not authorization.startswith('Bearer ') or authorization.startswith('Bearer orsr_'):
        fail(401, 'UNAUTHENTICATED', '请先使用个人账号登录', headers={'WWW-Authenticate': 'Bearer'})
    payload = auth.decode_token(authorization[7:])
    if payload is None or payload.get('type') not in {None, 'access'}:
        fail(401, 'UNAUTHENTICATED', '登录已失效，请重新登录', headers={'WWW-Authenticate': 'Bearer'})
    actor = await auth.get_current_active_user_from_token(request)
    current = await run_in_threadpool(require_usp_access, actor=actor, db=db)
    source_id = 'user:' + hashlib.sha256(str(current['id']).encode()).hexdigest()[:59]
    return {**current, 'source_id': source_id, 'name': current.get('name') or current['username']}


def record_operation(actor, action, product, version_id=None, report_id=None, artifact_id=None):
    operation_logger.info(json.dumps({
        'event': 'product_test_report', 'action': action,
        'occurred_at': datetime.now(timezone.utc).isoformat(),
        'user_id': actor['id'], 'username': actor['username'], 'user_name': actor['name'],
        'product': product, 'version_id': version_id, 'report_id': report_id, 'artifact_id': artifact_id,
    }, ensure_ascii=False))


def limit_upload(actor):
    maximum = settings.PRODUCT_TEST_REPORT_RATE_LIMIT
    if maximum <= 0:
        return
    from app.core import rate_limit

    count = rate_limit._hit(f"ors:rl:product-report:user:{actor['id']}", 60)
    if count is None:
        fail(503, "SERVICE_UNAVAILABLE", "测试报告限流服务暂不可用，请稍后重试")
    if count > maximum:
        fail(429, "RATE_LIMITED", "上传过于频繁，请稍后重试", headers={"Retry-After": "60"})
