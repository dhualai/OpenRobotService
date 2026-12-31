"""统一 ORM 导入面（MIGRATION.md Wave 2.1）。

全项目 19 张表的 ORM 定义收敛于 `app/models/` 各子模块；本文件汇总再导出，
提供唯一导入入口：`from app.models import Base, UserDB, Project, Task, ...`。

`env.py`（Alembic）导入本包即触发全部模型注册到 `Base.metadata`。

Wave 2.1 完成：双 Project 合并为单一 `Project` 类（表 `project`，String 主键 `code`）。
"""
from app.models.base import Base
from app.models.product_test_report import ProductTestReport
from app.models.learning import LearningArticle, LearningArticleVersion, LearningQuestion, LearningGeneration, LearningAudit
# AGV 行业 100 题闯关小游戏
from app.models.agv_quiz import AgvQuizQuestion, AgvQuizPlay, AgvQuizPvzPlay
from app.models.knowledge import (
    KnowledgePublication, KnowledgeLike, KnowledgeLikeEvent,
    ArchiveReviewDecision, KnowledgeSettlement, KnowledgeDiscussion,
)

# 身份 / RBAC 底座
from app.models.identity import (
    UserDB,
    Role,
    Permission,
    role_permissions,
    user_project_roles,
)

# DAS 交付管理（含统一 Project 模型）
from app.models.delivery import (
    RealtimeData,
    HistoryData,
    CollectionData,
    Project,
    Risk,
    ProjectDailyReport,
    ProjectLicense,
    ProjectTransportEfficiency,
    ProjectTransportEfficiencyRobot,
    ProjectInfoNode,
    ProjectInfoNodeMark,
    ProjectInfoValue,
    ProjectInfoValueHistory,
    ProjectBlockingConfig,
)

# 任务（承工单语义升格）
from app.models.task import (
    Task,
    TaskComment,
    TaskStatus,
    TaskPriority,
    TaskType,
    TaskUserMapping,
    TaskStep,
    TaskRelation,
    RelationType,
    SystemConfig,
    ArchiveReport,
    TaskParticipant,
    TaskParticipantRole,
    TaskRelatedDismissal,
)

# 公告（活动中心：首页公告条 + 抽屉公告全文）
from app.models.announcement import Announcement, AnnouncementStatus

# 任务派单日志（二次派单感知增强）
from app.models.task_dispatch_log import TaskDispatchLog

# 代他人提单（代理提单）关系
from app.models.task_proxy_relation import (
    TaskProxyRelation,
    ProxyRelationStatus,
    ProxyRelationSource,
)

# 会话 / 消息
from app.models.conversation import (
    Conversation,
    Message,
    SceneType,
    MessageRole,
    MessageType,
)

# 数据助手会话 / 消息（独立于摇人 conversations/messages）
from app.models.dataqa import DataqaConversation, DataqaMessage

# 工单（AI 诊断生成，独立于 Task）
from app.models.ticket import Ticket

# 资源 / 文件夹
from app.models.resource import (
    Resource,
    ResourceFolder,
    ResourceType,
    ResourceStatus,
    StorageType,
)

# 组织主数据（公司/部门，含审核流程）
from app.models.organization import (
    Company,
    Department,
)

# 公司工作日历（法定节假日 / 调休补班）
from app.models.work_calendar import CompanyHoliday

# 通知排程（Outbox）
from app.models.notification import NotificationOutbox

# 责任双树（组织树 + 技能树 + 人挂载）：双树试做页的唯一真相源
from app.models.resp_tree import (
    RespTree,
    RespNode,
    RespNodeLink,
    NODE_KINDS,
    LINK_TYPES,
    LINK_ROLES,
    LINK_SOURCES,
)

# 界面图鉴（标准截图 + 难懂区域标注）
from app.models.ui_atlas import UiAtlasCard

# 用户信息（JSON 快照）
from app.models.user_info import UserInfo

# 用户统计（按日期 + 来源）
from app.models.user_statistics import UserStatistics

# 微信用户日活（按日期 + openid 去重）
from app.models.wechat_activity import WechatUserActivity

# 微信公众号带参数二维码
from app.models.wechat_qrcode import WechatQrcode, QrcodeStatus, QrcodeType

# 可达 USP 内网环境
from app.models.usp_env import UspEnv
from app.models.usp_version import UspVersion, UspVersionMember, UspVersionSettings
from app.models.ors_version import OrsVersion
from app.models.usp_release_workbench import (
    UspReleasePlatform,
    UspReleaseSourceItem,
    UspReleaseItem,
    UspReleaseItemSource,
    UspReleaseDocument,
)
from app.models.usp_feature import (
    UspFeature,
    UspFeatureChange,
    UspFeatureChangeFeature,
    UspFeatureChangeSource,
    UspFeatureReview,
    UspFeatureCandidate,
)

# 企业微信表格数据源 + 记录镜像
from app.models.wecom_sheet import WecomSheetSource, ExternalRecord
from app.models.knowledge_challenge import (
    KnowledgeChallenge, KnowledgeChallengeAnswer, KnowledgeChallengeAttachment, KnowledgeChallengeLike,
    KnowledgeChallengeLikeEvent, KnowledgeChallengeAudit,
)

# 直答率周报（ORS-#981：AI 直答率上服务号后台）
from app.models.dar_report import DarWeeklyReport
from app.models.task_agent_reply_origin import TaskAgentReplyOrigin
from app.models.task_proactive_pending import TaskProactivePending
from app.models.task_agent_review import TaskAgentReview
from app.models.kb_supplement import KbSupplementQuestion, KbSupplementDraft
# AI 检视台账（后台「系统工具 → AI 检视台账」）
from app.models.ai_review_ledger import AiReviewLedgerPR, AiReviewLedgerItem

# AI 回答反馈（1203：服务号「我要摇人」回答后的不满意反馈）
from app.models.ai_feedback import AiAnswerFeedback

# 微信支付（奖励记录 + 转账单 + 回调流水）
from app.models.wxpay import (
    RewardRecord,
    RewardStatus,
    TransferBill,
    TransferBillState,
    WxpayNotifyLog,
    derive_reward_status,
)

__all__ = [
    "UspVersion",
    "UspVersionMember",
    "UspVersionSettings",
    "OrsVersion",
    "UspReleasePlatform",
    "UspReleaseSourceItem",
    "UspReleaseItem",
    "UspReleaseItemSource",
    "UspReleaseDocument",
    "UspFeature",
    "UspFeatureChange",
    "UspFeatureChangeFeature",
    "UspFeatureChangeSource",
    "UspFeatureReview",
    "UspFeatureCandidate",
    "KnowledgeChallenge", "KnowledgeChallengeAnswer", "KnowledgeChallengeAttachment", "KnowledgeChallengeLike",
    "KnowledgeChallengeLikeEvent", "KnowledgeChallengeAudit",
    "KnowledgePublication", "KnowledgeLike", "KnowledgeLikeEvent",
    "ArchiveReviewDecision", "KnowledgeSettlement", "KnowledgeDiscussion",
    "Base",
    # identity
    "UserDB", "Role", "Permission",
    "role_permissions", "user_project_roles",
    # delivery (含统一 Project)
    "Project",
    "RealtimeData", "HistoryData", "CollectionData",
    "Risk", "ProjectDailyReport", "ProjectLicense",
    "ProjectTransportEfficiency", "ProjectTransportEfficiencyRobot",
    "ProjectInfoNode",
    "ProjectInfoNodeMark",
    "ProjectInfoValue",
    "ProjectInfoValueHistory",
    "ProjectBlockingConfig",
    # task
    "Task", "TaskComment", "TaskStatus", "TaskPriority", "TaskType", "TaskUserMapping", "TaskStep",
    "TaskRelation", "RelationType", "SystemConfig", "ArchiveReport",
    "TaskParticipant", "TaskParticipantRole", "TaskRelatedDismissal",
    # announcement
    "Announcement", "AnnouncementStatus",
    # task dispatch log
    "TaskDispatchLog",
    # task proxy relation
    "TaskProxyRelation", "ProxyRelationStatus", "ProxyRelationSource",
    # conversation
    "Conversation", "Message", "SceneType", "MessageRole", "MessageType",
    # dataqa
    "DataqaConversation", "DataqaMessage",
    # ticket (AI)
    "Ticket",
    # resource
    "Resource", "ResourceFolder", "ResourceType", "ResourceStatus", "StorageType",
    # organization
    "Company", "Department",
    # work calendar
    "CompanyHoliday",
    # notification outbox
    "NotificationOutbox",
    # 责任双树
    "RespTree", "RespNode", "RespNodeLink",
    "NODE_KINDS", "LINK_TYPES", "LINK_ROLES", "LINK_SOURCES",
    # ui atlas
    "UiAtlasCard",
    # user info
    "UserInfo",
    # user statistics
    "UserStatistics",
    # wechat user activity (DAU)
    "WechatUserActivity",
    # wechat qrcode
    "WechatQrcode", "QrcodeStatus", "QrcodeType",
    # usp env
    "UspEnv",
    # wecom sheet source / mirror
    "WecomSheetSource", "ExternalRecord",
    "DarWeeklyReport",
    "TaskAgentReplyOrigin",
    "TaskProactivePending",
    "TaskAgentReview",
    # AI 检视台账
    "AiReviewLedgerPR", "AiReviewLedgerItem",
    # kb supplement (ORS-1159)
    "KbSupplementQuestion", "KbSupplementDraft",
    "AiAnswerFeedback",
    # wxpay
    "RewardRecord", "RewardStatus", "TransferBill", "TransferBillState",
    "WxpayNotifyLog", "derive_reward_status",
    # agv quiz
    "AgvQuizQuestion", "AgvQuizPlay",
]
