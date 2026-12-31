import logging
from dotenv import load_dotenv
load_dotenv()  # 把 .env 注入 os.environ

from app.services.logging import setup_logging
setup_logging()

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer
from sqlalchemy import text
import time
from app.core.config import settings
from app.core.database import init_users_db
from app.core.auth_routes import router as auth_router
from app.wechat import wechat_api_router
from app.modules.admin import admin_router
from app.modules.admin.api.usp_envs import public_router as usp_envs_public_router
from app.modules.admin.api.wecom_sheets import public_router as wecom_sheets_public_router
from app.modules.admin.api.announcement import frontend_router as announcement_frontend_router
from app.modules.tasks import tasks_router
from app.modules.call import call_router
from app.modules.dataqa import dataqa_router
from app.modules.wxpay import wxpay_router, internal_router

import app.integrations  # noqa: E402  装载外部任务源插件（按 TASK_SOURCES_ENABLED 自注册）
from app.integrations.api import router as integrations_sources_router
from app.integrations.mappings_api import router as integrations_mappings_router
from app.wechat.services.user_info_snapshot import (
    start_user_info_snapshot_scheduler,
    stop_user_info_snapshot_scheduler,
)
from app.wechat.services.user_statistics_snapshot import (
    start_user_statistics_scheduler,
    stop_user_statistics_scheduler,
)
from app.services.notification_outbox_worker import (
    start_notification_outbox_worker,
    stop_notification_outbox_worker,
)
from app.services.requirement_review_service import (
    start_requirement_review_worker,
    stop_requirement_review_worker,
)
from app.services.learning_reminder_worker import (
    start_learning_reminder_worker,
    stop_learning_reminder_worker,
)
security = HTTPBearer()

# 随 shutdown 执行的清理钩子（模块内按需 append）
_shutdown_hooks = []

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url="/docs",
    redoc_url="/redoc",
    swagger_ui_parameters={
        "defaultModelsExpandDepth": 2,
        "defaultModelExpandDepth": 2,
        "defaultModelRendering": "model",
        "displayRequestDuration": True,
        "docExpansion": "none",
        "filter": True,
        "showExtensions": True
    }
)

app.openapi_schema = None

@app.on_event("startup")
async def startup_event():
    if app.openapi_schema is None:
        app.openapi_schema = app.openapi()
    app.openapi_schema["components"] = app.openapi_schema.get("components", {})
    app.openapi_schema["components"]["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
        }
    }
    app.openapi_schema["security"] = [{"BearerAuth": []}]
    
    init_users_db()

    # 空库（测试环境/新机器）自动播下全局项目信息节点：结构来自 default.yaml，
    # 不依赖 alembic 迁移是否在本机跑过；已有全局节点的库原样跳过。
    try:
        from app.modules.admin.services.info_node_seed_service import ensure_global_info_nodes
        ensure_global_info_nodes()
    except Exception as e:  # noqa: BLE001
        print(f"[项目信息节点] 播种失败（不影响启动）: {e}")

    # admin 权限自动补齐：permissions 表缺失的编码 + role_permissions 缺失的绑定，
    # 全新数据库 / 权限新增上线时后端启动自动补全，管理员无需手工执行 SQL。
    try:
        from app.modules.admin.services.admin_permission_seed import ensure_admin_permissions
        ensure_admin_permissions()
    except Exception as e:  # noqa: BLE001
        print(f"[admin权限] 自动播种失败（不影响启动）: {e}")

    # 确保对象存储 bucket 存在（MinIO 未启动仅告警，不阻塞启动）
    try:
        from app.utils.minio_client import ensure_minio_buckets
        ensure_minio_buckets()
    except Exception as e:  # noqa: BLE001
        print(f"[MinIO] 初始化 bucket 失败: {e}")

    # 整点拉取 batch-user-info 存入 user_info 表（每天仅保留最新一条快照）
    start_user_info_snapshot_scheduler()

    # 每个整点拉取昨日用户增减数据，并覆盖为该日期最新渠道明细
    start_user_statistics_scheduler()

    from app.modules.admin.services.knowledge_challenge_tasks import start_scheduler, stop_scheduler
    start_scheduler()
    _shutdown_hooks.append(stop_scheduler)

    from app.modules.admin.services.usp_version_tasks import start_scheduler as start_usp_versions, stop_scheduler as stop_usp_versions
    start_usp_versions()
    _shutdown_hooks.append(stop_usp_versions)

    # 微信支付兜底任务：查单刷新 / 奖励过期 / 一致性巡检
    # （未启用 WXPAY_ENABLED 时内部自行跳过，不影响启动）
    try:
        from app.modules.wxpay.tasks import (
            start_wxpay_scheduler,
            stop_wxpay_scheduler,
        )
        start_wxpay_scheduler()
        _shutdown_hooks.append(stop_wxpay_scheduler)
    except Exception as e:  # noqa: BLE001
        print(f"[wxpay] 兜底任务调度器启动失败（不影响启动）: {e}")

    # 通知排程投递：按接收人工作时间把 Outbox 中的待发提醒投递出去
    start_notification_outbox_worker()

    # 需求评审结算：截止前 24H 自动结算均分，≤3 分转入补充需求
    start_requirement_review_worker()

    # 学习任务逾期提醒：课程/题目创建超过 N 天未完成，每日提醒用户还有多少课/题未学
    start_learning_reminder_worker()


@app.on_event("shutdown")
async def shutdown_event():
    stop_user_info_snapshot_scheduler()
    stop_user_statistics_snapshot_scheduler()
    stop_requirement_review_worker()
    stop_learning_reminder_worker()
    for hook in _shutdown_hooks:
        try:
            hook()
        except Exception as e:  # noqa: BLE001
            print(f"[wxpay] 停止调度器异常: {e}")
    stop_notification_outbox_worker()

# CORS 中间件：
# - allow_origins 由 settings.BACKEND_CORS_ORIGINS 驱动，生产校验已禁止 ["*"] 和空列表；
# - allow_methods / allow_headers 收紧为业务常用方法，去掉 ["*"] 通配符；
# - 若配置为空且 APP_ENV != 'production'（本地开发 / 临时联调），这里挂 allow_origins=['*']
#   并打 WARNING 让本地快速跑起来，但同时提示上线前必须在 .env 设置具体源。
if settings.APP_ENV == "production" and not settings.BACKEND_CORS_ORIGINS:
    # 生产在 config 校验已经拦截，这里再兜底一下防止意外启动
    raise RuntimeError("BACKEND_CORS_ORIGINS cannot be empty in production")

_cors_origins = settings.BACKEND_CORS_ORIGINS if settings.BACKEND_CORS_ORIGINS else ["*"]
if _cors_origins == ["*"]:
    import logging as _logging
    _logging.getLogger("DAS").warning(
        "BACKEND_CORS_ORIGINS 未配置或为空，当前使用 ['*'] allow 所有源 —— 本地调试可接受，"
        "上线前务必在 backend/.env 里设为具体前端域名（生产校验已禁止 '*'）。"
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=[
        "Authorization", "Content-Type", "Accept",
        "X-API-Key", "X-Requested-With",
    ],
    expose_headers=["Content-Disposition", "X-Total-Count"],
)

app.include_router(auth_router, prefix=f"{settings.API_V1_STR}/auth", tags=["认证"])
app.include_router(admin_router, prefix=f"{settings.API_V1_STR}")
app.include_router(usp_envs_public_router, prefix=f"{settings.API_V1_STR}")
app.include_router(wecom_sheets_public_router, prefix=f"{settings.API_V1_STR}")
app.include_router(announcement_frontend_router, prefix=f"{settings.API_V1_STR}")
# integrations 任务源路由须在 tasks_router 之前注册：避免 GET /tasks/sources 被
# tasks 模块的 GET /tasks/{task_id}（贪婪路径参数）抢先吞掉
app.include_router(integrations_sources_router, prefix=f"{settings.API_V1_STR}")
app.include_router(tasks_router, prefix=f"{settings.API_V1_STR}")
app.include_router(call_router, prefix=f"{settings.API_V1_STR}")
app.include_router(dataqa_router, prefix=f"{settings.API_V1_STR}")
app.include_router(wechat_api_router, prefix=f"{settings.API_V1_STR}")
# 微信支付：用户端走 /api/wxpay/**（JWT）；内部接口**不能**加 /api 前缀，
# 必须与 Go 侧 WXPAY_FASTAPI_BASE_URL + /internal/wxpay/notify/transfer 严格一致
app.include_router(wxpay_router, prefix=f"{settings.API_V1_STR}")
app.include_router(internal_router)
app.include_router(integrations_mappings_router, prefix=f"{settings.API_V1_STR}/admin")

@app.get(f"{settings.API_V1_STR}/health")
async def health_check(project_code: str | None = Query(None, description="项目心跳携带的 project.code")):
    # 项目心跳：收到 project_code 即更新 project.last_heartbeat_at
    if project_code:
        try:
            from app.core.db import engine
            _ts = int(time.time())
            with engine.connect() as conn:
                conn.execute(
                    text("UPDATE project SET last_heartbeat_at = :ts WHERE code = :code"),
                    {"ts": _ts, "code": project_code}
                )
                conn.commit()
        except Exception as e:
            # 心跳写失败不影响 health 响应本身——项目离线判定下次重新收到即可恢复
            logging.getLogger("DAS").error(
                "[health] 心跳写入失败 project_code=%s, error=%r", project_code, e, exc_info=True,
            )
    return {
        "status": "healthy",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    }
