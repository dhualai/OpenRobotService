"""admin 模块（后台管理）——跨项目看板、项目/风险/日报/授权管理、用户/角色/权限管理。

MIGRATION.md 阶段 3：承接 DAS projects/risks/daily-reports/export + AAS 用户/角色/权限管理。
"""
from fastapi import APIRouter
from app.modules.admin.api.knowledge import router as knowledge_router
from app.modules.admin.api.knowledge_challenge import router as knowledge_challenge_router
from app.modules.admin.api.learning import router as learning_router
from app.modules.admin.api.projects import project_router
from app.modules.admin.api.risks import risk_router
from app.modules.admin.api.daily_reports import daily_report_router
from app.modules.admin.api.export import export_router
from app.modules.admin.api.transport_efficiency import transport_efficiency_router
from app.modules.admin.api.data import data_router
from app.modules.admin.api.users import router as user_router
from app.modules.admin.api.roles import router as role_router
from app.modules.admin.api.permissions import router as permission_router
from app.modules.admin.api.resource_manager import router as resource_manager_router
from app.modules.admin.api.tickets import ticket_router
from app.modules.admin.api.dashboard import dashboard_router
from app.modules.admin.api.dar_report import dar_report_router
from app.modules.admin.api.kb_browse import kb_browse_router
from app.modules.admin.api.kb_supplement import kb_supplement_router
from app.modules.admin.api.ai_feedback import router as ai_feedback_router
from app.modules.admin.api.dispatch_dev import router as dispatch_dev_router
from app.modules.admin.api.task_agent_reviews import router as task_agent_reviews_router
from app.modules.admin.api.dual_tree_trial import router as dual_tree_trial_router
from app.modules.admin.api.resp_tree import router as resp_tree_router
from app.modules.admin.api.ui_atlas import router as ui_atlas_router
from app.modules.admin.api.usp_envs import admin_router as usp_envs_admin_router
from app.modules.admin.api.info_nodes import info_node_router
from app.modules.admin.api.project_tickets import project_tickets_router
from app.modules.admin.api.task_policy import router as task_policy_router
from app.modules.admin.api.usp import router as usp_product_router, public_router as usp_public_router
from app.modules.admin.api.usp_features import router as usp_features_router
from app.modules.admin.api.usp_release import router as usp_release_router
from app.modules.admin.api.ors import router as ors_product_router
from app.modules.admin.api.product_documents import router as product_documents_router
from app.modules.admin.api.product_test_reports import router as product_test_reports_router
from app.modules.admin.api.qrcode import router as qrcode_router
from app.modules.admin.api.wecom_sheets import admin_router as wecom_sheets_router
from app.modules.admin.api.announcement import router as announcement_router
from app.modules.admin.api.work_calendar import router as work_calendar_router
from app.modules.admin.api.ai_review_ledger import router as ai_review_ledger_router
from app.modules.admin.api.agv_quiz import router as agv_quiz_router

admin_router = APIRouter(prefix="/admin", tags=["admin"])
admin_router.include_router(knowledge_router)
admin_router.include_router(knowledge_challenge_router)
admin_router.include_router(learning_router)

admin_router.include_router(project_router)
admin_router.include_router(risk_router)
admin_router.include_router(daily_report_router)
admin_router.include_router(export_router)
admin_router.include_router(transport_efficiency_router)
admin_router.include_router(data_router)
admin_router.include_router(user_router)
admin_router.include_router(role_router)
admin_router.include_router(permission_router)
admin_router.include_router(resource_manager_router)
admin_router.include_router(ticket_router)
admin_router.include_router(dashboard_router)
admin_router.include_router(dar_report_router)
admin_router.include_router(kb_browse_router)
admin_router.include_router(kb_supplement_router)
admin_router.include_router(ai_feedback_router)
admin_router.include_router(dispatch_dev_router)
admin_router.include_router(task_agent_reviews_router)
admin_router.include_router(dual_tree_trial_router)
admin_router.include_router(resp_tree_router)
admin_router.include_router(ui_atlas_router)
admin_router.include_router(usp_envs_admin_router)
admin_router.include_router(info_node_router)
admin_router.include_router(project_tickets_router)
admin_router.include_router(task_policy_router)
admin_router.include_router(usp_product_router)
admin_router.include_router(usp_public_router)
admin_router.include_router(usp_features_router)
admin_router.include_router(usp_release_router)
admin_router.include_router(ors_product_router)
admin_router.include_router(product_documents_router)
admin_router.include_router(product_test_reports_router)
admin_router.include_router(qrcode_router)
admin_router.include_router(wecom_sheets_router)
admin_router.include_router(announcement_router)
admin_router.include_router(work_calendar_router)
admin_router.include_router(ai_review_ledger_router)
admin_router.include_router(agv_quiz_router)
