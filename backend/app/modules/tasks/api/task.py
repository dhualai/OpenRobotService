"""tasks 任务管理 API（承接 fqa/ticket）。

MIGRATION.md 阶段 3：从 `app/modules/fqa/ticket/api/ticket.py` 搬迁而来，
路由前缀从 `/api/fqa/tickets` 迁移到 `/api/tasks`。

Wave 2.2 完成：工单(tickets)已升格为任务(tasks)，本模块使用统一的 Task/TaskComment 模型。
"""
import contextvars
import logging
import asyncio
import os
import re
import time

logger = logging.getLogger(__name__)

from fastapi import APIRouter, HTTPException, Depends, Query, Request, UploadFile, File, Form, Body
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, delete, update
from sqlalchemy.dialects.mysql import insert as mysql_insert
from typing import List, Optional, Dict, Any
from datetime import datetime, timedelta, timezone

from app.core.database import get_async_db as get_db, db_manager
from app.core.auth_routes import get_current_active_user_from_token
from app.modules.admin.api.auth import has_permission_code
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from app.modules.tasks.read_receipt import fetch_comment_read_list, report_read
from app.modules.tasks.schemas.ticket import (
    TicketCreate, TicketUpdate, TicketResponse, TicketListResponse,
    TicketCommentCreate, TicketCommentUpdate, TicketCommentResponse,
    TicketQueryParams, TicketCuibanNotification, TicketFilterRequest,
    TicketBatchCountRequest,
    TicketCreateNotificationRequest, RobotAlarmNotificationRequest, ProjectMemberResponse,
    # 代他人提单
    OnBehalfCandidate, ProxyRelationResponse, ProxyRelationDeclineRequest,
    TaskRelationCreate, TaskRelationResponse, TaskRelationBrief, BlockedTaskInfo,
    ParticipantRolesUpsertRequest, DEFAULT_PARTICIPANT_ROLES,
)
from app.modules.tasks.models.ticket import TicketStatus, TicketPriority, TicketType, RelationType
from app.modules.tasks.services.ticket_service import TicketService, convert_to_shanghai_time, lock_task_transition
from app.modules.tasks.services.proxy_relation_service import (
    ProxyRelationService,
    ProxyRelationError,
    ProxyRelationStatus,
)
from app.core.ticket_roles import (
    resolve_ticket_roles,
    get_ticket_roles as core_get_ticket_roles,
    load_relation as core_load_relation,
    SIDE_ASSIGNED,
    SIDE_CREATOR,
)
from app.modules.tasks.services.operation_log_service import OperationLogService, get_role_prefix
from app.models.task import (
    OperationType, TaskStep, TaskFollower, TaskParticipant, TaskParticipantRole, TaskRelatedDismissal,
    Task, TaskRelation, TaskStatus, TaskPriority, TaskType,
)
from app.modules.tasks.services.task_policy_service import get_all_policies
from app.modules.tasks.api.ws import (
    ws_broadcast_comment,
    ws_broadcast_comment_deleted,
    ws_broadcast_task_updated,
    ws_broadcast_read_receipt,
)
from app.utils.minio_client import minio_client
from app.utils.notification_utils import NotificationUtils, _format_shanghai
from app.services.working_time_service import WorkingTimeService
from app.services.notification_outbox_service import NotificationOutboxService
from app.integrations.api import verify_sync_api_key, verify_robot_alarm_api_key
from app.services.identity_service import IdentityService
from app.core.config import settings
from app.core.usp_access import (
    USP_PARTICIPANT_REQUIRED_MESSAGE,
    can_submit_usp_baseline,
    can_submit_usp_ticket,
    is_usp_product_project,
    is_usp_requirement_or_bug_ticket,
)
from app.core.user_identity import user_matches, to_user_id, actor_username, identity_keys, same_identity
from app.services.redispatch_tip_service import (  # 派单说明：列表/气泡/详情同一出口
    build_redispatch_tip,
    clean_reasoning_for_display,
    profile_missing_fields,
    snapshot_missing_fields,
    step0_blocks_redispatch,
    yaorenba_assignee_tip,
)

from app.modules.tasks.services.knowledge_review import raw_access_guard, project_task_list
from app.services import similar_tickets

router = APIRouter(tags=["tasks"], dependencies=[Depends(raw_access_guard)])
_USP_VERSION_REQUIRED = "需要 USP／ORS 产品访问权限才能选择具体 USP 版本；请选择「版本待定」"
_USP_PARTICIPANT_REQUIRED = USP_PARTICIPANT_REQUIRED_MESSAGE


def _has_concrete_usp_version(version: Any) -> bool:
    return isinstance(version, dict) and bool(str(version.get("semver") or "").strip())


# 转派类型的中文名。转派人只选了类型、没写说明时，用这个当「转派原因」兜底 ——
# 选类型本身就是他给的原因（前端工单动态另有一套同名映射，用于渲染类型徽章）。
_REASSIGN_KIND_ZH = {"misassign": "派错了", "stage": "阶段转派", "other": "其它"}

# 模块级 logger（避免每个端点内重复 logging.getLogger(__name__)）
logger_task = logging.getLogger(__name__)

# 状态中文映射（用于操作日志描述）
STATUS_LABEL = {
    "draft": "草稿",
    "new": "待处理",
    "in_progress": "处理中",
    "pending_requested": "暂停请求中",
    "pending": "已挂起",
    "unsolvable_requested": "无法解决确认中",
    "unsolvable": "无法解决",
    "resolved": "已解决",
    "canceled": "已取消",
    "closed": "已关闭",
    "archiving": "知识沉淀中",
    "archived": "已沉淀",
    # —— 版本单专属 ——
    "planning": "规划中",
    "testing": "测试中",
    "publishing": "发布中",
    "published": "已发布",
}

# 附件按扩展名分类（用于操作日志"添加了图片/视频/..."的描述）
_ATTACHMENT_EXT_CATEGORIES = {
    "image": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "ico", "tif", "tiff", "heic", "heif"},
    "video": {"mp4", "mov", "avi", "mkv", "webm", "flv", "wmv", "m4v", "mpeg", "mpg", "3gp"},
    "audio": {"mp3", "wav", "aac", "flac", "ogg", "m4a", "wma", "aiff"},
    "archive": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "tbz2"},
    "document": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md", "csv", "rtf", "odt", "ods", "odp"},
}
_ATTACHMENT_CATEGORY_LABEL = {
    "image": "图片",
    "video": "视频",
    "audio": "音频",
    "archive": "压缩包",
    "document": "文档",
    "other": "附件",
}


def _extract_filename(att) -> str:
    """从附件项提取文件名（兼容字符串路径或 dict 形式）。"""
    if isinstance(att, str):
        # 路径形如 "bucket/temp_id/filename.ext"
        return att.rsplit("/", 1)[-1]
    if isinstance(att, dict):
        return att.get("filename") or att.get("name") or str(att.get("url") or att.get("path") or "")
    return str(att)


def _categorize_attachment(filename: str) -> str:
    """根据文件名扩展名返回分类 key（image/video/audio/archive/document/other）。"""
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    for cat, exts in _ATTACHMENT_EXT_CATEGORIES.items():
        if ext in exts:
            return cat
    return "other"


def _get_attachment_label(attachments) -> Optional[str]:
    """根据 comment.attachments 列表返回中文类别标签；多类型混合时返回"附件"；无附件返回 None。"""
    if not attachments:
        return None
    categories = {_categorize_attachment(_extract_filename(a)) for a in attachments}
    if len(categories) == 1:
        return _ATTACHMENT_CATEGORY_LABEL[next(iter(categories))]
    return "附件"





_REDISPATCH_CONTACT_TAG = "项目对接人"


def _resolve_project_contact(ticket) -> tuple:
    """查工单所属项目的对接人 (contact_person_id, contact_person_name)；没有则 (None, None)。

    只用 with_entities 取对接人两列，避免 Project 全量 ORM 因本地库缺 ext_info 等列而炸。
    """
    key_id = (getattr(ticket, "project_id", None) or "").strip()
    key_name = (getattr(ticket, "project_name", None) or "").strip()
    if not key_id and not key_name:
        return None, None
    try:
        from app.models.delivery import Project
        from app.core.database import SessionLocal

        db = SessionLocal()
        try:
            q = db.query(Project.contact_person_id, Project.contact_person)
            row = None
            if key_id:
                row = q.filter((Project.code == key_id) | (Project.id == key_id)).first()
            if not row and key_name:
                row = q.filter(Project.name == key_name).first()
            if not row:
                return None, None
            cid = (row[0] or "").strip() if row[0] is not None else ""
            if not cid:
                return None, None
            cname = (row[1] or "").strip() or None
            return cid, cname
        finally:
            db.close()
    except Exception as e:
        logger_task.warning(f"查询项目对接人失败: {e}")
        return None, None


def _redispatch_candidate(user, rank: int) -> Dict:
    return {
        "rank": rank,
        "engineer_id": str(user.id),
        "name": user.name or user.username or str(user.id),
        "department": user.department,
        "job_level": user.job_level,
        "modules": user.modules or [],
        "duty": user.duty,
        "missing": profile_missing_fields(user.department, user.job_level),
        "scores": {"llm": 0, "semantic": 0, "history": 0, "total": 0},
        "tags": [],
    }


def _enrich_candidates_pin_contact(candidates: Optional[List[Dict]], ticket) -> List[Dict]:
    """按双树口径读取历史缺项，并在有项目对接人时打标置顶。"""
    base = [
        {**c, "missing": snapshot_missing_fields(c)}
        for c in (candidates or []) if isinstance(c, dict)
    ]
    cid, cname = _resolve_project_contact(ticket)
    if not cid:
        return base

    idx = next(
        (i for i, c in enumerate(base) if str(c.get("engineer_id") or "").strip() == cid),
        None,
    )
    if idx is not None:
        entry = base.pop(idx)
    else:
        entry = None
        try:
            from app.modules.tasks.api.users import load_assignable_users

            users = load_assignable_users(user_id=cid, limit=1)
            u = users[0] if users else None
        except Exception as e:
            logger_task.warning(f"补全项目对接人候选失败 contact_id={cid}: {e}")
            u = None
        if u:
            entry = _redispatch_candidate(u, 0)
        elif cname:
            entry = {
                "rank": 0,
                "engineer_id": cid,
                "name": cname,
                "department": None,
                "job_level": None,
                "modules": [],
                "duty": None,
                "missing": profile_missing_fields(None, None),
                "scores": {"llm": 0, "semantic": 0, "history": 0, "total": 0},
                "tags": [],
            }
        else:
            return base

    tags = [t for t in (entry.get("tags") or []) if t and t != _REDISPATCH_CONTACT_TAG]
    entry["tags"] = [_REDISPATCH_CONTACT_TAG] + tags
    base.insert(0, entry)
    for i, c in enumerate(base, 1):
        c["rank"] = i
    return base


def _fallback_redispatch_candidates() -> List[Dict]:
    """无候选快照时按双树画像完整度排列在职人员，保留部分缺项者供手动选择。"""
    try:
        from app.modules.tasks.api.users import load_assignable_users
        users = load_assignable_users(active_only=True)
    except Exception as e:
        logger_task.warning(f"拉取全部用户作重派兜底候选失败: {e}")
        return []

    eligible = [
        u for u in users
        if u.id and (u.name or "").strip() not in ("", "微信用户", "。。", "无")
        and ((u.department or "").strip() or u.job_level)
    ]
    eligible.sort(key=lambda u: u.has_profile, reverse=True)
    return [_redispatch_candidate(u, rank) for rank, u in enumerate(eligible, 1)]


# 注：派单说明（tip_detail）唯一出口见 app.services.redispatch_tip_service.build_redispatch_tip


# 解决方式总结 Worker 的 Redis 任务队列（与 ai/agents/AiTaskPlatform/services/resolution_worker.py 保持一致）
RESOLUTION_WORKER_QUEUE = "ors:resolution"
# 占位文案（前端 placeholder，不入库；这里用于识别"无内容"状态）
RESOLUTION_PLACEHOLDER_TEXT = "【请补充解决方法】"
RESOLUTION_PLACEHOLDER_ERROR = "【U老师自动总结出错了，请补充解决方法】"

comment_attachment_map = {}


# ============================================================
# ORS-1035：评论图片 VLM 打标（上传时描述，落库随附件 JSON）
# ============================================================

_COMMENT_IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.gif', '.webp'}
_COMMENT_IMAGE_DESC: Dict[str, str] = {}          # object_path → VLM 描述
_COMMENT_IMAGE_PENDING: set = set()               # 正在打标的 object_path
_COMMENT_IMAGE_DESC_CAP = 800                     # 内存护栏（上传远多于留存也够用）

_COMMENT_IMAGE_MIME = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                       '.png': 'image/png', '.bmp': 'image/bmp',
                       '.gif': 'image/gif', '.webp': 'image/webp'}


def _is_image_filename(name: str) -> bool:
    return os.path.splitext(str(name or "").lower())[1] in _COMMENT_IMAGE_EXTS


def _attachment_object_path(a) -> str:
    """attachments JSON 元素 → object_path（兼容 str 与 {path,...} dict 两种历史形态）"""
    if isinstance(a, str):
        return a
    if isinstance(a, dict):
        return str(a.get("path") or "")
    return ""


def _schedule_comment_image_describe(object_path: str, file_bytes: bytes) -> None:
    """上传即调度 VLM 描述：调 AI 服务 /api/ai/media/describe，结果进内存表。
    失败静默（评论本身不受影响；缺 desc 的图在下游只是"没描述"）。"""
    import asyncio
    if object_path in _COMMENT_IMAGE_DESC or object_path in _COMMENT_IMAGE_PENDING:
        return

    async def _run():
        try:
            import asyncio as _aio
            import base64
            import httpx
            ext = os.path.splitext(object_path.lower())[1]
            mime = _COMMENT_IMAGE_MIME.get(ext, "image/png")
            uri = f"data:{mime};base64,{base64.b64encode(file_bytes).decode()}"
            async with httpx.AsyncClient(timeout=45.0) as client:
                resp = await client.post(
                    f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/media/describe",
                    json={"images": [uri]},
                )
                payload = resp.json() if resp.content else {}
            if int(payload.get("code") or 0) == 0:
                desc = str((payload.get("data") or {}).get("desc") or "").strip()
                if desc:
                    if len(_COMMENT_IMAGE_DESC) >= _COMMENT_IMAGE_DESC_CAP:
                        for k in list(_COMMENT_IMAGE_DESC.keys())[:200]:
                            _COMMENT_IMAGE_DESC.pop(k, None)
                    _COMMENT_IMAGE_DESC[object_path] = desc[:400]
                    logger.info(f"[comment-desc] 打标完成: {object_path.rsplit('/', 1)[-1]}, desc={desc[:50]!r}")
            else:
                logger.warning(f"[comment-desc] AI 返回失败(静默): {str(payload.get('message'))[:80]}")
        except Exception as e:
            logger.warning(f"[comment-desc] 打标异常(静默): {object_path.rsplit('/', 1)[-1]}, {e}")
        finally:
            _COMMENT_IMAGE_PENDING.discard(object_path)

    _COMMENT_IMAGE_PENDING.add(object_path)
    asyncio.create_task(_run())


def _schedule_comment_desc_writeback(task_id: int, comment_id: int, img_paths: list) -> None:
    """评论落库后等待描述就绪（VLM 通常比用户点发送快）并写回 attachments JSON。
    独立 Session 写回；超时(60s)放弃——缺 desc 的图保持原样，下轮摘要当无描述处理。"""
    import asyncio

    async def _run():
        import time as _time
        from app.models.task import TaskComment
        from app.core.database import SessionLocal
        deadline = _time.time() + 60.0
        got: Dict[str, str] = {}
        while _time.time() < deadline:
            for p in img_paths:
                if p in _COMMENT_IMAGE_DESC:
                    got[p] = _COMMENT_IMAGE_DESC[p]
            if all(p in got for p in img_paths):
                break
            await asyncio.sleep(2.0)
        if not got:
            return
        db = SessionLocal()
        try:
            c = db.query(TaskComment).filter(TaskComment.id == comment_id).first()
            if not c or not c.attachments:
                return
            new_atts = []
            changed = False
            for a in c.attachments:
                p = _attachment_object_path(a)
                if p in got:
                    if isinstance(a, str):
                        new_atts.append({"path": a, "filename": os.path.basename(a), "desc": got[p]})
                        changed = True
                        continue
                    if isinstance(a, dict) and not str(a.get("desc") or "").strip():
                        a2 = dict(a)
                        a2["desc"] = got[p]
                        new_atts.append(a2)
                        changed = True
                        continue
                new_atts.append(a)
            if changed:
                c.attachments = new_atts
                db.commit()
                logger.info(f"[comment-desc] 写回评论#{comment_id}: {len(got)} 张图有描述")
        except Exception as e:
            logger.warning(f"[comment-desc] 写回失败(静默): comment={comment_id}, {e}")
        finally:
            db.close()

    asyncio.create_task(_run())


def _kb_supplement_notify_labels(ticket) -> tuple[Optional[str], Optional[str]]:
    """知识补充单的通知展示：编号位 kb-n，项目位「知识补充」。

    自动派单的补充单建单时没有受理人、不发新建通知；派到人后由 AI 派单服务回调
    POST /ticket-create-notification 补发。这条路径原先没带专属号，接单人收到的是
    内部 ticket_id（生产实锤 1303/1305）——这里统一按 metadata.kb_no 还原 kb-n。
    """
    meta = getattr(ticket, "metadata_info", None) or {}
    if isinstance(meta, str):
        try:
            import json as _json
            meta = _json.loads(meta)
        except Exception:
            return None, None
    if not isinstance(meta, dict) or meta.get("ticket_kind") != "kb_supplement":
        return None, None
    kb_no = meta.get("kb_no")
    number_label = f"kb-{kb_no}" if kb_no not in (None, "") else None
    return number_label, "知识补充"


async def _sync_kb_supplement_assignee(db: AsyncSession, ticket, assignee: str, assignee_name: str) -> None:
    """知识补充工单转派后，同步知识点上的接单人快照（知识库列表/详情直接展示这两个字段）。

    非知识补充单直接跳过；失败只记日志，不影响转派主流程。
    """
    try:
        meta = ticket.metadata_info or {}
        if meta.get("ticket_kind") != "kb_supplement":
            return
        qid = meta.get("supplement_question_id")
        if not qid:
            return
        from app.models.kb_supplement import KbSupplementQuestion
        q = await db.get(KbSupplementQuestion, str(qid))
        if q is None:
            return
        _old_assignee = q.assignee_id
        _changed = bool(_old_assignee and assignee
                        and not same_identity(str(_old_assignee), str(assignee)))
        if _changed:
            # 转派给另一人：上一轮的审核驳回意见是写给原接单人的，不带进新接单人的页面；
            # 「已驳回/补充中」对新人来说就是一张待填写的单，重置回 ticketed。
            if q.status in ("rejected", "drafting"):
                q.status = "ticketed"
            q.review_comment = None
        q.assignee_id = assignee
        q.assignee_name = assignee_name
        await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-supplement] 同步接单人快照失败 task={getattr(ticket, 'id', '?')}: {e}")


async def _add_system_comment(db: AsyncSession, task_id: int, content: str, operator: str, token: str = ""):
    """向讨论区添加一条系统操作评论，并 WS 广播。失败不阻塞主流程。"""
    try:
        comment_data = TicketCommentCreate(content=content, is_public=True)
        comment = await TicketService.add_comment(db, task_id, comment_data, operator, comment_attachment_map, token=token)
        if comment:
            await db.commit()
            await db.refresh(comment)
            try:
                await ws_broadcast_comment("comment.created", task_id, comment)
            except Exception:
                pass
        return comment
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(f"Failed to add system comment for task {task_id}: {e}")
        return None


async def _locked_metadata(db: AsyncSession, ticket) -> dict:
    """专用接口先锁定并重读 JSON 列，保留本事务中已修改的其他工单字段。"""
    await db.refresh(ticket, attribute_names=["metadata_info"], with_for_update=True)
    return dict(ticket.metadata_info or {})


async def _reload_ticket_with_comments(db: AsyncSession, task_id: int):
    """重新查询工单（含 comments 关系）。

    _add_system_comment 内的 db.commit() 会使 session 中已加载的关系过期，
    导致 FastAPI 序列化响应时访问 ticket.comments 触发异步上下文外的懒加载（MissingGreenlet）。
    在调用 _add_system_comment 之后、返回响应之前调用此函数刷新工单。
    """
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload
    from app.modules.tasks.models.ticket import Ticket, TicketComment
    result = await db.execute(
        select(Ticket).where(Ticket.id == task_id).options(
            joinedload(Ticket.comments.and_(TicketComment.is_public.is_(True)))
        ).execution_options(populate_existing=True)
    )
    return result.unique().scalar_one_or_none()


# 最近 step 更新的"操作方标识"：与 assigned_to / created_by 字段无关，只表示角色侧，
# 便于判定工单当前该轮到哪一方。
_ACTOR_SIDE_ASSIGNED = "assigned"
_ACTOR_SIDE_CREATOR = "creator"


def _actor_side(ticket, current_user, username: str) -> Optional[str]:
    """返回当前操作人属于接单人侧(assigned) 还是 提单人侧(creator)，都不是则 None。

    代提改造后优先读请求级角色缓存（由 `get_ticket_roles` 写入）：
    被代理人（已确认跟进）归 creator 侧（与代理人同侧，代表问题方），
    pending 期间不参与协商故为 None。缓存未命中时退化为原双键比较。

    安全：缓存以「操作人 + task_id」为键（见 `_roles_cache_key`），
    避免同一请求上下文内解析过他人角色后被复用（越权风险）。
    """
    roles = (_roles_cache.get() or {}).get(_roles_cache_key(current_user, getattr(ticket, "id", None)))
    if roles is not None:
        return roles.side
    if user_matches(current_user, getattr(ticket, 'assigned_to', None)):
        return _ACTOR_SIDE_ASSIGNED
    if user_matches(current_user, getattr(ticket, 'created_by', None)):
        return _ACTOR_SIDE_CREATOR
    if username and username and username == getattr(ticket, 'assigned_to', None):
        return _ACTOR_SIDE_ASSIGNED
    if username and username == getattr(ticket, 'created_by', None):
        return _ACTOR_SIDE_CREATOR
    return None


async def _build_step_notify_users(
    db,
    ticket,
    operator_side: Optional[str],
    op_username: str,
) -> List[str]:
    """构造步骤协商通知的收件人列表（对方侧）。

    规则：
    - 操作人是接单人侧(assigned) → 通知提单人(created_by) + 被代理人(principal)
    - 操作人是提单人侧(creator) → 通知接单人(assigned_to)
    - 其他（管理员/运维）→ 两侧都通知

    自动排除操作者本人（用 identity_keys 比对）。
    """
    created_by = getattr(ticket, 'created_by', None)
    assigned_to = getattr(ticket, 'assigned_to', None)

    if operator_side == _ACTOR_SIDE_ASSIGNED:
        targets = [created_by]
    elif operator_side == _ACTOR_SIDE_CREATOR:
        targets = [assigned_to]
    else:
        targets = [created_by, assigned_to]

    # 代提关系：追加已确认跟进的被代理人
    principal_key = None
    try:
        relation = await ProxyRelationService.get_task_relation(db, getattr(ticket, 'id', None))
        if relation and getattr(relation, 'principal_username', None):
            principal_key = getattr(relation, 'principal_username', None) or getattr(relation, 'principal_id', None)
    except Exception:
        pass
    if principal_key and principal_key not in targets:
        targets.append(principal_key)

    # 去 None / 空串 / 去重
    targets = list({t for t in targets if t})

    # 排除操作者本人（同一请求侧可能 created_by==assigned_to，也要去掉）
    if op_username:
        op_keys = set(identity_keys(op_username))
        targets = [t for t in targets if t not in op_keys]

    return targets


# 请求级角色缓存：键为 (操作人标识, task_id)，值 TicketRoles。
# 用 ContextVar 而非全局 dict，避免并发请求间串数据（安全：仅缓存本请求内已鉴权结果）。
_roles_cache: "contextvars.ContextVar[Optional[Dict[Any, Any]]]" = contextvars.ContextVar(
    "ticket_roles_cache", default=None
)


def _roles_cache_key(current_user: Any, task_id: Optional[int]) -> Any:
    """角色缓存键：必须含操作人标识。

    只按 task_id 缓存会在「同一请求内先以 A 身份解析、再问 B 的角色」时返回 A 的结果，
    造成越权误判；加上操作人双键（id + username）后天然隔离。
    """
    if not task_id:
        return None
    if isinstance(current_user, dict):
        uid = current_user.get("id") or current_user.get("user_id")
        uname = current_user.get("username")
    else:
        uid = getattr(current_user, "id", None)
        uname = getattr(current_user, "username", None)
    return (str(uid or ""), str(uname or ""), task_id)


async def get_ticket_roles(
    db: AsyncSession,
    ticket,
    current_user: Dict[str, Any],
    *,
    with_follower: bool = False,
):
    """本模块角色解析入口（委托 `app/core/ticket_roles.get_ticket_roles`）。

    额外做两件事：
    1. 结果按 (操作人, task_id) 缓存在请求级 ContextVar，同一请求多处判定不重复查库；
    2. `_actor_side` 读该缓存，从而让被代理人归 creator 侧（决策 7）。
    """
    if ticket is None:
        return None
    task_id = getattr(ticket, "id", None)
    cache_key = _roles_cache_key(current_user, task_id)

    # 命中缓存直接返回（with_follower 场景需真实关注态，不缓存）
    cache = _roles_cache.get()
    if not with_follower and cache and cache_key and cache_key in cache:
        return cache[cache_key]

    is_follower = False
    if with_follower and task_id:
        try:
            from app.modules.tasks.models.ticket import TaskFollower
            from sqlalchemy import select as _select
            me_keys = list(identity_keys(actor_username(current_user)))
            follower = await db.execute(
                _select(TaskFollower.id)
                .where(TaskFollower.task_id == task_id, TaskFollower.username.in_(me_keys))
                .limit(1)
            )
            is_follower = follower.first() is not None
        except Exception as e:
            logger_task.warning(f"读取关注关系失败 task_id={task_id}: {e}")

    roles = await core_get_ticket_roles(db, ticket, current_user, is_follower=is_follower)

    if cache is None:
        cache = {}
        _roles_cache.set(cache)
    if cache_key:
        cache[cache_key] = roles
    return roles


async def _load_relation(db: AsyncSession, task_id: int):
    """读取工单的代理关系（无关系返回 None）。失败不阻断主流程。"""
    return await core_load_relation(db, task_id)


def _apply_step_update_meta(ticket, current_user, username: str) -> Dict[str, Any]:
    """记录当前 step 更新元信息，并按对手回应规则累加回合。

    返回 dict：{bump_round: bool, round_reached_max: bool}，供调用方决定是否发软提醒。
    """
    side = _actor_side(ticket, current_user, username)
    prev_side = getattr(ticket, 'step_last_updated_by', None)

    # 对手回应：前一方有记录且与当前不同，加 1 回合；
    # 首次协商（无任何一方记录）也视为开启第 1 回合
    bump_round = False
    if side and (not prev_side or prev_side != side):
        bump_round = True
        ticket.step_negotiation_round = (getattr(ticket, 'step_negotiation_round', 0) or 0) + 1

    if side:
        ticket.step_last_updated_by = side
        ticket.step_last_updated_at = func.now()

    max_rounds = getattr(ticket, 'step_neg_max_rounds', settings.TICKET_STEP_MAX_NEGOTIATION_ROUNDS) or settings.TICKET_STEP_MAX_NEGOTIATION_ROUNDS
    cur_round = getattr(ticket, 'step_negotiation_round', 0) or 0
    esc_count = int(getattr(ticket, 'escalate_count', 0) or 0)
    is_escalated = esc_count > 0
    return {
        "bump_round": bump_round,
        "round": cur_round,
        "max_rounds": max_rounds,
        "escalate_count": esc_count,
        "escalated": is_escalated,
        # 已升级上报后不再受回合上限限制
        "round_reached_max": (not is_escalated) and cur_round >= max_rounds,
        "round_almost_max": (not is_escalated) and cur_round == max_rounds - 1,
    }


@router.post("/", response_model=TicketResponse)
async def create_task(
    ticket_data: TicketCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    import logging
    logger = logging.getLogger(__name__)

    if is_usp_requirement_or_bug_ticket(ticket_data.project_name, ticket_data.project_id, ticket_data.ticket_type):
        if not await can_submit_usp_ticket(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_PARTICIPANT_REQUIRED)
    else:
        specific_version = (is_usp_product_project(ticket_data.project_name, ticket_data.project_id)
                            and _has_concrete_usp_version((ticket_data.metadata_info or {}).get("usp_version")))
        if specific_version and not await can_submit_usp_baseline(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_VERSION_REQUIRED)
    
    try:
        username = actor_username(current_user) if current_user else "system"
        creator_id = to_user_id(current_user.get("id") if isinstance(current_user, dict) else None) or to_user_id(username) or username
        token = current_user.get('token') if isinstance(current_user, dict) else getattr(current_user, "token", None)
        logger.info(f"开始创建任务: title={ticket_data.title[:50] if ticket_data.title else '无标题'}, ticket_type={ticket_data.ticket_type}, created_by={creator_id}")
        
        ticket = await TicketService.create_ticket(db, ticket_data, creator_id, comment_attachment_map, token)
        logger.info(f"创建任务成功: task_id={ticket.id}, title={ticket.title[:50] if ticket.title else '无标题'}")
        
        # 记录创建操作日志
        user_name = current_user.get('name') or current_user.get('username') if current_user else None
        await OperationLogService.log(
            db=db,
            task_id=ticket.id,
            op_type=OperationType.CREATE,
            operator=username,
            operator_name=user_name,
            to_status=ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status),
            description=f"【创建人】{user_name or username} 创建了工单",
        )
        await OperationLogService.log(
            db=db,
            task_id=ticket.id,
            op_type=OperationType.STATUS_CHANGE,
            operator=username,
            operator_name=user_name,
            to_status=ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status),
            detail={"from": None, "to": ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)},
            description=f"【创建人】{user_name or username} 将工单状态变更为「{ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)}」",
        )
        
        return ticket
    except Exception as e:
        logger.error(f"创建任务失败: title={ticket_data.title[:50] if ticket_data.title else '无标题'}, error={str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"创建任务失败: {str(e)}")


@router.get("/", response_model=TicketListResponse)
async def get_tasks(
    request: Request,
    page: int = Query(1, ge=1, description="页码"),
    size: int = Query(10, ge=1, le=100, description="每页数量"),
    id: Optional[int] = Query(None, description="任务ID"),
    id_op: Optional[str] = Query(None, description="任务ID过滤操作：equals|gt|gte|lt|lte|ne"),
    title: Optional[str] = Query(None, description="任务标题"),
    title_op: Optional[str] = Query(None, description="标题过滤操作：equals|contains|notEquals"),
    status: Optional[str] = Query(None, description="任务状态，支持多个状态用逗号分隔"),
    priority: Optional[str] = Query(None, description="任务优先级"),
    ticket_type: Optional[str] = Query(None, description="任务类型"),
    created_by: Optional[str] = Query(None, description="创建者ID"),
    created_by_op: Optional[str] = Query(None, description="创建者过滤操作"),
    created_by_name: Optional[str] = Query(None, description="创建者姓名"),
    assigned_to: Optional[str] = Query(None, description="处理者ID"),
    assigned_to_op: Optional[str] = Query(None, description="处理者过滤操作"),
    assigned_to_name: Optional[str] = Query(None, description="处理者姓名"),
    customer: Optional[str] = Query(None, description="客户信息"),
    customer_op: Optional[str] = Query(None, description="客户过滤操作"),
    customer_name: Optional[str] = Query(None, description="客户姓名"),
    related_resource_id: Optional[int] = Query(None, description="关联资源ID"),
    related_resource_id_op: Optional[str] = Query(None, description="关联资源ID过滤操作"),
    keyword: Optional[str] = Query(None, description="关键词搜索"),
    tag: Optional[str] = Query(None, description="标签过滤"),
    project_name: Optional[str] = Query(None, description="项目名称"),
    project_name_op: Optional[str] = Query(None, description="项目名称过滤操作"),
    project_id: Optional[str] = Query(None, description="项目ID"),
    project_id_op: Optional[str] = Query(None, description="项目ID过滤操作"),
    source: Optional[str] = Query(None, description="任务来源"),
    source_op: Optional[str] = Query(None, description="来源过滤操作"),
    deadline_at: Optional[datetime] = Query(None, description="截止时间"),
    created_at_start: Optional[datetime] = Query(None, description="创建时间起始"),
    created_at_end: Optional[datetime] = Query(None, description="创建时间结束"),
    updated_at_start: Optional[datetime] = Query(None, description="更新时间起始"),
    updated_at_end: Optional[datetime] = Query(None, description="更新时间结束"),
    resolved_at_start: Optional[datetime] = Query(None, description="解决时间起始"),
    resolved_at_end: Optional[datetime] = Query(None, description="解决时间结束"),
    closed_at_start: Optional[datetime] = Query(None, description="关闭时间起始"),
    closed_at_end: Optional[datetime] = Query(None, description="关闭时间结束"),
    deadline_at_start: Optional[datetime] = Query(None, description="截止时间起始"),
    deadline_at_end: Optional[datetime] = Query(None, description="截止时间结束"),
    with_relations: bool = Query(False, description="是否同时返回关联工单完整数据（解决父子工单跨页问题）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    import logging
    logger = logging.getLogger(__name__)
    
    try:
        logger.info(f"开始获取任务列表, page={page}, size={size}, status={status}, keyword={keyword}, ticket_type={ticket_type}, priority={priority}")
        
        priority_enum = TicketPriority(priority) if priority else None
        ticket_type_enum = TicketType(ticket_type) if ticket_type else None
        logger.debug(f"优先级枚举转换完成, priority_enum={priority_enum}, ticket_type_enum={ticket_type_enum}")

        query_params = TicketQueryParams(
            page=page,
            size=size,
            id=id,
            id_op=id_op,
            title=title,
            title_op=title_op,
            status=status,
            priority=priority_enum,
            ticket_type=ticket_type_enum,
            created_by=created_by,
            created_by_op=created_by_op,
            created_by_name=created_by_name,
            assigned_to=assigned_to,
            assigned_to_op=assigned_to_op,
            assigned_to_name=assigned_to_name,
            customer=customer,
            customer_op=customer_op,
            customer_name=customer_name,
            related_resource_id=related_resource_id,
            related_resource_id_op=related_resource_id_op,
            keyword=keyword,
            tag=tag,
            project_name=project_name,
            project_name_op=project_name_op,
            project_id=project_id,
            project_id_op=project_id_op,
            source=source,
            source_op=source_op,
            deadline_at=deadline_at,
            created_at_start=created_at_start,
            created_at_end=created_at_end,
            updated_at_start=updated_at_start,
            updated_at_end=updated_at_end,
            resolved_at_start=resolved_at_start,
            resolved_at_end=resolved_at_end,
            closed_at_start=closed_at_start,
            closed_at_end=closed_at_end,
            deadline_at_start=deadline_at_start,
            deadline_at_end=deadline_at_end,
            with_relations=with_relations,
        )
        logger.debug(f"查询参数构建完成, query_params={query_params}")

        auth_header = request.headers.get("Authorization")
        token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None
        logger.debug(f"获取认证信息完成, has_token={token is not None}")

        result = await TicketService.get_tickets(db, query_params, token)
        logger.info(f"获取任务列表成功, total={result.get('total', 0)}, items_count={len(result.get('items', []))}")
        return await project_task_list(db, result, current_user)
    except Exception as e:
        logger.error(f"获取任务列表失败: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取任务列表失败: {str(e)}")


@router.post("/filter", response_model=TicketListResponse)
async def filter_tasks(
    filter_request: TicketFilterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    import logging
    logger = logging.getLogger(__name__)

    try:
        logger.debug(f"开始复合过滤查询任务列表, filters_count={len(filter_request.filters) if filter_request.filters else 0}, page={filter_request.page}, size={filter_request.size}")

        auth_header = request.headers.get("Authorization")
        token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None

        # 当前用户：username 供「我关注的」等过滤；user_id 供归档过滤（ArchiveReport.created_by/reviewer 存 user_id）
        current_username = actor_username(current_user)
        current_user_id = str(current_user.get("id") or current_user.get("user_id") or "") if isinstance(current_user, dict) else ""

        result = await TicketService.filter_tickets(db, filter_request, token, current_username, current_user_id)
        logger.debug(f"复合过滤查询任务列表成功, total={result.get('total', 0)}")
        return await project_task_list(db, result, current_user)
    except Exception as e:
        logger.error(f"复合过滤查询任务列表失败: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"复合过滤查询任务列表失败: {str(e)}")


@router.post("/filter/counts", response_model=List[int])
async def filter_tasks_counts(
    batch_request: TicketBatchCountRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """批量计数：每组 queries 独立统计 total，一次网络往返返回多组角标数。

    供系统任务页「全部/项目相关/待我处理/与我相关/我关注的」分类角标使用，
    替代前端并发多次 POST /filter（减少认证/中间件开销与连接占用）。
    """
    try:
        auth_header = request.headers.get("Authorization")
        token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None

        # 当前用户：username 供「我关注的」角标；user_id 供归档角标
        current_username = actor_username(current_user)
        current_user_id = str(current_user.get("id") or current_user.get("user_id") or "") if isinstance(current_user, dict) else ""

        totals = []
        for q in batch_request.queries:
            totals.append(await TicketService.count_tickets(db, q, token, current_username, current_user_id))
        return totals
    except Exception as e:
        logger = logging.getLogger(__name__)
        logger.error(f"批量计数失败: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"批量计数失败: {str(e)}")


@router.post("/{task_id}/follow", response_model=dict)
async def follow_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """关注工单（卡片星标）。幂等：重复关注只刷新 created_at，不报错。

    归属人由服务端 token 解析（actor_username），前端无法替他人关注。
    """
    exists = await db.execute(select(Task.id).where(Task.id == task_id))
    if exists.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    # MySQL INSERT ... ON DUPLICATE KEY UPDATE：多端并发点星标不撞唯一键回滚
    stmt = mysql_insert(TaskFollower).values(task_id=task_id, username=username)
    stmt = stmt.on_duplicate_key_update(created_at=func.now())
    await db.execute(stmt)
    await db.commit()

    return {"ok": True, "task_id": task_id, "followed": True}


@router.delete("/{task_id}/follow", response_model=dict)
async def unfollow_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """取消关注（取消星标）。幂等：未关注时返回 0 行影响，不报错。"""
    username = actor_username(current_user)
    await db.execute(
        delete(TaskFollower).where(
            TaskFollower.task_id == task_id,
            TaskFollower.username == username,
        )
    )
    await db.commit()

    return {"ok": True, "task_id": task_id, "followed": False}


@router.get("/stats/overview", response_model=dict)
async def get_task_stats(
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        stats = await TicketService.get_ticket_stats(db)
        return stats
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"获取统计信息失败: {str(e)}")


# ⚠️ 静态路径端点必须声明在下面的贪婪路径 GET /{task_id} 之前：
# FastAPI 按注册顺序匹配，`GET /tasks/{task_id}`（task_id: int）会抢先吃下
# `/tasks/on-behalf-candidates`，int 解析失败 → 422 int_parsing（path.task_id）。
@router.get("/on-behalf-candidates", response_model=List[OnBehalfCandidate])
async def get_on_behalf_candidates(
    project_id: Optional[str] = Query(None, description="项目ID，用于把同项目人员排在前面"),
    keyword: Optional[str] = Query(None, description="按姓名 / username 模糊过滤"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """代他人提单选人候选（见设计文档 §3.5）。

    为什么不复用现有接口：
      - `GET /api/tasks/{id}/project-members` 需要 task_id —— 提单时工单尚不存在；
      - `GET /api/tasks/assignable-users` 无项目参数。

    返回：在职（users.status='active'）用户，`group='project'` 段在前、`'all'` 段在后。
    **分组标记必须显式返回**：现有 project-members 的 role_name 在项目成员段可能为空，
    前端无法靠它区分分组，只能靠位置猜，很脆。
    """
    try:
        from app.core.db import SessionLocal
        from app.models.identity import UserDB

        me_id = to_user_id(current_user.get("id") if isinstance(current_user, dict) else None)
        me_keys = set(identity_keys(actor_username(current_user))) | ({me_id} if me_id else set())

        kw = (keyword or "").strip().lower()

        def _query(pid: Optional[str]):
            sync_db = SessionLocal()
            try:
                project_user_ids: set = set()
                if pid:
                    try:
                        members = db_manager.get_project_members(pid, include_usp=False) or []
                        for m in members:
                            for key in ("id", "username"):
                                val = (m.get(key) or "").strip()
                                if val:
                                    project_user_ids.add(val)
                    except Exception as exc:
                        logger_task.warning(f"代提选人：取项目成员失败 project_id={pid}: {exc}")

                users = (
                    sync_db.query(UserDB)
                    .filter(UserDB.status == "active")
                    .all()
                )
                return project_user_ids, [
                    {
                        "id": (u.id or "").strip(),
                        "username": (u.username or "").strip(),
                        "name": u.name,
                    }
                    for u in users
                ]
            finally:
                sync_db.close()

        project_user_ids, users = await run_in_threadpool(_query, project_id)

        def _sort_key(u: Dict[str, Any]):
            return (u.get("name") or u.get("username") or "").lower()

        project_items: List[OnBehalfCandidate] = []
        other_items: List[OnBehalfCandidate] = []

        for u in sorted(users, key=_sort_key):
            uid = u["id"]
            uname = u["username"]
            if not uid or not uname:
                continue
            # 排除自己（不给自己代提）
            if uid in me_keys or uname in me_keys:
                continue
            if kw and kw not in (u.get("name") or "").lower() and kw not in uname.lower():
                continue
            in_project = bool(
                project_user_ids and (uid in project_user_ids or uname in project_user_ids)
            )
            item = OnBehalfCandidate(
                id=uid, username=uname, name=u.get("name") or uname,
                group="project" if in_project else "all",
            )
            (project_items if in_project else other_items).append(item)

        return project_items + other_items
    except HTTPException:
        raise
    except Exception as e:
        logger_task.error(f"代提选人查询失败: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="代提选人查询失败")


@router.get("/{task_id}", response_model=TicketResponse)
async def get_task(
    request: Request,
    task_id: int,
    load_comments: bool = Query(False, description="是否加载评论"),
    db: AsyncSession = Depends(get_db)
):
    import logging
    logger = logging.getLogger(__name__)
    
    auth_header = request.headers.get("Authorization")
    token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None

    try:
        logger.info(f"开始获取任务详情: task_id={task_id}, load_comments={load_comments}")
        
        ticket = await TicketService.get_ticket_by_id(db, task_id, load_comments, token)
        if not ticket:
            logger.warning(f"任务未找到: task_id={task_id}")
            raise HTTPException(status_code=404, detail="任务未找到")
        logger.info(f"获取任务详情成功: task_id={task_id}, load_comments={load_comments}")

        # 相关参与人：评论参与人 + 业务角色参与人合并（不区分来源）
        # 详情接口也要回填（否则详情页看不到业务角色参与人）
        try:
            from app.modules.tasks import participant_service
            _pmap = await run_in_threadpool(
                participant_service.fetch_participants_map_merged, [ticket.id], None)
            setattr(ticket, "participants", _pmap.get(ticket.id, []))
        except Exception as participant_err:
            logger.warning(f"参与人回填失败 task_id={task_id}: {participant_err}")

        # 代他人提单（代理提单）：详情接口回填代理关系字段（口径与列表一致：
        # 视角标记按 token 身份判定，姓名仅参与人可见）——
        # 作为详情页「关系横幅」独立接口的兜底，也让代理关系在全链路可审计。
        try:
            from app.core.security import decode_token as _decode_token
            _payload = _decode_token(token) if token else None
            _me_username = (_payload or {}).get("sub")
            _user_map = await TicketService._get_user_map(token)
            await TicketService._attach_proxy_relations(db, [ticket], _user_map, _me_username)
        except Exception as proxy_err:
            logger.warning(f"代理关系回填失败 task_id={task_id}: {proxy_err}")
        
        # 记录查看操作日志（带5分钟去重）
        if token:
            try:
                from app.core.security import decode_token
                payload = decode_token(token)
                username = payload.get("sub") if payload else None
                if username:
                    user_name = payload.get("name", username) if payload else username
                    await OperationLogService.log_view(
                        db=db,
                        task_id=task_id,
                        username=username,
                        user_name=user_name,
                        ticket_created_by=getattr(ticket, 'created_by', None),
                        ticket_assigned_to=getattr(ticket, 'assigned_to', None),
                    )
            except Exception as view_err:
                logger.warning(f"Failed to log view for task {task_id}: {view_err}")

        # ── 二次派单感知增强（M2）：组装 redispatch 子对象（读 task_dispatch_log 最新一条）──
        try:
            from app.models.task_dispatch_log import TaskDispatchLog
            from sqlalchemy import select as _sel
            # 权限控制：派单理由相关属较敏感信息，按下述身份矩阵返回，避免无关查看者拿到：
            #   - result.reasoning（"为什么派给他"）→ 「接单人 / 提单人 / 管理员 / 有 operate 权限」可见
            #   - result.tip_detail：提单人/管理员看提单侧说明；接单人仅在「摇人吧挂现场内容」时看接单侧提醒

            # （接单人身份依据 _log.assigned_id（本轮真正被派单对象）判定，见下 `_viewer_assignee`）
            _viewer_user = None
            _viewer_creator = False
            _viewer_operate = False
            try:
                from app.core.database import get_user_with_roles
                from app.core.user_identity import user_matches
                from app.core.security import decode_token
                if token:
                    _payload = decode_token(token)
                    _uname = (_payload or {}).get("sub")
                    if _uname:
                        _viewer_user = get_user_with_roles(_uname)
                        if _viewer_user:
                            _viewer_creator = user_matches(_viewer_user, getattr(ticket, "created_by", None))
                            _perms = _viewer_user.get("permissions") or []
                            _viewer_operate = "backend:tasks:operate" in _perms
            except Exception:
                _viewer_user = None
                _viewer_creator = False
                _viewer_operate = False
            # 最近一次「人工转派」的原因：**和派单原因放在一起展示**，不进工单动态。
            # 转派走 operation_log（不写 task_dispatch_log），原因落在 detail.reason。
            # 权限与派单原因一致：只给接单人 / 提单人 / 有 operate 权限。
            # ⚠️ 必须算在 `if _log is not None` **之外** —— 下面 else 分支（无派单日志）
            #    也要用它。（同函数内变量先用后赋值＝UnboundLocalError，本仓踩过一次。）
            _viewer_ok = _viewer_operate
            # 接单人身份按**工单当前的 assigned_to** 判（与下面 _viewer_assignee 同一口径）。
            # 这里不能用 _viewer_assignee —— 它依赖 _log，此刻还没查。
            _viewer_is_assignee = bool(
                _viewer_user and user_matches(_viewer_user, getattr(ticket, "assigned_to", None))
            )
            _reassign_reason = None
            if _viewer_ok or _viewer_creator or _viewer_is_assignee:
                try:
                    from app.models.task import TaskOperationLog, OperationType
                    _relog = (await db.execute(
                        _sel(TaskOperationLog)
                        .where(TaskOperationLog.task_id == task_id,
                               TaskOperationLog.operation_type == OperationType.REASSIGN)
                        .order_by(TaskOperationLog.id.desc())
                        .limit(1)
                    )).scalars().first()
                    if _relog is not None and isinstance(_relog.detail, dict):
                        _d = _relog.detail
                        # 没填文字时用「派错了 / 阶段转派 / 其它」兜底 —— 转派时选了类型
                        # 但没写说明，那个类型本身就是他给的原因。
                        _reassign_reason = (
                            str(_d.get("reason") or "").strip()
                            or _REASSIGN_KIND_ZH.get(str(_d.get("kind") or ""))
                            or None
                        )
                except Exception as _re:
                    logger.warning(f"读取转派原因失败 task_id={task_id}: {_re}")

            _log = (await db.execute(
                _sel(TaskDispatchLog)
                .where(TaskDispatchLog.task_id == task_id)
                .order_by(TaskDispatchLog.dispatch_round.desc())
                .limit(1)
            )).scalars().first()
            if _log is not None:
                user_map = await TicketService._get_user_map(token)
                prof = dict(_log.profile or {})
                assigned_name = user_map.get(_log.assigned_id, _log.assigned_id)
                pref_name = user_map.get(_log.preferred_id) if _log.preferred_id else None
                # 接单人身份：以**工单当前的 assigned_to** 为准。
                # 为什么不能只看 `_log.assigned_id`：人工转派走的是 operation_log，
                # **不写 TaskDispatchLog** —— 转派后这张表的最后一轮仍是"原来那次派单"，
                # assigned_id 还是旧接单人，于是新接单人被判成"不是接单人"、看不到派单原因。
                # 兜底：工单没有 assigned_to 时（老数据）仍按本轮派单对象判。
                _assignee_ref = getattr(ticket, "assigned_to", None) or _log.assigned_id
                _viewer_assignee = bool(_viewer_user and user_matches(_viewer_user, _assignee_ref))
                # 面向用户展示的派单理由：把 reasoning 里可能残留的 users.id 替换为姓名
                # （供 tip_detail 话术与接单人/提单人/管理员的「派单原因」共用）
                reasoning_display = clean_reasoning_for_display(_log.reasoning, _log, user_map)
                # 列表 / 气泡 / 详情同一出口（未派到倾向人走详情模板，Step0 走短句）
                tip_detail = build_redispatch_tip(_log, user_map)
                # 二次派单感知增强（M2 兜底）：候选快照为空（老工单 Step0/精排不足 → 空落库）时，
                # 拉全部启用工程师作兜底候选，保证重派弹窗有可选项；重派落地后由流水线覆盖。
                # 临时：项目对接人打标置顶（无对接人则不改序）。
                _cands = _enrich_candidates_pin_contact(
                    _log.candidates if _log.candidates else _fallback_redispatch_candidates(),
                    ticket,
                )
                setattr(ticket, "redispatch", {
                    "dispatch_round": _log.dispatch_round,
                    "reassign_reason": _reassign_reason,
                    "candidates": _cands,
                    "result": {
                        "assigned_id": _log.assigned_id,
                        "assigned_name": assigned_name,
                        "preferred_id": _log.preferred_id,
                        "preferred_name": pref_name,
                        "confidence": _log.confidence,
                        "decision_type": _log.decision_type,
                        # 派单理由：接单人 / 提单人 / 管理员 / 工单操作权限 可见；普通第三方不返回
                        "reasoning": reasoning_display if (
                            _viewer_assignee or _viewer_creator or _viewer_operate
                        ) else None,
                        "profile": {
                            "dept": prof.get("dept"),
                            "job_level": prof.get("job_level"),
                            "modules": prof.get("modules"),
                            "duty": prof.get("duty"),
                            "missing": snapshot_missing_fields(prof),
                            "specified_name": (prof.get("specified_name") or "").strip() or None,
                        } if prof else None,
                        "matched_pref": _log.matched_pref,
                        "name_collision": _log.name_collision,
                        "pinyin_match": _log.pinyin_match,
                        # 派单提醒：提单人/运维看完整 tip；接单人看摇人吧错位专用提醒（角度不同）
                        "tip_detail": (
                            tip_detail if (_viewer_creator or _viewer_operate)
                            else (yaorenba_assignee_tip(prof) if _viewer_assignee else None)
                        ),
                    },
                })
            else:
                # 无派单日志（老工单/未派过单）：重派弹窗没有候选会形成「无法选人→无法重派→无新日志」死锁，
                # 故仍给兜底候选（拉全部启用工程师，有画像优先），保证弹窗有可选项。重派落地后由流水线覆盖。
                # 临时：项目对接人打标置顶（无对接人则不改序）。
                setattr(ticket, "redispatch", {
                    "dispatch_round": 0,
                    # 没有派单日志也要给转派原因：转派可能发生在「从未自动派单」的工单上
                    "reassign_reason": _reassign_reason,
                    "candidates": _enrich_candidates_pin_contact(
                        _fallback_redispatch_candidates(), ticket,
                    ),
                    "result": None,
                })
        except Exception as redisp_err:
            logger.warning(f"组装 redispatch 失败 task_id={task_id}: {redisp_err}")

        # 临时：详情页「重新指派」选人置顶用（无对接人则为空）
        try:
            _cid, _cname = _resolve_project_contact(ticket)
            setattr(ticket, "project_contact_person_id", _cid)
            setattr(ticket, "project_contact_person_name", _cname)
        except Exception as contact_err:
            logger.warning(f"回填项目对接人失败 task_id={task_id}: {contact_err}")

        # current_archive_report 已由 TicketService.get_ticket_by_id 填充
        response = TicketResponse.model_validate(ticket)
        response.archived_by = None

        # 回填业务角色参与人（TaskParticipantRole 新表；和评论触发的 TaskParticipant 解耦）
        try:
            response.participant_roles = await _fetch_participant_roles(db, task_id)
        except Exception as pr_err:
            logger.warning(f"回填业务角色参与人失败 task_id={task_id}: {pr_err}")
            response.participant_roles = None

        return response
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取任务详情失败: task_id={task_id}, load_comments={load_comments}, error={str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取任务详情失败: {str(e)}")


def _similar_item_from_task(t) -> dict:
    status = t.status.value if hasattr(t.status, "value") else str(t.status)
    return {
        "task_id": t.id,
        "title": (t.title or "")[:80] or f"工单#{t.id}",
        "status": status,
        "project_name": getattr(t, "project_name", "") or "",
        "archived": status == "archived",
    }


async def _attach_reports(db: AsyncSession, items: list) -> None:
    """scope=review：为每条补该工单最新一版「已通过」归档报告 + 审核人显示名。

    相似工单可能没走过知识沉淀（无 approved 报告），此时 report 置 None。
    """
    from app.models.task import ArchiveReport
    from app.models.identity import UserDB

    ids = []
    for it in items:
        try:
            ids.append(int(it.get("task_id")))
        except (TypeError, ValueError):
            continue
    if not ids:
        return

    rows = (await db.execute(
        select(ArchiveReport)
        .where(ArchiveReport.task_id.in_(ids))
        .where(ArchiveReport.submit_status == "approved")
        .order_by(ArchiveReport.task_id.asc(), ArchiveReport.version.desc())
    )).scalars().all()
    latest: Dict[int, Any] = {}
    for row in rows:
        latest.setdefault(row.task_id, row)  # 同单取最高 version

    reviewer_ids = {r.reviewer for r in latest.values() if r.reviewer}
    name_map: Dict[str, str] = {}
    if reviewer_ids:
        result = await db.execute(
            select(UserDB.id, UserDB.username, UserDB.name).where(UserDB.id.in_(reviewer_ids))
        )
        for row in result.all():
            name_map[row.id] = row.name or row.username or row.id

    for it in items:
        try:
            report = latest.get(int(it.get("task_id")))
        except (TypeError, ValueError):
            report = None
        if not report:
            it["report"] = None
            continue
        reviewed_at = report.reviewed_at
        it["report"] = {
            "content": report.content or "",
            "version": report.version,
            "reviewer": report.reviewer,
            "reviewer_name": name_map.get(report.reviewer) if report.reviewer else None,
            "reviewed_at": (
                reviewed_at.isoformat() if hasattr(reviewed_at, "isoformat")
                else (reviewed_at or None)
            ),
        }


async def _hydrate_similar_from_db(
    db: AsyncSession,
    items: list,
    exclude_id: int,
    limit: int,
    min_score: Optional[float] = None,
) -> list:
    """按向量检索顺序把 task_id 回表，补 status/project_name，并带上相似度分数。

    分数来自 AI 侧 ticket_resolutions 检索出参 ``score``（dense **余弦** 0~1，见
    ai/core/retrieval.py:rank_similar_tickets），用于阈值过滤与调用方映射。
    列表顺序仍由 AI 侧 RRF+verified 权重决定；勿把 score 再当 RRF 小分读。
    向量召回本身已闸在 review_status=approved，故这里不再按工单状态过滤。
    min_score 给定时先过滤再截断（与 SIMILAR_TICKET_MIN_COSINE≈0.55 同量级）。
    """
    from app.modules.tasks.models.ticket import Task
    hits = similar_tickets.filter_similar_ticket_hits(items or [], exclude_id, min_score)
    ids = [hit["task_id"] for hit in hits]
    src_by_tid = {hit["task_id"]: hit for hit in hits}
    if not ids:
        return []
    stmt = select(Task).where(Task.id.in_(ids), Task.id != exclude_id)
    rows = (await db.execute(stmt)).scalars().all()
    by_id = {t.id: t for t in rows}

    # ORS-1035：相似单的评论区图片（每单 ≤3 张，object_path 由前端走带鉴权的
    # 附件代理出图）——归档人弹层展开即可对照现场/报错截图，不用跳单
    similar_images: Dict[int, list] = {tid: [] for tid in ids}
    try:
        from app.models.task import TaskComment
        crows = (await db.execute(
            select(TaskComment.task_id, TaskComment.attachments)
            .where(TaskComment.task_id.in_(ids), TaskComment.is_public.is_(True))
            .order_by(TaskComment.created_at.desc())
            .limit(300)
        )).all()
        for ctid, catts in crows:
            bucket_list = similar_images.setdefault(int(ctid), [])
            for a in catts or []:
                p = _attachment_object_path(a)
                if p and _is_image_filename(p) and p not in bucket_list:
                    bucket_list.append(p)
                    if len(bucket_list) >= 3:
                        break
    except Exception as e:
        logger.warning(f"相似单图片收集失败(忽略): {e}")

    out = []
    for tid in ids:
        t = by_id.get(tid)
        if not t:
            continue
        src = src_by_tid.get(tid) or {}
        item = _similar_item_from_task(t)
        item["score"] = src["score"]
        item["verified"] = src.get("verified") or "unknown"
        # 卡正文（问题/根因/解决三段式，已 approved 的沉淀卡=全公司共享资产），
        # 归档人弹层内直接对照；脱敏口径与标题一致
        item["summary"] = str(src.get("summary") or "")[:600]
        item["image_paths"] = (similar_images.get(tid) or [])[:3]
        out.append(item)
        if len(out) >= limit:
            break
    return out


@router.get("/{task_id}/similar", response_model=dict)
async def get_similar_tasks(
    task_id: int,
    limit: int = Query(10, description="返回相似工单条数上限（按数量取前 N 条）"),
    min_score: float = Query(
        0.0, ge=0.0,
        description="相似度阈值：低于该分的相似工单不返回（0=不过滤）。作用于 score（dense 余弦 0~1）"),
    scope: str = Query("remind", description="返回深度：remind=轻量列表；review=附带知识沉淀报告与审核人/时间"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """相似工单（供审核页 / 讨论区 @# 用）：单一出口 —— Qdrant 已沉淀卡的向量召回。

    出参 `similar` 按检索侧排序（RRF+verified），每项：

    ```
    {
      "task_id": 456,
      "title": "充电桩无法启动",
      "status": "archived",      // 工单当前状态
      "project_name": "XX项目",
      "archived": true,          // status == archived 的便捷位
      "score": 0.72,             // dense 余弦相似度（0~1，可当百分比映射）
      "verified": "confirmed",   // confirmed / rejected / recurred / unknown
      "report": {                // 仅 scope=review 且该单有 approved 知识沉淀报告时存在
        "content": "## 问题…", "version": 2,
        "reviewer": "u1001", "reviewer_name": "张三",
        "reviewed_at": "2026-10-14T10:00:00"
      }
    }
    ```

    - `limit`：按数量取前 N 条（默认 10，上限 30）。
    - `min_score`：按余弦阈值过滤（先过滤再截断）；0 表示不过滤。
      AI 侧另有 SIMILAR_TICKET_MIN_COSINE（默认 0.55）；前端常用同值再滤一道。
    - `scope=remind`（默认）不带 `report`；`scope=review` 带上。
    - 已沉淀 = Qdrant 里 review_status=approved 的卡（人工放行 + 知识沉淀审核通过）；
      Qdrant 不可用即返回空列表，不用 MySQL 兜底。排除自身、跨项目可分享。
    """
    import logging
    from app.modules.tasks.models.ticket import Task
    logger = logging.getLogger(__name__)
    scope_norm = (scope or "remind").strip().lower()
    if scope_norm not in ("remind", "review"):
        scope_norm = "remind"
    try:
        cur = await db.get(Task, task_id)
        if not cur:
            raise HTTPException(status_code=404, detail="任务未找到")
        from app.modules.tasks.services.knowledge_review import review_detail
        from app.modules.admin.services.knowledge_service import anonymous_text
        if scope_norm == "review":
            from app.models.task import ArchiveReport
            review = (await db.execute(select(ArchiveReport).where(ArchiveReport.task_id == task_id)
                .order_by(ArchiveReport.version.desc()).limit(1))).scalar_one_or_none()
            if not review or review.submit_status != "submitted":
                raise HTTPException(403, "当前工单没有待审报告")
            await review_detail(db, current_user, review.id)
        cap = max(1, min(int(limit or 10), 30))
        floor = float(min_score or 0) or None

        items: list = []
        retrieval_available = False
        try:
            hits, retrieval_status = await similar_tickets.fetch_similar_ticket_hits(task_id, cap)
            if retrieval_status == "ok":
                retrieval_available = True
                items = await _hydrate_similar_from_db(db, hits, task_id, cap, min_score=floor)
        except Exception as e:
            logger.warning(f"相似工单向量检索不可用，返回空: task_id={task_id}, error={e}")

        if scope_norm == "review":
            await _attach_reports(db, items)
        for item in items:
            similar_task = await db.get(Task, item["task_id"])
            item.pop("project_name", None)
            item["title"] = await anonymous_text(db, similar_task, item.get("title"))
            if item.get("summary"):
                item["summary"] = await anonymous_text(db, similar_task, item["summary"])
            if item.get("report"):
                item["report"].pop("reviewer", None)
                item["report"].pop("reviewer_name", None)
                item["report"]["content"] = await anonymous_text(db, similar_task, item["report"].get("content"))

        return {"task_id": task_id, "scope": scope_norm, "similar": items[:cap],
                "retrieval_status": "ok" if retrieval_available else "unavailable"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"相似工单检索失败: task_id={task_id}, error={str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"相似工单检索失败: {str(e)}")


@router.get("/my-followups/count")
async def get_my_followups_count(
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """「待我跟进」角标数：我是被代理人、关系 pending、工单未终结。"""
    try:
        me_id = to_user_id(current_user.get("id") if isinstance(current_user, dict) else None) \
            or to_user_id(actor_username(current_user))
        if not me_id:
            return {"count": 0}
        count = await ProxyRelationService.count_pending_for_principal(db, me_id)
        return {"count": count}
    except Exception as e:
        logger_task.error(f"待我跟进计数失败: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="待我跟进计数失败")


@router.get("/{task_id}/proxy-relations", response_model=List[ProxyRelationResponse])
async def get_proxy_relations(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """查询工单的代理关系（仅参与人可见，非参与人返回 403）。

    安全：先解析角色集合，非参与人一律 403，避免泄露「谁代谁提单」。
    """
    try:
        relation = await ProxyRelationService.get_task_relation(db, task_id)
        if not relation:
            return []

        ticket = await TicketService.get_ticket_by_id(db, task_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="任务未找到")

        roles = resolve_ticket_roles(ticket, current_user, relation)
        if not roles.is_related:
            raise HTTPException(status_code=403, detail="无权查看该工单的代理关系")

        return [_proxy_relation_response(relation, roles)]
    except HTTPException:
        raise
    except Exception as e:
        logger_task.error(f"查询代理关系失败 task_id={task_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="查询代理关系失败")


@router.post("/{task_id}/proxy-relations/{relation_id}/ack", response_model=ProxyRelationResponse)
async def ack_proxy_relation(
    task_id: int,
    relation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """被代理人确认跟进（pending → acknowledged，获协办权）。

    安全：**仅被代理人本人**可调用，以 token 身份为准，不信任前端传入的 principal_id。
    """
    return await _handle_relation_action(db, task_id, relation_id, current_user, action="ack")


@router.post("/{task_id}/proxy-relations/{relation_id}/decline", response_model=ProxyRelationResponse)
async def decline_proxy_relation(
    task_id: int,
    relation_id: int,
    payload: ProxyRelationDeclineRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """被代理人拒绝（与我无关，pending → declined，需填原因）。

    工单不中断：代理人继续兜底推进，其 created_by 身份不受影响。
    """
    return await _handle_relation_action(
        db, task_id, relation_id, current_user, action="decline", remark=payload.remark
    )


def _proxy_relation_response(relation, roles) -> ProxyRelationResponse:
    """组装关系响应（含当前用户视角标记与参与人姓名，便于前端直接渲染）。"""
    user_map = {}
    try:
        from app.services.user_service import user_service
        user_map = user_service.get_user_map() or {}
    except Exception:
        pass

    agent_id = getattr(relation, "agent_id", None) or ""
    principal_id = getattr(relation, "principal_id", None) or ""

    return ProxyRelationResponse(
        id=relation.id,
        task_id=relation.task_id,
        relation_status=relation.relation_status,
        source=getattr(relation, "source", None),
        remark=getattr(relation, "remark", None),
        is_agent=roles.is_agent,
        is_principal=roles.is_principal or roles.is_pending_principal,
        is_assignee=roles.is_assignee,
        agent_name=user_map.get(agent_id) or getattr(relation, "agent_username", None) or agent_id,
        # 未注册 / 未实名的 wechat id 不下发裸 id，前端缺省「代未知用户提交」
        principal_name=user_map.get(principal_id),
        notified_at=relation.notified_at,
        acked_at=relation.acked_at,
        declined_at=relation.declined_at,
        created_at=relation.created_at,
    )


async def _handle_relation_action(
    db: AsyncSession,
    task_id: int,
    relation_id: int,
    current_user: Dict[str, Any],
    *,
    action: str,
    remark: str = "",
) -> ProxyRelationResponse:
    """关系动作公共实现（ack / decline）：身份 + 归属双校验 + 审计。"""
    try:
        ticket = await TicketService.get_ticket_by_id(db, task_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="任务未找到")

        relation = await ProxyRelationService.get_by_id(db, relation_id)
        if not relation or relation.task_id != task_id:
            raise HTTPException(status_code=404, detail="代理关系未找到")

        # 归属校验：仅被代理人本人
        from app.core.user_identity import user_matches as _user_matches
        if not _user_matches(
            current_user, relation.principal_id, relation.principal_username
        ):
            logger_task.warning(
                f"越权访问代理关系 task_id={task_id} relation_id={relation_id} "
                f"operator={actor_username(current_user)}"
            )
            raise HTTPException(status_code=403, detail="无权操作该代理关系")

        operator_username = actor_username(current_user)

        if action == "ack":
            await ProxyRelationService.acknowledge(db, relation, operator_username)
            log_desc = f"【被代理人】{operator_username} 确认跟进本工单"
            notify_action, notify_reason = "acked", ""
        else:
            await ProxyRelationService.decline(db, relation, operator_username, remark)
            log_desc = f"【被代理人】{operator_username} 表示与本单无关：{relation.remark}"
            notify_action, notify_reason = "declined", relation.remark or ""

        # 审计日志（与工单操作日志同表，参与人可见）
        try:
            await OperationLogService.log(
                db=db,
                task_id=task_id,
                op_type=OperationType.UPDATE,
                operator=operator_username,
                operator_name=current_user.get("name") if isinstance(current_user, dict) else None,
                description=log_desc,
            )
        except Exception as exc:
            logger_task.warning(f"写代理关系操作日志失败 relation_id={relation_id}: {exc}")

        await db.commit()
        await db.refresh(relation)

        # 通知代理人（失败不影响状态流转）
        try:
            user_map = await TicketService._get_user_map(None)
            agent_name = user_map.get(relation.agent_id) or relation.agent_username or relation.agent_id
            principal_name = user_map.get(relation.principal_id) or relation.principal_username or relation.principal_id
            await NotificationUtils.send_proxy_relation_notification(
                ticket_id=task_id,
                title=ticket.title or "",
                project_name=ticket.project_name or "",
                agent_name=agent_name,
                principal_name=principal_name,
                action=notify_action,
                reason=notify_reason,
                user_names=[relation.agent_id],
                token=current_user.get("token") if isinstance(current_user, dict) else None,
            )
        except Exception as exc:
            logger_task.warning(f"代提关系变更通知失败 relation_id={relation_id}: {exc}")

        # WS 事件驱动前端角标 / 横幅刷新（新增事件名，不改既有事件）
        try:
            from app.modules.tasks.api.ws import ws_broadcast_proxy_relation
            await ws_broadcast_proxy_relation(
                task_id=task_id,
                relation_id=relation.id,
                relation_status=relation.relation_status,
                principal_id=relation.principal_id,
                agent_id=relation.agent_id,
            )
        except Exception as exc:
            logger_task.warning(f"代理关系 WS 广播失败 relation_id={relation_id}: {exc}")

        roles = resolve_ticket_roles(ticket, current_user, relation)
        return _proxy_relation_response(relation, roles)
    except ProxyRelationError as e:
        await db.rollback()
        raise HTTPException(status_code=e.status_code, detail=e.message)
    except HTTPException:
        await db.rollback()
        raise
    except Exception as e:
        await db.rollback()
        logger_task.error(f"代理关系操作失败 task_id={task_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail="代理关系操作失败")


@router.get("/{task_id}/project-members", response_model=List[ProjectMemberResponse])
async def get_task_project_members(
    task_id: int,
    all: bool = Query(False, description="为 true 时在项目成员基础上追加返回全部在职用户（用于 @ 时按关键字过滤到项目外的人）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    """获取任务关联项目的成员列表 + 工单关键人（用于讨论区 @ 提及）。

    all=false：仅返回处理人/提单人/代提单人/项目对接人 + 项目成员（默认候选池）。
    all=true：在前者基础上再追加全部 active 在职用户（已去重），
             使讨论区输入 @关键字 时可过滤到项目外的人。
    """
    import logging
    logger = logging.getLogger(__name__)

    try:
        ticket = await TicketService.get_ticket_by_id(db, task_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="任务未找到")

        result = []
        seen = set()

        project_id = getattr(ticket, "project_id", None)

        # ── 1. 处理人 / 提单人 / 代提单人 / 项目对接人始终排在最前面 ──
        key_users = []
        assigned_to = getattr(ticket, "assigned_to", None)
        created_by = getattr(ticket, "created_by", None)
        if assigned_to:
            key_users.append((assigned_to, "处理人"))
        if created_by and created_by != assigned_to:
            key_users.append((created_by, "提单人"))

        # 代他人提单：被代理人一并置顶，角色标为「代提单人」（与提单人、处理人并列）
        try:
            proxy = await ProxyRelationService.get_task_relation(db, task_id)
        except Exception:
            logger.warning("读取代提关系失败，@ 列表不置顶代提单人: task_id=%s", task_id, exc_info=True)
            proxy = None
        if proxy:
            principal_key = (getattr(proxy, "principal_username", None) or "").strip() or (
                getattr(proxy, "principal_id", None) or ""
            ).strip()
            if principal_key and not any(same_identity(principal_key, existing) for existing, _ in key_users):
                key_users.append((principal_key, "代提单人"))

        # 项目对接人：有则置顶（与重派选人同一来源）；已是处理人/提单人/代提单人则不重复
        contact_id, _contact_name = _resolve_project_contact(ticket)
        if contact_id and not any(same_identity(contact_id, existing) for existing, _ in key_users):
            key_users.append((contact_id, "项目对接人"))

        if key_users:
            from app.core.db import SessionLocal
            from app.models.identity import UserDB
            sync_db = SessionLocal()
            try:
                for uid_or_username, role_label in key_users:
                    user = sync_db.query(UserDB).filter(
                        (UserDB.username == uid_or_username) | (UserDB.id == uid_or_username)
                    ).first()
                    if user:
                        uname = user.username or ""
                        if uname and uname not in seen:
                            seen.add(uname)
                            result.append(ProjectMemberResponse(
                                id=uname,
                                username=uname,
                                name=user.name or uname,
                                role_name=role_label,
                            ))
            finally:
                sync_db.close()

        # ── 2. 关键置顶人 + 项目成员 ──
        # 即使没有项目也能 @ 处理人、提单人、代提单人和项目对接人
        if project_id:
            members = db_manager.get_project_members(project_id, include_usp=False)
            for m in members:
                uname = (m.get("username") or "").strip()
                if not uname or uname in seen:
                    continue
                seen.add(uname)
                name = m.get("name")
                result.append(ProjectMemberResponse(
                    id=uname,
                    username=uname,
                    name=name if name else uname,
                    role_name=m.get("role_name"),
                ))

        # ── 3. all=true：追加全部 active 在职用户（去重），漏出项目外的人供 @ 过滤 ──
        if all:
            from app.core.db import SessionLocal
            from app.models.identity import UserDB
            sync_db = SessionLocal()
            try:
                all_users = sync_db.query(UserDB).filter(UserDB.status == "active").all()
                # 按姓名、用户名排序，保证姓名相近的排在一起
                def _sort_key(u):
                    return (u.name or u.username or "").lower()
                all_users.sort(key=_sort_key)
                for u in all_users:
                    uname = (u.username or "").strip()
                    if not uname or uname in seen:
                        continue
                    seen.add(uname)
                    result.append(ProjectMemberResponse(
                        id=uname,
                        username=uname,
                        name=u.name or uname,
                        role_name=None,
                    ))
            finally:
                sync_db.close()

        # 即使没有项目也能 @ 处理人
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取项目成员失败: task_id={task_id}, error={str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取项目成员失败: {str(e)}")


class UspVersionUpdate(BaseModel):
    """USP 产品版本关联（ORS-1332）：快速提单时选了「版本待定」的工单，后续确认后补。"""
    usp_version: Optional[Dict[str, Any]] = Field(
        None, description="版本 {id, semver}；为空且 pending=true 表示改回待定")
    pending: bool = Field(False, description="true=版本待定（清除已关联版本）")


class AiParticipationModeUpdate(BaseModel):
    """工单级 U老师 主动回复开关：active=主动介入 / manual=仅显式 @U老师。"""
    mode: str = Field(..., pattern="^(active|manual)$", description="active 或 manual")


@router.patch("/{task_id}/ai-participation-mode", summary="更新 U老师 主动回复模式")
async def update_task_ai_participation_mode(
    task_id: int,
    body: AiParticipationModeUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """切换本工单 U老师 是否主动加入讨论。

    manual 时主动介入 Worker 只记录水位线、不主动回复（用户显式 @U老师 不受影响）；
    active 时恢复 ai_summary 更新后的主动判断。权限与工单更新一致：相关人或管理员。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")
    can_operate = has_permission_code(current_user, "backend:tasks:operate")
    roles = await get_ticket_roles(db, ticket, current_user)
    if not can_operate and not (roles and roles.is_related):
        raise HTTPException(status_code=403, detail="无权限修改此工单的 AI 参与模式")

    meta = await _locked_metadata(db, ticket)
    if body.mode == "manual":
        meta["ai_participation_mode"] = "manual"
    else:
        meta.pop("ai_participation_mode", None)  # 缺省即 active
    ticket.metadata_info = meta
    await db.commit()
    await db.refresh(ticket)
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass
    logger.info(
        f"[ai_participation] task={task_id} mode={body.mode} operator={actor_username(current_user)}")
    return {"code": 0, "data": {
        "task_id": task_id,
        "ai_participation_mode": body.mode,
    }}


@router.patch("/{task_id}/usp-version", summary="关联/更新 USP 产品版本")
async def update_task_usp_version(
    task_id: int,
    body: UspVersionUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """USP 产品工单版本关联：版本待定 → 已确定，或改回待定。

    权限与工单更新一致：创建者/处理人/被代理人等「与工单相关」的人，或
    backend:tasks:operate 管理员。只改 metadata_info，不影响状态/派单。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")
    can_operate = has_permission_code(current_user, "backend:tasks:operate")
    roles = await get_ticket_roles(db, ticket, current_user)
    if not can_operate and not (roles and roles.is_related):
        raise HTTPException(status_code=403, detail="无权限关联此工单的版本")

    meta = await _locked_metadata(db, ticket)
    if body.pending or not body.usp_version:
        meta.pop("usp_version", None)
        meta["usp_version_pending"] = True
        _tt = getattr(ticket.task_type, "value", ticket.task_type)
        if str(_tt) == "bug":
            meta["version"] = "待定"
    else:
        vid = str(body.usp_version.get("id") or "").strip()
        semver = str(body.usp_version.get("semver") or "").strip()
        if not vid or not semver:
            raise HTTPException(status_code=400, detail="版本格式不正确")
        meta["usp_version"] = {"id": vid, "semver": semver}
        meta.pop("usp_version_pending", None)
        # bug 单的既有 version 字段同步，详情/检索口径一致
        _tt = getattr(ticket.task_type, "value", ticket.task_type)
        if str(_tt) == "bug":
            meta["version"] = semver
    ticket.metadata_info = meta
    await db.commit()
    await db.refresh(ticket)
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass
    logger.info(
        f"[usp_version] task={task_id} 版本关联更新: "
        f"usp_version={meta.get('usp_version')} pending={bool(meta.get('usp_version_pending'))}")
    return {"code": 0, "data": {
        "task_id": task_id,
        "usp_version": meta.get("usp_version"),
        "usp_version_pending": bool(meta.get("usp_version_pending")),
    }}


@router.put("/{task_id}")
async def update_task(
    task_id: int,
    ticket_update: TicketUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    # 草稿只能由「保存草稿」创建、由 submit-draft 正式提交；禁止通过通用更新接口
    # 把其他状态改成 DRAFT，或把草稿直接改成别的状态绕过校验/派单通知。
    if ticket_update.status == TicketStatus.DRAFT:
        raise HTTPException(status_code=400, detail="草稿状态只能通过保存草稿创建")
    if ticket.status == TicketStatus.DRAFT and ticket_update.status:
        raise HTTPException(status_code=400, detail="草稿请通过提交草稿接口正式提交")

    username = actor_username(current_user)
    user_name = (current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", username))

    # 拥有 backend:tasks:operate 权限的用户跳过身份与状态流转校验
    can_operate = has_permission_code(current_user, "backend:tasks:operate")
    # 统一角色解析（含被代理人）：见 app/core/ticket_roles.py
    roles = await get_ticket_roles(db, ticket, current_user)
    if not can_operate:
        if not roles.is_related:
            raise HTTPException(status_code=403, detail="无权限更新此任务")
        if ticket.status == TicketStatus.CLOSED:
            raise HTTPException(status_code=400, detail="已关闭的任务不能更新")
        if ticket_update.status:
            if ticket.status == TicketStatus.NEW and not roles.is_creator:
                raise HTTPException(status_code=400, detail="只允许创建者开始任务！")
            if ticket.status in [TicketStatus.PENDING, TicketStatus.IN_PROGRESS, TicketStatus.PENDING_REQUESTED] and not roles.is_assignee:
                raise HTTPException(status_code=400, detail="只允许处理人更新任务！")
            # 关单（resolved →）：决策 6 —— 由 created_by（代理人）+ 已确认被代理人 + 管理员判定，
            # customer 收敛为纯展示「联系人」，不再参与权限（修掉「新单 customer 为空导致非 admin 关不掉单」）
            if ticket.status == TicketStatus.RESOLVED and not roles.can_close:
                raise HTTPException(status_code=400, detail="只允许发起人或被代理人确认已解决任务！")

    # ── 项目/类型变更到 USP 需求单或 Bug 单：同样仅限 USP 研发人员 ──
    _target_type = ticket_update.ticket_type if ticket_update.ticket_type is not None else ticket.task_type
    _target_project_name = ticket_update.project_name if ticket_update.project_name is not None else ticket.project_name
    _target_project_id = ticket_update.project_id if ticket_update.project_id is not None else ticket.project_id
    _usp_context_changed = any((
        ticket_update.ticket_type is not None and ticket_update.ticket_type != ticket.task_type,
        ticket_update.project_name is not None and ticket_update.project_name != ticket.project_name,
        ticket_update.project_id is not None and ticket_update.project_id != ticket.project_id,
    ))
    if (_usp_context_changed
            and is_usp_requirement_or_bug_ticket(_target_project_name, _target_project_id, _target_type)
            and not await can_submit_usp_ticket(db, current_user)):
        raise HTTPException(status_code=403, detail=_USP_PARTICIPANT_REQUIRED)

    # ── ticket_type 变更校验：仅限指定转换路径 + 独立权限码 ──
    # 防止任意改 ticket_type 绕过步骤初始化/流程。
    if ticket_update.ticket_type is not None and ticket_update.ticket_type != ticket.task_type:
        _new_tt = ticket_update.ticket_type
        _old_tt = ticket.task_type
        # 1. BUG → FIX
        if _old_tt == TicketType.BUG and _new_tt == TicketType.FIX:
            if not has_permission_code(current_user, "backend:tasks:convert-bug-fix"):
                raise HTTPException(403, detail="无权限执行 BUG 转基线缺陷操作")
        # 2. FEATURE → REQUIREMENT
        elif _old_tt == TicketType.FEATURE and _new_tt == TicketType.REQUIREMENT:
            if not has_permission_code(current_user, "backend:tasks:convert-feature-requirement"):
                raise HTTPException(403, detail="无权限执行功能需求转需求单操作")
        # 其他转换路径一律禁止（避免未设计的跨类型流程）
        else:
            raise HTTPException(
                400,
                detail=f"不支持的工单类型转换：{_old_tt.value} → {_new_tt.value}",
            )

    try:
        token = current_user.get('token')
        from_assignee = (getattr(ticket, "assigned_to", None) or "").strip()
        # 转派与状态写入共用锁内快照，避免再次读取详情时提交阅读计数、提前释放锁。
        locked = None
        if (ticket.source != "learning_review"
                and {"assigned_to", "status", "ticket_type"} & ticket_update.model_fields_set):
            await _lock_transition(db, ticket, current_user, roles)
            locked = ticket
        result = await TicketService.update_ticket(
            db, task_id, ticket_update, token=token, operator_id=username, locked_ticket=locked,
        )
        # ── WS 实时广播：工单字段更新（标题/描述/处理人等）──
        try:
            t = result.get("ticket")
            if t:
                await ws_broadcast_task_updated(task_id, t)
        except Exception:
            pass

        if result["ticket"] is None:
            raise HTTPException(status_code=404, detail="任务未找到")

        # ── 记录操作日志 ──
        token = current_user.get('token') or ''
        _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
        # 1. 状态变更日志 + 系统评论
        if ticket_update.status:
            new_status = ticket_update.status.value if hasattr(ticket_update.status, 'value') else str(ticket_update.status)
            old_status = ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)
            await OperationLogService.log(
                db=db,
                task_id=task_id,
                op_type=OperationType.STATUS_CHANGE,
                operator=username,
                operator_name=user_name,
                to_status=new_status,
                detail={"from": old_status, "to": new_status},
                description=f"{_role}{user_name} 将工单状态变更为「{new_status}」" if _role else f"{user_name} 将工单状态变更为「{new_status}」",
            )
            await _add_system_comment(
                db, task_id,
                f"{user_name} 将工单状态变更为「{STATUS_LABEL.get(new_status, new_status)}」",
                username, token,
            )
        
        # 2. 其他操作日志（根据 operation_type 或字段变更推断）
        op_type_str = ticket_update.operation_type
        changed_fields = []
        update_data = ticket_update.model_dump(
            exclude={'operation_type', 'reassign_kind', 'reassign_reason'},
            exclude_unset=True,
        )
        for key, value in update_data.items():
            if value is not None and key != 'status':
                changed_fields.append(key)
        
        if op_type_str == 'escalate':
            # 升级上报：escalate_count +1，协商回合清零，且升级后不再受回合上限限制
            # （处理人可一锤定音直接设置节点时间；双方仍可继续协商但不卡回合）
            prev_count = int(getattr(ticket, 'escalate_count', 0) or 0)
            ticket.escalate_count = prev_count + 1
            ticket.step_negotiation_round = 0
            ticket.curr_step_agreed = False
            # 节点结束时间对齐当前工单截止时间（升级时以工单 deadline 为准）
            ticket.curr_step_endtime = ticket.deadline_at
            # 回合归属：记录升级操作方侧标识 → 轮到另一方响应
            # （提单人升级 → step_last_updated_by='creator'，轮到处理人一锤定音）
            esc_side = _actor_side(ticket, current_user, username)
            if esc_side:
                ticket.step_last_updated_by = esc_side
                ticket.step_last_updated_at = func.now()
            await OperationLogService.log(
                db=db, task_id=task_id, op_type=OperationType.ESCALATE,
                operator=username, operator_name=user_name,
                detail={
                    "escalate_count": prev_count + 1,
                    "round_reset": 0,
                    "actor_side": esc_side,
                    "curr_step_endtime": ticket.curr_step_endtime.isoformat() if ticket.curr_step_endtime else None,
                },
                description=f"{_role}{user_name} 升级了工单（第{prev_count + 1}次），协商不再受回合上限限制" if _role else f"{user_name} 升级了工单（第{prev_count + 1}次），协商不再受回合上限限制",
            )
            await _add_system_comment(db, task_id, f"{user_name} 升级了工单（第{prev_count + 1}次），协商不再受回合上限限制", username, token)
        elif op_type_str == 'return':
            # 退回工单：状态回到 NEW（待启动），清空当前步骤字段，
            # 让创建人收到退回工单后看到「启动工单」按钮而非「当前阶段完成」
            ticket.status = TicketStatus.NEW
            ticket.curr_step_id = None
            ticket.curr_step_name = None
            ticket.curr_step_endtime = None
            ticket.step_last_updated_by = None
            ticket.step_last_updated_at = None
            ticket.step_negotiation_round = 0
            ticket.step_phase_round = 0
            ticket.curr_step_agreed = False
            await OperationLogService.log(
                db=db, task_id=task_id, op_type=OperationType.RETURN,
                operator=username, operator_name=user_name,
                description=f"{_role}{user_name} 退回了工单" if _role else f"{user_name} 退回了工单",
            )
            await _add_system_comment(db, task_id, f"{user_name} 退回了工单", username, token)
        elif op_type_str == 'reassign':
            new_assignee = update_data.get('assigned_to', '')
            user_map = await TicketService._get_user_map(token)
            new_assignee_name = user_map.get(new_assignee, new_assignee)
            kind = (getattr(ticket_update, "reassign_kind", None) or "").strip()
            if kind not in ("misassign", "stage", "other"):
                kind = ""
            reason = (getattr(ticket_update, "reassign_reason", None) or "").strip()
            detail = {
                "new_assignee": new_assignee,
                "from_assignee": from_assignee,
            }
            if kind:
                detail["kind"] = kind
            if reason:
                detail["reason"] = reason
            # 不在 description 里再拼（派错了/阶段转派）——工单动态页已经按 detail.kind
            # 渲染了类型徽章，拼进来是同一件事说两遍。
            desc = f"{_role}{user_name} 将工单重新指派给 {new_assignee_name}" if _role else f"{user_name} 将工单重新指派给 {new_assignee_name}"
            await OperationLogService.log(
                db=db, task_id=task_id, op_type=OperationType.REASSIGN,
                operator=username, operator_name=user_name,
                detail=detail,
                description=desc,
            )
            await _add_system_comment(db, task_id, f"{user_name} 将工单重新指派给 {new_assignee_name}", username, token)
            # 工单转派提醒：通知创建人 + 新被指派人
            _op_keys = set(identity_keys(username)) | {None}
            reassign_notify_users = [u for u in {ticket.created_by, new_assignee} if u not in _op_keys]
            await NotificationUtils.send_ticket_reassign_notification(
                ticket_id=task_id,
                title=ticket.title or '',
                project_name=ticket.project_name or '',
                operator=user_name,
                new_assignee=new_assignee_name,
                deadline_at=ticket.deadline_at,
                user_names=reassign_notify_users,
                token=token,
            )
            # 知识补充工单：转派后把知识点上的接单人快照对齐（知识库列表直接展示这个字段）
            await _sync_kb_supplement_assignee(db, ticket, new_assignee, new_assignee_name)
        elif changed_fields:
            # 普通字段更新
            field_labels = {
                'title': '标题', 'description': '描述', 'priority': '优先级',
                'ticket_type': '类型', 'customer': '客户', 'team': '团队',
                'project_name': '项目名称', 'project_id': '项目ID',
            }
            label_list = [field_labels.get(f, f) for f in changed_fields]
            await OperationLogService.log(
                db=db, task_id=task_id, op_type=OperationType.UPDATE,
                operator=username, operator_name=user_name,
                detail={"fields": changed_fields},
                description=f"{_role}{user_name} 修改了工单的「{'、'.join(label_list)}」" if _role else f"{user_name} 修改了工单的「{'、'.join(label_list)}」",
            )

        # _add_system_comment 的 commit 会使 result["ticket"] 的 comments 关系过期，
        # 需重新查询以避免 FastAPI 序列化时触发异步外的懒加载（MissingGreenlet）
        result["ticket"] = await _reload_ticket_with_comments(db, task_id)
        return result
    except HTTPException:
        raise
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=f"参数值错误: {str(ve)}")
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Error updating task {task_id}: {str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"更新任务失败: {str(e)}")


_DRAFT_PRIORITY_MAP = {
    "低": TaskPriority.LOW, "中": TaskPriority.MEDIUM,
    "高": TaskPriority.HIGH, "紧急": TaskPriority.URGENT,
    "low": TaskPriority.LOW, "medium": TaskPriority.MEDIUM,
    "high": TaskPriority.HIGH, "urgent": TaskPriority.URGENT,
}

_DRAFT_META_FIELDS = (
    "steps_to_reproduce", "expected_result", "actual_result",
    "severity", "frequency", "special_notes", "version",
)


class TicketDraftUpdate(BaseModel):
    """快速提单草稿编辑：只允许改提单字段，不允许改状态。"""
    type: Optional[str] = None
    priority: Optional[str] = None
    title: Optional[str] = None
    description: Optional[str] = None
    assigned_to: Optional[str] = None
    participants: Optional[List[str]] = None
    usp_version: Optional[Dict[str, Any]] = None
    usp_version_pending: Optional[bool] = None
    steps_to_reproduce: Optional[str] = None
    expected_result: Optional[str] = None
    actual_result: Optional[str] = None
    severity: Optional[str] = None
    frequency: Optional[str] = None
    special_notes: Optional[str] = None
    version: Optional[str] = None
    expected_delivery_date: Optional[str] = None


async def _load_own_draft(db: AsyncSession, task_id: int, current_user: Dict[str, Any]):
    """草稿编辑/提交的公共校验：必须是 DRAFT，且只有创建人或 operate 可操作。"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")
    # 等锁期间可能已提交或被接单，校验和后续编辑必须使用同一份锁内快照。
    await db.refresh(ticket, with_for_update=True)
    if ticket.status != TicketStatus.DRAFT:
        raise HTTPException(status_code=400, detail="仅草稿可执行此操作")
    if not (user_matches(current_user, ticket.created_by)
            or has_permission_code(current_user, "backend:tasks:operate")):
        raise HTTPException(status_code=403, detail="仅草稿创建人可操作")
    return ticket


@router.put("/{task_id}/draft")
async def update_ticket_draft(
    task_id: int,
    body: TicketDraftUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """编辑快速提单草稿（仅 DRAFT 状态，不改状态/不触发派单）。"""
    ticket = await _load_own_draft(db, task_id, current_user)
    meta = dict(ticket.metadata_info or {})
    _final_type = body.type if body.type in ("bug", "feature", "fix", "requirement") else ticket.task_type

    if is_usp_requirement_or_bug_ticket(ticket.project_name, ticket.project_id, _final_type):
        if not await can_submit_usp_ticket(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_PARTICIPANT_REQUIRED)
    else:
        _incoming_ver = body.usp_version if body.usp_version is not None else meta.get("usp_version")
        _incoming_concrete = (
            body.usp_version_pending is not True
            and _has_concrete_usp_version(_incoming_ver)
        )
        specific_version = _incoming_concrete and is_usp_product_project(ticket.project_name, ticket.project_id)
        if specific_version and not await can_submit_usp_baseline(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_VERSION_REQUIRED)

    if body.title is not None and body.title.strip():
        ticket.title = body.title.strip()[:200]
    if body.description is not None:
        ticket.description = body.description
    if body.type in ("bug", "feature", "fix", "requirement"):
        ticket.task_type = TaskType(body.type)
    if body.priority:
        ticket.priority = _DRAFT_PRIORITY_MAP.get(body.priority.strip(), ticket.priority)

    for field in _DRAFT_META_FIELDS:
        value = getattr(body, field)
        if value is not None:
            meta[field] = value

    # 类型切换（bug/fix ↔ feature/requirement）后清掉另一类型的残留字段，
    # 与 AI confirm_submit 的清理口径一致，避免换类型后旧字段混入新单
    if ticket.task_type in (TaskType.FEATURE, TaskType.REQUIREMENT):
        for _k in ("steps_to_reproduce", "expected_result", "actual_result",
                   "severity", "frequency", "version", "fault_code",
                   "location", "robot_type"):
            meta.pop(_k, None)
    elif ticket.task_type in (TaskType.BUG, TaskType.FIX):
        for _k in ("scenario", "expected_effect", "source",
                   "support_type", "preferred_response"):
            meta.pop(_k, None)

    # 期望交付日期（需求单）：空串=清空；YYYY-MM-DD/ISO 均可
    if body.expected_delivery_date is not None:
        raw_date = body.expected_delivery_date.strip()
        if not raw_date:
            ticket.expected_delivery_date = None
        else:
            try:
                _dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
            except ValueError:
                raise HTTPException(status_code=400, detail="期望交付日期格式错误")
            ticket.expected_delivery_date = convert_to_shanghai_time(_dt)

    # USP 版本互斥：待定 ↔ 具体版本
    _bug_like = (ticket.task_type in (TaskType.BUG, TaskType.FIX))
    if body.usp_version_pending is True:
        meta.pop("usp_version", None)
        meta["usp_version_pending"] = True
        if _bug_like:
            meta["version"] = "待定"
    elif body.usp_version is not None:
        vid = str((body.usp_version or {}).get("id") or "").strip()
        semver = str((body.usp_version or {}).get("semver") or "").strip()
        if vid and semver and re.fullmatch(r"v?\d+(?:\.\d+){1,2}", semver):
            meta["usp_version"] = {"id": vid, "semver": semver}
            meta.pop("usp_version_pending", None)
            if _bug_like:
                meta["version"] = semver

    # 需求单目标处理人只存 metadata，草稿本身不 assigned_to（避免进对方待办）
    if body.assigned_to is not None:
        raw = body.assigned_to.strip()
        if raw:
            meta["draft_assigned_to"] = to_user_id(raw) or raw
        else:
            meta.pop("draft_assigned_to", None)
    ticket.assigned_to = None

    # 参与人：草稿编辑是「整组替换」，不能沿用评论写入的追加语义
    if body.participants is not None:
        await db.execute(delete(TaskParticipant).where(TaskParticipant.task_id == task_id))
        seen = set()
        for raw in body.participants:
            uname = str(raw or "").strip()
            if uname and uname not in seen:
                seen.add(uname)
                db.add(TaskParticipant(task_id=task_id, username=uname))

    # 历史草稿兜底：USP产品 + 版本元数据但缺 quick_intake → 补标记，保证仍走专属详情
    if (ticket.project_name == "USP产品"
            and (meta.get("usp_version") or meta.get("usp_version_pending"))):
        meta.setdefault("quick_intake", True)
    ticket.metadata_info = meta
    ticket.updated_at = func.now()
    await db.commit()
    await db.refresh(ticket)
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass
    return {"code": 0}


@router.post("/{task_id}/submit-draft")
async def submit_ticket_draft(
    task_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """草稿正式提交：DRAFT → NEW（无指派人走自动派单）/ IN_PROGRESS（已指派）。"""
    ticket = await _load_own_draft(db, task_id, current_user)
    meta = dict(ticket.metadata_info or {})
    if is_usp_requirement_or_bug_ticket(ticket.project_name, ticket.project_id, ticket.task_type):
        if not await can_submit_usp_ticket(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_PARTICIPANT_REQUIRED)
    else:
        _usp_ver = meta.get("usp_version")
        specific_version = (is_usp_product_project(ticket.project_name, ticket.project_id)
                            and _has_concrete_usp_version(_usp_ver))
        if specific_version and not await can_submit_usp_baseline(db, current_user):
            raise HTTPException(status_code=403, detail=_USP_VERSION_REQUIRED)

    if ticket.task_type in (TaskType.BUG, TaskType.FIX):
        # BUG 和 FIX 共享 bug 专属字段（复现步骤/预期/实际）
        missing = [k for k in ("steps_to_reproduce", "expected_result", "actual_result")
                   if not str(meta.get(k) or "").strip()]
        if missing:
            raise HTTPException(status_code=400, detail="请先填写复现步骤、预期结果和实际结果")
    elif ticket.task_type in (TaskType.FEATURE, TaskType.REQUIREMENT):
        if not str(ticket.description or "").strip():
            raise HTTPException(status_code=400, detail="请先填写需求具体描述")
        if not str(meta.get("draft_assigned_to") or "").strip():
            raise HTTPException(status_code=400, detail="请先选择需求指派给谁")

    assignee = str(meta.pop("draft_assigned_to", "") or "").strip()
    # 与 AI 直提/转派口径一致：只写 assigned_to，状态保持 NEW（待处理），
    # 由处理人「首次响应」后才进入 IN_PROGRESS；Assigner Worker 只扫无指派人的 NEW，
    # 所以已指派的 NEW 不会被自动改派。
    if assignee:
        ticket.assigned_to = to_user_id(assignee) or assignee
    else:
        ticket.assigned_to = None
    ticket.status = TicketStatus.NEW
    # 历史草稿兜底：USP产品 + 版本元数据但缺 quick_intake → 补标记，提交后仍走专属详情
    if (ticket.project_name == "USP产品"
            and (meta.get("usp_version") or meta.get("usp_version_pending"))):
        meta.setdefault("quick_intake", True)
    ticket.metadata_info = meta
    ticket.updated_at = func.now()
    # 草稿转正式提交：项目工单补默认相关参与人（草稿阶段不挂，避免草稿进「与我相关」）
    from app.modules.tasks.participant_defaults import project_default_participants
    _new_participants: List[str] = []
    for participant_username in project_default_participants(ticket.project_id, ticket.project_name, ticket.task_type, ticket.title):
        exists = (await db.execute(
            select(TaskParticipant.id).where(
                TaskParticipant.task_id == task_id,
                TaskParticipant.username == participant_username,
            )
        )).first()
        if not exists:
            db.add(TaskParticipant(task_id=task_id, username=participant_username))
            _new_participants.append(participant_username)

    # ── 草稿转正式提交：USP 默认业务角色参与人（REQUIREMENT / FIX 工单）──
    _tt_str = str(getattr(ticket.task_type, "value", ticket.task_type) or "").strip().lower()
    if _tt_str in ("requirement", "fix"):
        from app.modules.tasks.usp_participant_sync import fetch_default_participants_standalone
        _usp_vid = None
        _uv = meta.get("usp_version")
        if isinstance(_uv, dict):
            _usp_vid = _uv.get("id") or _uv.get("semver")
        elif isinstance(_uv, str):
            _usp_vid = _uv
        try:
            _defaults = await run_in_threadpool(fetch_default_participants_standalone, _tt_str, _usp_vid)
            _set_by = actor_username(current_user) or "system"
            for _role, _usernames in _defaults.items():
                for _uname in _usernames:
                    db.add(TaskParticipantRole(task_id=task_id, username=_uname, role=_role, set_by=_set_by))
                    _new_participants.append(_uname)
            if any(_defaults.values()):
                logger.info(
                    "submit-draft: 工单 %s (type=%s) 预填 USP 默认参与人：%s",
                    task_id, _tt_str, {r: len(v) for r, v in _defaults.items() if v},
                )
        except Exception:
            logger.exception("submit-draft: 拉取 USP 默认参与人失败，已忽略")

    await db.commit()
    await db.refresh(ticket)

    username = actor_username(current_user)
    user_name = current_user.get("name", username) if isinstance(current_user, dict) else username
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""

    # 草稿转正式提交时新挂上的默认参与人发送参与人通知
    if _new_participants:
        try:
            await NotificationUtils.send_participant_notification(
                ticket_id=ticket.id, title=ticket.title or "",
                operator_name=user_name, user_names=list(set(_new_participants)),
                token=token or None,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"草稿提交参与人通知发送失败 ticket_id={ticket.id}: {e}")

    if ticket.assigned_to:
        try:
            await NotificationUtils.send_ticket_create_notification(
                ticket_id=ticket.id, title=ticket.title or "",
                project_name=ticket.project_name or "", operator=user_name,
                deadline_at=ticket.deadline_at, user_names=[ticket.assigned_to],
                token=token or None,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"草稿提交通知发送失败 ticket_id={ticket.id}: {e}")
    else:
        try:
            from app.modules.tasks.services.ticket_service import _publish_new_ticket_to_assigner
            await _publish_new_ticket_to_assigner(ticket.id)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"草稿提交发布派单失败 ticket_id={ticket.id}: {e}")

    try:
        await OperationLogService.log(
            db=db, task_id=task_id, op_type=OperationType.STATUS_CHANGE,
            operator=username, operator_name=user_name,
            to_status=ticket.status.value,
            detail={"from": "draft", "to": ticket.status.value},
            description=f"{user_name} 提交草稿，工单状态变更为「{STATUS_LABEL[ticket.status.value]}」",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"草稿提交日志写入失败 ticket_id={ticket.id}: {e}")

    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass
    return {"code": 0, "data": {"id": ticket.id, "status": ticket.status.value}}


@router.delete("/{task_id}")
async def delete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    can_hard_delete = has_permission_code(current_user, "backend:tasks:delete")

    if not can_hard_delete:
        roles = await get_ticket_roles(db, ticket, current_user)
        if not (roles.is_assignee or roles.is_creator):
            raise HTTPException(status_code=403, detail="无权限更新此任务")

    try:
        success = await TicketService.delete_ticket(db, task_id, can_hard_delete)
        if not success:
            raise HTTPException(status_code=404, detail="任务未找到")
        return {"message": "任务删除成功"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除任务失败: {str(e)}")


@router.post("/{task_id}/comments", response_model=TicketCommentResponse)
async def add_comment(
    task_id: int,
    comment_data: TicketCommentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        username = current_user.get('username') if current_user else "system"
        operator = current_user.get('name') or username
        comment = await TicketService.add_comment(db, task_id, comment_data, username, comment_attachment_map, token=current_user.get("token"))
        if not comment:
            raise HTTPException(status_code=404, detail="任务未找到")

        # ORS-1035：本条评论里的图片，等 VLM 描述就绪后写回 attachments JSON
        # （就绪的直接写；未就绪的挂后台等待 60s，不阻塞评论响应）
        _comment_img_paths = [
            _attachment_object_path(a) for a in (getattr(comment, 'attachments', None) or [])
        ]
        _comment_img_paths = [p for p in _comment_img_paths if p and _is_image_filename(p)]
        if _comment_img_paths:
            _schedule_comment_desc_writeback(task_id, comment.id, _comment_img_paths)

        from sqlalchemy import update
        from app.modules.tasks.models.ticket import Ticket
        from sqlalchemy.sql import func

        await db.execute(
            update(Ticket)
            .where(Ticket.id == task_id)
            .values(updated_at=func.now())
        )

        # ── 写入参与人（幂等 upsert） ──
        # 评论/附件是参与工单的核心行为，成功后把当前用户记入 task_participants。
        # 同事务：评论失败则参与人不写入，原子性保证。
        # ON DUPLICATE KEY UPDATE 刷新 last_active_at，重复评论只更新时间不产生脏数据。
        participant_stmt = mysql_insert(TaskParticipant).values(
            task_id=task_id, username=username,
        ).on_duplicate_key_update(last_active_at=func.now())
        await db.execute(participant_stmt)

        await db.commit()

        # 内部评论不进入公开操作日志、提及通知或工单房间。
        if not comment.is_public:
            return comment

        # ── 记录评论操作日志 ──
        # 区分三种场景：仅附件 / 附件+文字 / 仅文字（含空内容兜底）
        # 附件类型按扩展名识别：图片/视频/音频/压缩包/文档；多类型混合用"附件"
        content_text = (comment_data.content or '').strip()
        content_summary = content_text[:100] + ('...' if len(content_text) > 100 else '')
        cat_label = _get_attachment_label(getattr(comment, 'attachments', None))

        if cat_label and not content_text:
            action_text = f"添加了{cat_label}"
        elif cat_label and content_text:
            action_text = f"添加了{cat_label}并附带评论 {content_summary}"
        else:
            action_text = f"添加了评论：{content_summary}"

        # 获取工单信息用于角色判断
        _ticket = await TicketService.get_ticket_by_id(db, task_id)
        _role = get_role_prefix(getattr(_ticket, 'created_by', None), getattr(_ticket, 'assigned_to', None), username) if _ticket else ""
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.COMMENT,
            detail={"comment_id": comment.id},
            operator=username,
            operator_name=operator,
            description=f"{_role}{operator} {action_text}" if _role else f"{operator} {action_text}",
        )

        # ── @mention 通知：检测评论中的 @用户名，排除 @U老师 ──
        _maybe_notify_mentions(
            task_id=task_id, content=comment_data.content,
            operator=operator, token=current_user.get("token"),
        )

        # ── WS 实时广播：评论创建（失败不影响主流程）──
        try:
            await ws_broadcast_comment("comment.created", task_id, comment)
        except Exception:
            pass

        return comment
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"添加评论失败: {str(e)}")


def _maybe_notify_mentions(
    task_id: int, content: str, operator: str, token: Optional[str] = None,
):
    """检测评论中 @ 的用户名（排除 AI），发送通知"""
    import re
    import logging

    ai_names = {"U老师", "小U", "AI助手"}
    mentioned = set()
    # 排除 "@#编号" 工单引用（@# 后跟的纯数字是工单号，不是用户名），
    # 避免把工单引用误判成对数字用户名发通知。
    for m in re.finditer(r"@(?!\d)([\w一-鿿]+)", content):
        name = m.group(1)
        if name not in ai_names:
            mentioned.add(name)
    if not mentioned:
        return

    # 查本地 users 表解析 username
    from app.core.db import SessionLocal
    from app.models.identity import UserDB
    from app.models.task import Task  # 同步 ORM 模型（非异步 session）

    db = SessionLocal()
    try:
        ticket = db.query(Task).filter(Task.id == task_id).first()
        if not ticket:
            return
        ticket_title = ticket.title or ""
        ticket_project = ticket.project_name or ""

        # 按 @内容 匹配用户 → 先按 name 查，再按 username 查
        notified_usernames = []
        for mentioned_name in mentioned:
            # 先按中文名匹配
            user = db.query(UserDB).filter(UserDB.name == mentioned_name).first()
            if not user:
                # 回退按 username 匹配（前端可能插入的是 @username）
                user = db.query(UserDB).filter(UserDB.username == mentioned_name).first()
            if user:
                if user.username not in notified_usernames:
                    notified_usernames.append(user.username)

        if not notified_usernames:
            return

        logger = logging.getLogger(__name__)
        logger.info(
            f"@mention 通知: task_id={task_id}, operator={operator}, "
            f"mentioned={list(mentioned)}, notified={notified_usernames}"
        )

        import asyncio

        async def _notify():
            try:
                # 取工单真实状态的中文名
                status_text_map = {
                    "new": "待处理", "in_progress": "处理中", "pending_requested": "暂停请求中",
                    "pending": "已挂起", "resolved": "已解决", "closed": "已关闭", "canceled": "已取消",
                }
                raw_status = (ticket.status.value if hasattr(ticket.status, 'value')
                              else str(ticket.status or "")).lower()
                status_text = status_text_map.get(raw_status, raw_status)

                # 截止时间统一走 _format_shanghai：DB 的 deadline_at 是 naive UTC，
                # 直接 strftime 会把 UTC 当本地时间展示，比真实截止时间早 8 小时
                deadline_str = _format_shanghai(
                    ticket.deadline_at or (datetime.now(timezone.utc) + timedelta(days=7))
                )
                payload = NotificationUtils.instantiate_template(
                    NotificationUtils.MENTION_TICKET,
                    ticket_title[:20] or f"工单#{task_id}",
                    (ticket_project or "未关联项目")[:20],
                    status_text,
                    f"{operator} 在工单中@了您",
                    deadline_str,
                    user_names=notified_usernames,
                    url=NotificationUtils.TICKET_HOST + f"/{task_id}",
                )
                await NotificationUtils.send_notification(payload, token)
            except Exception as e:
                import logging
                _logger = logging.getLogger(__name__)
                _logger.error(f"@mention 通知发送异常: {e}")

        asyncio.create_task(_notify())
    finally:
        db.close()


@router.get("/{task_id}/comments", response_model=List[TicketCommentResponse])
async def get_task_comments(
    request: Request,
    task_id: int,
    db: AsyncSession = Depends(get_db)
):
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    auth_header = request.headers.get("Authorization")
    token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None

    comments = await TicketService.get_comments(db, task_id, token)
    return comments


class CommentReadReport(BaseModel):
    """已读上报表单（WS 不可用时的 REST 兜底通道）。

    ``comment_ids`` 为本轮实际读到的评论 id 列表，``last_read_comment_id`` 为游标。
    长度上限与服务端清洗上限一致（MAX_COMMENT_IDS_PER_REQUEST）。
    """
    comment_ids: List[int] = Field(default_factory=list, max_length=500)
    last_read_comment_id: Optional[int] = None


class CommentReadRecordItem(BaseModel):
    username: str
    name: Optional[str] = None
    avatar_resource_id: Optional[int] = None
    read_at: Optional[str] = None


@router.post("/{task_id}/comments/read")
async def report_comments_read(
    task_id: int,
    payload: CommentReadReport,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """已读上报的 REST 兜底通道。

    前端在 WS 未连接（尚未建连 / 断线重连中 / 降级）时改走本接口，避免
    「已读帧被静默丢弃后再也不重试」导致的名单漏报。写库成功后同样广播
    read_receipt，房间内在线成员实时可见。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    user_name = current_user.get('name') or username
    avatar_resource_id = current_user.get('avatar_resource_id')

    # 同步 ORM 走线程池，避免阻塞事件循环（report_read 内部自带独立会话）
    result = await run_in_threadpool(
        report_read,
        task_id,
        username,
        payload.comment_ids,
        user_name,
        avatar_resource_id,
        payload.last_read_comment_id,
    )

    try:
        await ws_broadcast_read_receipt(
            task_id,
            username,
            result["records"],
            result["comment_ids"],
            result["last_read_comment_id"],
        )
    except Exception as e:  # noqa: BLE001
        logger_task.warning(f"已读回执广播失败（已读已落库）task_id={task_id}: {e}")

    return {
        "ok": True,
        "comment_ids": result["comment_ids"],
        "last_read_comment_id": result["last_read_comment_id"],
        "records": result["records"],
    }


@router.get("/{task_id}/comments/{comment_id}/read", response_model=List[CommentReadRecordItem])
async def get_comment_read_list(
    task_id: int,
    comment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """按需拉取单条评论的已读名单（已读弹层打开时刷新，兜底 welcome 快照截断）。"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    return await run_in_threadpool(fetch_comment_read_list, task_id, comment_id)


@router.put("/comments/{comment_id}", response_model=TicketCommentResponse)
async def update_comment(
    comment_id: int,
    comment_update: TicketCommentUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    from sqlalchemy import select
    from app.modules.tasks.models.ticket import TicketComment

    result = await db.execute(select(TicketComment).where(TicketComment.id == comment_id))
    comment = result.scalar_one_or_none()

    if not comment:
        raise HTTPException(status_code=404, detail="评论未找到")

    username = current_user.get('username', '')
    if comment.created_by != username:
        raise HTTPException(status_code=403, detail="无权限更新此评论")

    updated_comment = await TicketService.update_comment(db, comment_id, comment_update, comment_attachment_map)
    if updated_comment is None:
        raise HTTPException(status_code=404, detail="评论未找到")
    # 以事务内锁定评论后读到的旧值为准。
    was_public = updated_comment._was_public

    # ── WS 实时广播：评论编辑 ──
    try:
        if was_public and not updated_comment.is_public:
            await ws_broadcast_comment_deleted(comment.ticket_id, comment_id)
        elif updated_comment.is_public:
            await ws_broadcast_comment("comment.updated" if was_public else "comment.created",
                                       comment.ticket_id, updated_comment)
    except Exception:
        pass

    from sqlalchemy import update
    from app.modules.tasks.models.ticket import Ticket
    from sqlalchemy.sql import func

    await db.execute(
        update(Ticket)
        .where(Ticket.id == comment.ticket_id)
        .values(updated_at=func.now())
    )
    await db.commit()

    return updated_comment


@router.delete("/comments/{comment_id}")
async def delete_comment(
    comment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    from sqlalchemy import select
    from app.modules.tasks.models.ticket import TicketComment

    result = await db.execute(select(TicketComment).where(TicketComment.id == comment_id))
    comment = result.scalar_one_or_none()

    if not comment:
        raise HTTPException(status_code=404, detail="评论未找到")

    username = current_user.get('username', '')
    if comment.created_by != username:
        raise HTTPException(status_code=403, detail="无权限删除此评论")

    try:
        success = await TicketService.delete_comment(db, comment_id)
        if not success:
            raise HTTPException(status_code=404, detail="评论未找到")
        # ── WS 实时广播：评论删除 ──
        try:
            await ws_broadcast_comment_deleted(comment.ticket_id, comment_id)
        except Exception:
            pass
        return {"message": "评论删除成功"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除评论失败: {str(e)}")


async def _lock_transition(db, ticket, actor, roles):
    """策略加载可能提交事务。写入前锁定并核对本次权限及流转判断所依赖的字段。"""
    await lock_task_transition(db, ticket)
    if getattr(roles, "is_principal", False) is True:
        relation = await ProxyRelationService.get_task_relation(db, ticket.id, lock=True)
        if not resolve_ticket_roles(ticket, actor, relation, can_operate=False).is_principal:
            raise HTTPException(409, "代提关系已变化，请刷新后重试")


@router.patch("/{task_id}/status", response_model=TicketResponse)
async def update_task_status(
    task_id: int,
    status: str = Body(..., embed=True, description="任务状态"),
    assigned_to: str | None = Body(None, embed=True, description="可选：指派处理人（启动 DRAFT 草稿时传）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None
):
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""

    # 统一角色解析（含被代理人）：与 respond / reopen-step 同口径。
    # 原双键直比 created_by/assigned_to 会漏掉「已确认跟进的被代理人」，
    # 使其看得见工单却关不掉（can_close 已放行，接口却 403，两处口径打架）。
    _roles = await get_ticket_roles(db, ticket, current_user)
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # AI 工单（source='ai'）允许任何登录用户操作状态（created_by='system' 不是真实用户）
    if ticket.source == 'ai':
        pass
    elif not (
        _roles.is_creator or _roles.is_assignee or _roles.is_principal or can_operate
    ):
        raise HTTPException(status_code=403, detail="无权限更新任务状态")

    try:
        status_enum = TicketStatus(status)
        if status_enum == TicketStatus.DRAFT:
            raise HTTPException(status_code=400, detail="草稿状态只能通过保存草稿创建")

        # ── 撤回（→ canceled）权限收窄：仅提单人(created_by) 或 有 operate 权限可撤回 ──
        # 业务规则：撤回是提单人防止「派错单/误提」的特权，处理人应走「退回/暂停」而非替提单人撤回。
        # created_by 过渡期可能是 username 或 users.id，与当前用户双键比较。
        if status_enum == TicketStatus.CANCELED and not can_operate and not user_matches(current_user, ticket.created_by):
            raise HTTPException(status_code=403, detail="仅提单人或有 operate 权限可撤回工单")

        # ── 暂停（→ pending）直达：仅**有 operate 权限**可直接挂起处理中的工单 ──
        if status_enum == TicketStatus.PENDING and ticket.status == TicketStatus.IN_PROGRESS:
            if not can_operate:
                raise HTTPException(status_code=403, detail="仅管理员可直接暂停工单")

        # ── 请求暂停（→ pending_requested）两阶段路径：保留兼容历史数据，仅处理人可发起 ──
        if status_enum == TicketStatus.PENDING_REQUESTED:
            if ticket.status != TicketStatus.IN_PROGRESS:
                raise HTTPException(status_code=400, detail="仅处理中的工单可发起暂停请求")
            if not _roles.is_assignee and not can_operate:
                raise HTTPException(status_code=403, detail="仅处理人可请求暂停工单")

        # ── 暂停请求后续操作权限收窄（pending_requested 两阶段，保留兼容） ──
        # pending_requested → pending  = 提单人确认暂停
        # pending_requested → in_progress = 提单人驳回（继续处理）
        if ticket.status == TicketStatus.PENDING_REQUESTED:
            if not (_roles.is_creator or _roles.is_principal or can_operate):
                raise HTTPException(status_code=403, detail="仅提单人/被代理人/管理员可处理暂停请求")
            if status_enum not in (TicketStatus.PENDING, TicketStatus.IN_PROGRESS):
                raise HTTPException(status_code=400, detail="暂停请求中仅可「确认暂停」或「驳回」")

        # ── 请求无法解决（→ unsolvable_requested）权限收窄：仅**处理人**可发起 ──
        if status_enum == TicketStatus.UNSOLVABLE_REQUESTED:
            if ticket.status != TicketStatus.IN_PROGRESS:
                raise HTTPException(status_code=400, detail="仅处理中的工单可标记无法解决")
            if not _roles.is_assignee and not can_operate:
                raise HTTPException(status_code=403, detail="仅处理人可标记无法解决工单")

        # ── 无法解决请求后续：必须由**提单人侧**处理 ──
        # unsolvable_requested → unsolvable = 提单人确认（终态）
        # unsolvable_requested → in_progress = 提单人驳回（继续处理）
        if ticket.status == TicketStatus.UNSOLVABLE_REQUESTED:
            if not (_roles.is_creator or _roles.is_principal or can_operate):
                raise HTTPException(status_code=403, detail="仅提单人/被代理人/管理员可处理无法解决请求")
            if status_enum not in (TicketStatus.UNSOLVABLE, TicketStatus.IN_PROGRESS):
                raise HTTPException(status_code=400, detail="无法解决确认中仅可「确认无法解决」或「驳回」")

        # ── 已无法解决 → 继续处理（回到 in_progress）：仅**处理人**可恢复 ──
        if ticket.status == TicketStatus.UNSOLVABLE:
            if status_enum == TicketStatus.IN_PROGRESS:
                if not _roles.is_assignee and not can_operate:
                    raise HTTPException(status_code=403, detail="仅处理人可恢复无法解决的工单")

        # ── 结束工单（→ resolved）需携带解决方式：接单人确认后提交的最终文本 ──
        resolution_summary = None
        pause_reason = None
        reject_reason = None
        unsolvable_reason = None
        auto_dispatch = False
        try:
            if request:
                body = await request.json()
                resolution_summary = (body or {}).get("resolution_summary")
                pause_reason = (body or {}).get("pause_reason")
                reject_reason = (body or {}).get("reject_reason")
                unsolvable_reason = (body or {}).get("unsolvable_reason")
                auto_dispatch = (body or {}).get("auto_dispatch") is True
        except Exception:
            resolution_summary = None
            pause_reason = None
            reject_reason = None
            unsolvable_reason = None

        if status_enum == TicketStatus.RESOLVED:
            # 需求单/版本单/基线缺陷走独立进度闭环，完成工单不强制填写解决方式
            _tt_str = str(getattr(ticket.task_type, "value", ticket.task_type) or "").strip().lower()
            _no_resolution_types = {"requirement", "release", "fix"}
            if _tt_str not in _no_resolution_types:
                # 普通工单（bug/feature/support/problem/other）：必填校验，去空白后非空
                rs = (resolution_summary or "").strip()
                if not rs:
                    raise HTTPException(status_code=400, detail="结束工单必须填写解决方式")
                resolution_summary = rs

        if status_enum == TicketStatus.PENDING_REQUESTED:
            # 请求暂停必填理由
            pr = (pause_reason or "").strip()
            if not pr:
                raise HTTPException(status_code=400, detail="请求暂停必须填写理由")
            pause_reason = pr

        # 驳回暂停（pending_requested → in_progress）必填驳回理由
        if ticket.status == TicketStatus.PENDING_REQUESTED and status_enum == TicketStatus.IN_PROGRESS:
            rr = (reject_reason or "").strip()
            if not rr:
                raise HTTPException(status_code=400, detail="驳回暂停必须填写理由")
            reject_reason = rr

        if status_enum == TicketStatus.UNSOLVABLE_REQUESTED:
            # 标记无法解决必填理由
            ur = (unsolvable_reason or "").strip()
            if not ur:
                raise HTTPException(status_code=400, detail="标记无法解决必须填写理由")
            unsolvable_reason = ur

        # 驳回无法解决（unsolvable_requested → in_progress）必填驳回理由
        if ticket.status == TicketStatus.UNSOLVABLE_REQUESTED and status_enum == TicketStatus.IN_PROGRESS:
            rr2 = (reject_reason or "").strip()
            if not rr2:
                raise HTTPException(status_code=400, detail="驳回无法解决必须填写理由")
            reject_reason = rr2

        # ── 预加载工单关联策略（阻塞检查 + 重复同步共用一次读取） ──
        try:
            policies = await get_all_policies(db)
        except Exception:
            policies = None  # 自动退化为默认值

        # ── 前置/子任务阻塞校验 ──
        blocked = await _check_relation_block(db, task_id, ticket.status, status_enum, policies=policies)
        if blocked:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "blocked_by_related_tasks",
                    "message": "当前工单存在未完成的前置工单或子任务，无法完成/关闭",
                    "blocked": [b.model_dump() for b in blocked],
                }
            )

        old_status = ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)

        await _lock_transition(db, ticket, current_user, _roles)
        # 重试沿用锁内最新结果，不重复写状态、生成动态或发送通知。
        if TicketService.is_start_retry(ticket, status_enum, assigned_to, auto_dispatch):
            await db.commit()
            return await _reload_ticket_with_comments(db, task_id)

        # ── 回合累加：仅「驳回暂停」或「驳回无法解决」时 bump +1 ──
        # 语义：驳回 = 双方没达成共识 → 算一次额外交涉
        # 确认（→ pending / unsolvable）= 达成共识，不加；请求本身只是提案，等驳回再算
        # 注意：连续多次驳回都要 +1，不检查操作方是否切换（可能始终是同一方在重复驳回）
        if (old_status.upper() == 'PENDING_REQUESTED' and status_enum == TicketStatus.IN_PROGRESS) \
                or (old_status.upper() == 'UNSOLVABLE_REQUESTED' and status_enum == TicketStatus.IN_PROGRESS):
            ticket.step_negotiation_round = (getattr(ticket, 'step_negotiation_round', 0) or 0) + 1

        updated_ticket = await TicketService.update_ticket_status(
            db, task_id, status_enum,
            token=token, operator_id=username,
            resolution_summary=resolution_summary,
            pause_reason=pause_reason,
            reject_reason=reject_reason,
            unsolvable_reason=unsolvable_reason,
            assigned_to=assigned_to, auto_dispatch=auto_dispatch, locked_ticket=ticket,
        )
        # ── WS 实时广播：工单状态变更 ──
        try:
            await ws_broadcast_task_updated(task_id, updated_ticket)
        except Exception:
            pass

        # ── 记录状态变更操作日志 ──
        user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
        _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)

        # 暂停请求 / 无法解决 请求 定制描述（语义比通用的"状态变更为"更明确）
        old_status_upper = old_status.upper()
        pending_special_desc = None
        if old_status_upper == 'IN_PROGRESS' and status_enum == TicketStatus.PENDING:
            # 管理员直接暂停（两阶段请求暂停已下线，直达）
            pending_special_desc = f"暂停工单，工单状态变更为「已挂起」"
        elif old_status_upper == 'IN_PROGRESS' and status_enum == TicketStatus.PENDING_REQUESTED:
            reason_suffix = f"\n理由：{pause_reason}" if pause_reason else ""
            pending_special_desc = f"请求暂停工单，状态变更为「暂停请求中」{reason_suffix}"
        elif old_status_upper == 'PENDING_REQUESTED' and status_enum == TicketStatus.PENDING:
            pending_special_desc = f"确认暂停工单请求，工单状态变更为「已挂起」"
        elif old_status_upper == 'PENDING_REQUESTED' and status_enum == TicketStatus.IN_PROGRESS:
            reason_suffix = f"\n驳回理由：{reject_reason}" if reject_reason else ""
            pending_special_desc = f"驳回了暂停工单请求，工单状态变更为「处理中」{reason_suffix}"
        elif old_status_upper == 'IN_PROGRESS' and status_enum == TicketStatus.UNSOLVABLE_REQUESTED:
            reason_suffix = f"\n理由：{unsolvable_reason}" if unsolvable_reason else ""
            pending_special_desc = f"标记无法解决工单，状态变更为「无法解决确认中」{reason_suffix}"
        elif old_status_upper == 'UNSOLVABLE_REQUESTED' and status_enum == TicketStatus.UNSOLVABLE:
            pending_special_desc = f"确认无法解决工单，工单状态变更为「无法解决」"
        elif old_status_upper == 'UNSOLVABLE_REQUESTED' and status_enum == TicketStatus.IN_PROGRESS:
            reason_suffix = f"\n驳回理由：{reject_reason}" if reject_reason else ""
            pending_special_desc = f"驳回了无法解决请求，工单状态变更为「处理中」{reason_suffix}"
        elif old_status_upper == 'UNSOLVABLE' and status_enum == TicketStatus.IN_PROGRESS:
            pending_special_desc = f"恢复工单处理，状态变更为「处理中」"

        if pending_special_desc:
            op_log_desc = f"{_role}{user_name} {pending_special_desc}" if _role else f"{user_name} {pending_special_desc}"
            sys_comment_text = f"{user_name} {pending_special_desc}"
        else:
            op_log_desc = f"{_role}{user_name} 将工单状态变更为「{STATUS_LABEL.get(status, status)}」" if _role else f"{user_name} 将工单状态变更为「{STATUS_LABEL.get(status, status)}」"
            sys_comment_text = f"{user_name} 将工单状态变更为「{STATUS_LABEL.get(status, status)}」"

        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.STATUS_CHANGE,
            operator=username,
            operator_name=user_name,
            to_status=status,
            detail={"from": old_status, "to": status},
            description=op_log_desc,
        )

        # ── 启动工单时同时手动指派处理人 → 追加一条 ASSIGN 日志 ──
        # 修复「退回后重启并确认指派」时，动态里只看到状态推进、看不到派给了谁的问题。
        # 语义：与首次「启动工单+选处理人」同链路，统一记为 ASSIGN；detail 里附旧处理人便于追溯。
        _assign_snapshot = getattr(updated_ticket, "_op_assign_snapshot", None) or {}
        _new_assignee_id = _assign_snapshot.get("new_assignee")
        if _new_assignee_id:
            try:
                _user_map = await TicketService._get_user_map(token)
                _new_assignee_name = _user_map.get(_new_assignee_id, _new_assignee_id)
                _prev_assignee_id = _assign_snapshot.get("previous_assignee")
                _prev_assignee_name = _user_map.get(_prev_assignee_id, _prev_assignee_id) if _prev_assignee_id else None
                if _prev_assignee_name and _prev_assignee_id != _new_assignee_id:
                    _assign_desc = (
                        f"{_role}{user_name} 启动工单并重新指派给「{_new_assignee_name}」"
                        f"（原处理人：{_prev_assignee_name}）"
                        if _role else
                        f"{user_name} 启动工单并重新指派给「{_new_assignee_name}」"
                        f"（原处理人：{_prev_assignee_name}）"
                    )
                else:
                    _assign_desc = (
                        f"{_role}{user_name} 启动工单并指派给「{_new_assignee_name}」"
                        if _role else
                        f"{user_name} 启动工单并指派给「{_new_assignee_name}」"
                    )
                await OperationLogService.log(
                    db=db,
                    task_id=task_id,
                    op_type=OperationType.ASSIGN,
                    operator=username,
                    operator_name=user_name,
                    detail={
                        "new_assignee": _new_assignee_id,
                        "new_assignee_name": _new_assignee_name,
                        "previous_assignee": _prev_assignee_id,
                        "via": "start_ticket",
                    },
                    description=_assign_desc,
                )
            except Exception as _e:
                logger.warning(f"[status] 启动工单 ASSIGN 日志写入失败 ticket={task_id}: {_e}")

        # ── 向讨论区添加系统评论 ──
        await _add_system_comment(
            db, task_id,
            sys_comment_text,
            username, token,
        )

        # ── 重复工单状态同步（受 policies.duplicate_status_sync_enabled 开关控制） ──
        try:
            synced_cnt = await _sync_duplicate_status(
                db=db,
                source_task_id=task_id,
                new_status=status_enum,
                actor_name=username,
                policies=policies,
                token=token,
                resolution_summary=resolution_summary,
            )
            if synced_cnt > 0:
                await _add_system_comment(
                    db, task_id,
                    f"已自动同步 {synced_cnt} 个重复工单的状态",
                    username, token,
                )
        except Exception as sync_err:
            # 同步失败不阻塞主流程：记录日志即可
            import logging as _logging
            _logging.getLogger(__name__).warning("重复工单状态同步失败: %s", sync_err)

        # _add_system_comment 的 commit 会使 updated_ticket 的 comments 关系过期，
        # 需重新查询以避免 FastAPI 序列化时触发异步外的懒加载（MissingGreenlet）
        return await _reload_ticket_with_comments(db, task_id)
    except HTTPException:
        # 业务性拒绝（403 撤回收窄 / 400 缺少解决方式 / 422 前置阻塞）需原样透出，
        # 否则会被下方兜底 except 重新包成 500，前端拿不到可展示的原因。
        raise
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"更新任务状态失败: {str(e)}")


# ==================== 工单阶段性处理（协商节点） ====================


class RespondRequest(BaseModel):
    """首次响应请求：确认协商节点并开始处理。

    curr_step_id 不传时确认工单当前 curr_step_id（AI 提单时已设置）。
    """
    curr_step_id: Optional[int] = Field(None, description="确认的协商节点ID（不传则确认当前 curr_step_id）")


def _dedupe_task_step_rows(rows) -> list[dict]:
    """同名阶段去重（保留先出现的一条），避免历史/测试库重复 task_steps 行外露。"""
    steps = []
    seen = set()
    for r in rows or []:
        name = str(getattr(r, "step_name", "") or "").strip()
        key = name.casefold()
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        steps.append({"id": r.id, "step_name": r.step_name, "sequence": r.sequence})
    return steps


@router.get("/{task_id}/steps", summary="按工单类型读取协商阶段模板")
async def get_task_steps(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    ticket_type: Optional[str] = Query(None, alias="type", description="指定工单类型（可选）。传入时优先按此值查模板；不传则取 task_id 对应工单的 ticket_type"),
):
    """读取 task_steps 模板（按工单 task_type 过滤，sequence 升序）。

    前端「工单阶段性处理」区域据此生成当前节点描述（如 1/3 进度）。
    子任务创建弹窗在用户切换工单类型时，也传 type=xxx 按新类型重拉阶段列表。
    """
    from app.models.task import TaskType
    # 优先使用前端显式传入的 type；否则按 task_id 反查父工单的 ticket_type
    effective_type: Optional[str] = None
    if ticket_type:
        try:
            TaskType(ticket_type.strip())  # 校验合法性
            effective_type = ticket_type.strip()
        except ValueError:
            effective_type = None
    if effective_type is None:
        ticket = await TicketService.get_ticket_by_id(db, task_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="任务未找到")
        effective_type = ticket.task_type
    result = await db.execute(
        select(TaskStep)
        .where(TaskStep.task_type == effective_type)
        .order_by(TaskStep.sequence.asc(), TaskStep.id.asc())
    )
    rows = result.unique().scalars().all()
    return {"code": 0, "data": {"steps": _dedupe_task_step_rows(rows)}}


@router.post("/{task_id}/respond", response_model=TicketResponse, summary="确认同意：当前协商节点协商一致")
async def respond_task(
    task_id: int,
    body: RespondRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None,
):
    """确认同意：将当前协商节点标记为「已协商一致」。

    两种情形：
    1. 处理人首次响应（status=NEW）：状态 new → in_progress（工单开始处理），同时标记 curr_step_agreed=True。
    2. 处理中（status=IN_PROGRESS）的「对方」确认：仅将 curr_step_agreed 由 False 置 True，
       状态不变（用于新节点推进后再次达成一致）。

    权限：AI 工单允许任何登录用户；其余需处理人/提单人/管理员/操作权限。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    can_operate = has_permission_code(current_user, "backend:tasks:operate")
    # 统一角色解析（含被代理人）：**必须早于下方 _actor_side 调用**——
    # 命中请求级缓存后 side 才识别得出「已确认跟进的被代理人」属 creator 侧；
    # 否则 fallback 双键比较不认识被代理人，回合归属会丢失（既不错记也不记录）。
    _roles = await get_ticket_roles(db, ticket, current_user)

    # AI 工单（created_by='system'）允许任何登录用户操作；
    # 其余需处理人/提单人/被代理人(已确认跟进)/操作权限
    if ticket.source == 'ai':
        pass
    elif not (
        _roles.is_assignee or _roles.is_creator or _roles.is_principal or can_operate
    ):
        raise HTTPException(status_code=403, detail="无权限响应此工单")
    await _lock_transition(db, ticket, current_user, _roles)

    old_status = ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)
    is_first_response = (ticket.status == TicketStatus.NEW)
    if not is_first_response and ticket.status != TicketStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail="当前状态不可确认同意")
    if getattr(ticket, 'curr_step_agreed', False) and is_first_response is False:
        # 协商一致阶段重复点确认同意：避免覆盖（无操作意义）
        raise HTTPException(status_code=400, detail="当前节点已协商一致，无需重复确认")

    # 确认协商节点：优先取 body.curr_step_id，否则用工单现有 curr_step_id
    step_id = body.curr_step_id if body.curr_step_id is not None else ticket.curr_step_id
    if step_id is None:
        raise HTTPException(status_code=400, detail="请先设置协商节点后再响应")

    # 反查节点名称，保证 curr_step_name 与模板一致
    step_row = await db.execute(select(TaskStep).where(TaskStep.id == int(step_id)))
    step = step_row.unique().scalar_one_or_none()
    step_name = step.step_name if step else (ticket.curr_step_name or "")

    ticket.curr_step_id = int(step_id)
    ticket.curr_step_name = step_name
    if is_first_response:
        ticket.status = TicketStatus.IN_PROGRESS
    ticket.curr_step_agreed = True
    # 确认同意时同步更新工单截止时间为当前节点时间
    if ticket.curr_step_endtime:
        ticket.deadline_at = ticket.curr_step_endtime
    ticket.updated_at = func.now()

    # 确认同意是"达成一致"的正向动作，不计入协商回合（回合只在"协商节点时间"时累加），
    # 但需记录操作方元信息，供下一节点的回合归属判定使用。
    side = _actor_side(ticket, current_user, username)
    if side:
        ticket.step_last_updated_by = side
        ticket.step_last_updated_at = func.now()
    await db.commit()

    # 操作日志 + 系统评论
    user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
    _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
    if is_first_response:
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.STATUS_CHANGE,
            operator=username,
            operator_name=user_name,
            to_status=TicketStatus.IN_PROGRESS.value,
            detail={"from": old_status, "to": TicketStatus.IN_PROGRESS.value},
            description=f"{_role}{user_name} 确认协商节点「{step_name}」，开始处理" if _role else f"{user_name} 确认协商节点「{step_name}」，开始处理",
        )
        await _add_system_comment(
            db, task_id,
            f"{user_name} 确认协商节点「{step_name}」，开始处理工单",
            username, token,
        )
    else:
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.UPDATE,
            operator=username,
            operator_name=user_name,
            detail={"curr_step_id": int(step_id), "curr_step_agreed": True},
            description=f"{_role}{user_name} 确认同意节点「{step_name}」，达成协商一致" if _role else f"{user_name} 确认同意节点「{step_name}」，达成协商一致",
        )
        await _add_system_comment(
            db, task_id,
            f"{user_name} 确认同意节点「{step_name}」，达成协商一致",
            username, token,
        )
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass

    # ── 步骤协商通知：确认同意后通知对方侧 ──
    try:
        op_side = _actor_side(ticket, current_user, username)
        step_notify_users = await _build_step_notify_users(db, ticket, op_side, username)
        if step_notify_users:
            if is_first_response:
                # 首次响应(new→in_progress)：通知 creator 侧"工单开始处理"
                action_label = "处理人确认节点，工单开始处理"
            else:
                action_label = f"节点「{step_name}」已确认"
            await NotificationUtils.send_step_notification(
                ticket_id=task_id,
                title=ticket.title,
                status_label="节点已确认",
                action_detail=action_label,
                user_names=step_notify_users,
                token=token,
            )
    except Exception as _notify_err:
        logger_task.warning(f"步骤协商通知发送失败 task_id={task_id}: {_notify_err}")

    return await _reload_ticket_with_comments(db, task_id)


class CompleteStepRequest(BaseModel):
    """当前阶段完成请求：处理人选择下一阶段节点并设置其结束时间。"""
    next_step_id: int = Field(..., description="下一阶段节点ID（必须为同 task_type 的节点）")
    curr_step_endtime: datetime = Field(..., description="下一阶段节点结束时间（ISO 字符串，naive UTC 存库）")
    reason: Optional[str] = Field(None, description="选择特殊 step（等待外部条件/等待前置工单）时必填的条件理由")
    next_assignee_id: Optional[str] = Field(None, description="下一阶段处理人用户ID（版本单每阶段推进时必填）")


@router.post("/{task_id}/complete-step", response_model=TicketResponse, summary="当前阶段完成：推进到下一协商节点")
async def complete_task_step(
    task_id: int,
    body: CompleteStepRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None,
):
    """当前协商节点完成：处理人选择同类型的下一阶段节点并设置其结束时间。

    - next_step_id 必须为同 task_type 的节点；推进后 curr_step_agreed 重置为 False，
      工单进入"未一致"状态，等待对方（创建人）「确认同意」后才视为协商一致。
    - curr_step_endtime 为新节点的结束时间（SLA）。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    can_operate = has_permission_code(current_user, "backend:tasks:operate")
    roles = await get_ticket_roles(db, ticket, current_user)

    # 权限：仅接单人 / 有 operate 权限（与前端 isAssignee 门控、set-step-time 口径一致）。
    # ⚠️ 不可回填 `roles.can_operate`：该字段在 resolve_ticket_roles 内被 OR 上了
    # is_creator / is_principal，会把提单人、已确认跟进的被代理人一并放行，
    # 使其可绕过前端替处理人推进阶段并设定下一阶段 SLA（接口越权 + 打乱协商回合）。
    if ticket.source == 'ai':
        pass
    elif not (roles.is_assignee or can_operate):
        raise HTTPException(status_code=403, detail="无权限操作此工单")
    await _lock_transition(db, ticket, current_user, roles)

    if ticket.status != TicketStatus.IN_PROGRESS:
        raise HTTPException(status_code=400, detail="仅处理中的工单可完成当前阶段")
    # 协商一致检查已移除：允许处理人跳过对方确认直接推进到下一阶段
    # if not getattr(ticket, 'curr_step_agreed', False):
    #     raise HTTPException(status_code=400, detail="当前节点尚未协商一致，无法推进到下一阶段")
    if ticket.curr_step_id is None:
        raise HTTPException(status_code=400, detail="当前节点不存在，无法推进")

    # 反查当前节点，用于日志与回退校验
    cur_row = await db.execute(select(TaskStep).where(TaskStep.id == int(ticket.curr_step_id)))
    cur_step = cur_row.unique().scalar_one_or_none()
    if cur_step is None:
        raise HTTPException(status_code=400, detail="当前节点不存在，无法推进")

    # 校验目标节点：必须为同 task_type，正常 step 要求 sequence > 当前；
    # 特殊 step（等待外部条件=-2 / 等待前置工单=-1）总是允许选择，且与当前 sequence 无关
    next_row = await db.execute(
        select(TaskStep).where(TaskStep.id == int(body.next_step_id))
    )
    next_step = next_row.unique().scalar_one_or_none()
    if next_step is None:
        raise HTTPException(status_code=400, detail="所选下一阶段节点不存在")
    if next_step.task_type != ticket.task_type:
        raise HTTPException(status_code=400, detail="下一阶段节点与工单类型不匹配")

    is_special_step = (next_step.sequence < 0)
    # 需求单/版本单/FIX 允许跳到任意步骤（可回退）；其他工单严格限制只能选后续 step
    if (
        not is_special_step
        and ticket.task_type not in ('requirement', 'release', 'fix')
        and next_step.sequence <= cur_step.sequence
    ):
        raise HTTPException(status_code=400, detail="下一阶段必须晚于当前阶段")

    # 特殊 step 的条件校验
    complete_reason_text = None
    if is_special_step:
        complete_reason_text = (body.reason or "").strip()
        if not complete_reason_text:
            raise HTTPException(status_code=400, detail=f"选择「{next_step.step_name}」需要填写等待理由")
        if next_step.sequence == -1:
            # 等待前置工单：必须已有至少一条 predecessor 关系
            rel_count_row = await db.execute(
                select(func.count(TaskRelation.id)).where(
                    TaskRelation.source_task_id == ticket_id,
                    TaskRelation.relation_type == RelationType.PREDECESSOR,
                )
            )
            if (rel_count_row.scalar_one() or 0) == 0:
                raise HTTPException(
                    status_code=400,
                    detail="等待前置工单需要先添加前置工单，请在工单详情页「前置工单」区域点击 +添加"
                )

    old_step_name = ticket.curr_step_name or cur_step.step_name
    endtime = convert_to_shanghai_time(body.curr_step_endtime)

    # ── 正常 step 推进时，可选指派下一阶段处理人，不选则保持当前处理人 ──
    assignee_update_detail = None
    old_assignee = ticket.assigned_to
    next_assignee = None
    if not is_special_step and body.next_assignee_id is not None:
        from app.models.identity import UserDB
        u_row = await db.execute(select(UserDB).where(UserDB.id == str(body.next_assignee_id)))
        next_assignee = u_row.unique().scalar_one_or_none()
        if next_assignee is None:
            raise HTTPException(status_code=400, detail="所选下一阶段处理人不存在")
        ticket.assigned_to = next_assignee.username
        ticket.assigned_by = username
        from datetime import datetime as _dt
        ticket.assigned_at = _dt.utcnow()
        assignee_update_detail = {
            "from_assignee": old_assignee,
            "to_assignee": next_assignee.username,
            "to_assignee_name": next_assignee.name or next_assignee.username,
        }

    ticket.curr_step_id = next_step.id
    ticket.curr_step_name = next_step.step_name
    ticket.curr_step_endtime = endtime
    ticket.deadline_at = endtime  # 新阶段首次设置时间 → 更新工单截止时间
    ticket.curr_step_agreed = False  # 进入新节点：等待对方确认同意才视为协商一致
    ticket.step_phase_round = int(getattr(ticket, 'step_phase_round', 0) or 0) + 1
    ticket.updated_at = func.now()

    # 特殊 step 条件理由写入 metadata_info（非特殊 step 清理）
    meta = dict(ticket.metadata_info or {})
    if is_special_step:
        from datetime import datetime
        if next_step.sequence == -2:
            meta["waiting_external_reason"] = complete_reason_text
            meta.pop("waiting_predecessor_reason", None)
        else:  # -1
            meta["waiting_predecessor_reason"] = complete_reason_text
            meta.pop("waiting_external_reason", None)
        meta["waiting_step_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ticket.metadata_info = meta
    else:
        meta.pop("waiting_external_reason", None)
        meta.pop("waiting_predecessor_reason", None)
        meta.pop("waiting_step_at", None)
        ticket.metadata_info = meta

    # 阶段完成 = 当前操作人"提案"推进到下一节点：记录操作方（回合归属）
    round_meta = _apply_step_update_meta(ticket, current_user, username)
    # 进入新节点 = 新一轮协商的开始：协商回合重置为第 1 回合（处理人推进提案为该节点首轮），
    # 避免上一节点累计的回合把新节点直接带到"满回合/升级上报"状态
    ticket.step_negotiation_round = 1
    round_meta = {**round_meta, "bump_round": False, "round": 1}
    from app.modules.admin.services.usp_release_generation import enqueue_on_release_step

    version_id = await enqueue_on_release_step(db, ticket, old_step_name)
    deferred_users = set()
    if version_id:
        from app.modules.admin.services.usp_release_handoff import register
        from app.modules.admin.services.usp_release_binding import require_publisher
        if next_assignee:
            await require_publisher(next_assignee.username)
        deferred_users = await db.run_sync(
            register, ticket, version_id, old_step_name, old_assignee, next_assignee, username,
        )
    await db.commit()

    # 操作日志 + 系统评论
    user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
    _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
    endtime_label = _format_shanghai(endtime)
    log_detail = {
        "from_step": old_step_name,
        "to_step": next_step.step_name,
        "curr_step_endtime": endtime.isoformat() if endtime else None,
        "negotiation_round": round_meta["round"],
    }
    desc_suffix = f"（节点时间 {endtime_label}）"
    if assignee_update_detail:
        log_detail["assignee_change"] = assignee_update_detail
        to_name = assignee_update_detail.get("to_assignee_name") or assignee_update_detail.get("to_assignee")
        from_name = assignee_update_detail.get("from_assignee") or "未指派"
        desc_suffix += f"，处理人 {from_name} → {to_name}"
    await OperationLogService.log(
        db=db,
        task_id=task_id,
        op_type=OperationType.UPDATE,
        operator=username,
        operator_name=user_name,
        detail=log_detail,
        description=f"{_role}{user_name} 完成阶段「{old_step_name}」，进入「{next_step.step_name}」{desc_suffix}" if _role else f"{user_name} 完成阶段「{old_step_name}」，进入「{next_step.step_name}」{desc_suffix}",
    )
    comment_lines = [f"{user_name} 完成阶段「{old_step_name}」，进入「{next_step.step_name}」{desc_suffix}"]
    if round_meta["bump_round"]:
        comment_lines.append(f"（本轮协商回合：{round_meta['round']}/{round_meta['max_rounds']}）")
        if round_meta["round_almost_max"]:
            comment_lines.append("⚠️ 已临近最大协商回合，请尽快收敛；若仍无法达成一致可使用升级上报。")
    await _add_system_comment(
        db, task_id,
        "".join(comment_lines),
        username, token,
    )
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass

    # ── 步骤协商通知：处理人推进到下一阶段，通知提单人侧 ──
    try:
        op_side = _actor_side(ticket, current_user, username)
        step_notify_users = await _build_step_notify_users(db, ticket, op_side, username)
        if deferred_users:
            step_notify_users = [user for user in step_notify_users if user not in deferred_users]
        if step_notify_users:
            action_label = f"进入「{next_step.step_name}」，请确认新阶段"
            await NotificationUtils.send_step_notification(
                ticket_id=task_id,
                title=ticket.title,
                status_label="待确认新阶段",
                action_detail=action_label,
                user_names=step_notify_users,
                token=token,
            )
    except Exception as _notify_err:
        logger_task.warning(f"步骤协商通知发送失败 task_id={task_id}: {_notify_err}")

    return await _reload_ticket_with_comments(db, task_id)


class NegotiateStepRequest(BaseModel):
    """协商节点请求：可调整节点为当前或之后（sequence >= 当前）+ 设置节点结束时间，理由必填。"""
    curr_step_endtime: datetime = Field(..., description="协商节点结束时间（ISO 字符串，naive UTC 存库）")
    curr_step_id: Optional[int] = Field(None, description="协商后的节点ID（仅当前及之后；不传则保持当前节点）")
    reason: str = Field(..., description="协商理由（必填，记录为评论）")


@router.post("/{task_id}/negotiate-step", response_model=TicketResponse, summary="协商节点：调整节点并设置节点结束时间")
async def negotiate_step(
    task_id: int,
    body: NegotiateStepRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None,
):
    """协商节点：可将当前节点调整为当前或之后的任一节点，并设置节点结束时间（SLA）。

    协商理由必填，作为系统评论记录。
    权限：AI 工单允许任何登录用户；其余需处理人/管理员/操作权限。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # 权限：接单人 / 提单人 / 被代理人(已确认跟进) / 有 operate 权限 均可协商（回合双方对话）
    # 决策 10：被代理人在 pending 期间**不参与协商**（is_principal 仅在 acknowledged 为 True）
    _roles = await get_ticket_roles(db, ticket, current_user)
    if ticket.source != 'ai' and not (
        _roles.is_assignee or _roles.is_creator or _roles.is_principal or can_operate
    ):
        raise HTTPException(status_code=403, detail="无权限协商此工单")
    await _lock_transition(db, ticket, current_user, _roles)

    # 协商理由必填
    reason = (body.reason or "").strip()
    if not reason:
        raise HTTPException(status_code=400, detail="协商理由必填")

    # 节点调整：校验目标节点存在且与工单类型匹配
    # 第一轮（step_phase_round==0，未被"当前阶段完成"推进过）不限制 sequence，可任选节点；
    # 之后仅允许当前及之后（sequence >= 当前）
    phase_round = int(getattr(ticket, 'step_phase_round', 0) or 0)
    old_step_name = ticket.curr_step_name
    step_changed = False
    if body.curr_step_id is not None and int(body.curr_step_id) != ticket.curr_step_id:
        # 反查当前节点 sequence 用于下限校验
        cur_row = await db.execute(select(TaskStep).where(TaskStep.id == int(ticket.curr_step_id)))
        cur_step = cur_row.unique().scalar_one_or_none()
        cur_seq = cur_step.sequence if cur_step else 0

        row = await db.execute(select(TaskStep).where(TaskStep.id == int(body.curr_step_id)))
        target_step = row.unique().scalar_one_or_none()
        if target_step is None:
            raise HTTPException(status_code=400, detail="协商节点不存在")
        if target_step.task_type != ticket.task_type:
            raise HTTPException(status_code=400, detail="协商节点与工单类型不匹配")
        # 特殊 step（sequence < 0）与 sequence 下限无关
        if target_step.sequence >= 0 and phase_round > 0 and target_step.sequence < cur_seq:
            raise HTTPException(status_code=400, detail="协商节点不能早于当前节点")
        ticket.curr_step_id = target_step.id
        ticket.curr_step_name = target_step.step_name
        step_changed = True

    # 特殊 step 条件理由写入 metadata_info（非特殊 step 清理）
    target_step_obj = None
    if step_changed and body.curr_step_id is not None:
        row2 = await db.execute(select(TaskStep).where(TaskStep.id == int(body.curr_step_id)))
        target_step_obj = row2.unique().scalar_one_or_none()
    meta = dict(ticket.metadata_info or {})
    if target_step_obj and target_step_obj.sequence < 0:
        from datetime import datetime
        if target_step_obj.sequence == -2:
            meta["waiting_external_reason"] = reason
            meta.pop("waiting_predecessor_reason", None)
        else:
            meta["waiting_predecessor_reason"] = reason
            meta.pop("waiting_external_reason", None)
        meta["waiting_step_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ticket.metadata_info = meta
    else:
        changed = False
        for k in ("waiting_external_reason", "waiting_predecessor_reason", "waiting_step_at"):
            if k in meta:
                meta.pop(k, None)
                changed = True
        if changed:
            ticket.metadata_info = meta

    # 前端 dayjs(...).toISOString() 传入 UTC aware datetime，剥时区转 naive UTC 存库
    # 协商节点时间只更新 curr_step_endtime，不动 deadline_at；
    # 待"确认同意"(/respond) 时再把 deadline_at 同步到已协商一致的节点时间。
    endtime = convert_to_shanghai_time(body.curr_step_endtime)
    ticket.curr_step_endtime = endtime
    ticket.updated_at = func.now()

    # 处理人首次响应（协商节点时间）：工单状态 new → in_progress
    old_status = ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)
    status_transitioned = False
    if ticket.status == TicketStatus.NEW:
        ticket.status = TicketStatus.IN_PROGRESS
        status_transitioned = True
    # 任何协商（含节点变更/时间调整）都视为新一轮提案，重置协商一致状态
    ticket.curr_step_agreed = False

    # 回合计数：对手回应 +1
    round_meta = _apply_step_update_meta(ticket, current_user, username)
    from app.modules.admin.services.usp_release_generation import enqueue_on_release_step

    version_id = await enqueue_on_release_step(db, ticket, old_step_name)
    if version_id:
        from app.modules.admin.services.usp_release_handoff import register
        await db.run_sync(register, ticket, version_id, old_step_name, ticket.assigned_to, None, username)
    await db.commit()

    user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
    _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
    # 节点时间按东八区展示（DB 为 naive UTC）
    endtime_label = _format_shanghai(endtime)
    action_desc = f"预期「{ticket.curr_step_name}」时间（{endtime_label}）"
    if step_changed:
        action_desc += f"，节点由「{old_step_name}」调整为「{ticket.curr_step_name}」"
    await OperationLogService.log(
        db=db,
        task_id=task_id,
        op_type=OperationType.UPDATE,
        operator=username,
        operator_name=user_name,
        detail={
            "from_step": old_step_name if step_changed else None,
            "to_step": ticket.curr_step_name,
            "curr_step_endtime": endtime.isoformat() if endtime else None,
            "negotiation_round": round_meta["round"],
        },
        description=f"{_role}{user_name} {action_desc}。缘由：{reason}" if _role else f"{user_name} {action_desc}。缘由：{reason}",
    )
    # 首次响应触发的状态变更单独记录一条 STATUS_CHANGE 日志，与 respond 接口保持一致
    if status_transitioned:
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.STATUS_CHANGE,
            operator=username,
            operator_name=user_name,
            to_status=TicketStatus.IN_PROGRESS.value,
            detail={"from": old_status, "to": TicketStatus.IN_PROGRESS.value},
            description=f"{_role}{user_name} 首次响应协商节点，工单进入处理中" if _role else f"{user_name} 首次响应协商节点，工单进入处理中",
        )
    comment_lines = [f"{user_name} {action_desc}。缘由：{reason}"]
    if status_transitioned:
        comment_lines.append("（首次响应，工单状态变更为「处理中」）")
    if round_meta["bump_round"]:
        comment_lines.append(f"（本轮协商回合：{round_meta['round']}/{round_meta['max_rounds']}）")
        if round_meta["round_almost_max"]:
            comment_lines.append("⚠️ 已临近最大协商回合，请尽快收敛；若仍无法达成一致可使用升级上报。")
    await _add_system_comment(
        db, task_id,
        "".join(comment_lines),
        username, token,
    )
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass

    # ── 步骤协商通知：通知对方侧 ──
    try:
        op_side = _actor_side(ticket, current_user, username)
        step_notify_users = await _build_step_notify_users(db, ticket, op_side, username)
        if step_notify_users:
            # 协商动作文案："等待{角色}确认节点时间"
            action_label = "待确认节点时间"
            if op_side == _ACTOR_SIDE_ASSIGNED:
                action_label = f"请提单人确认节点「{ticket.curr_step_name}」"
            elif op_side == _ACTOR_SIDE_CREATOR:
                action_label = f"请处理人确认节点「{ticket.curr_step_name}」"
            else:
                action_label = f"节点「{ticket.curr_step_name}」时间待确认"
            await NotificationUtils.send_step_notification(
                ticket_id=task_id,
                title=ticket.title,
                status_label="节点待确认",
                action_detail=action_label,
                user_names=step_notify_users,
                token=token,
            )
    except Exception as _notify_err:
        logger_task.warning(f"步骤协商通知发送失败 task_id={task_id}: {_notify_err}")

    return await _reload_ticket_with_comments(db, task_id)


class SetStepTimeRequest(BaseModel):
    """设置节点时间请求：处理人一锤定音，直接设置当前节点结束时间，跳过协商。"""
    curr_step_endtime: datetime = Field(..., description="节点结束时间（ISO 字符串，naive UTC 存库）")


@router.post("/{task_id}/set-step-time")
async def set_step_time(
    task_id: int,
    body: SetStepTimeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None,
):
    """设置节点时间：处理人一锤定音，直接设置节点结束时间并标记为协商一致。

    仅限已升级上报（escalate_count > 0）的工单，仅处理人/管理员可调用。
    调用后 curr_step_agreed=True，不再进入协商回合。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # 仅处理人/有 operate 权限（角色口径统一走 roles，且早于 _actor_side 调用以命中缓存）
    _roles = await get_ticket_roles(db, ticket, current_user)
    _is_assignee = _roles.is_assignee
    if ticket.source != 'ai' and not (_is_assignee or can_operate):
        raise HTTPException(status_code=403, detail="无权限设置节点时间")
    await _lock_transition(db, ticket, current_user, _roles)

    # 仅已升级上报的工单可用
    esc_count = int(getattr(ticket, 'escalate_count', 0) or 0)
    if esc_count <= 0:
        raise HTTPException(status_code=400, detail="仅已升级上报的工单可使用此功能")

    # 设置节点结束时间 + 一锤定音（协商一致）
    endtime = body.curr_step_endtime
    ticket.curr_step_endtime = endtime
    ticket.deadline_at = endtime  # 一锤定音设置时间 → 更新工单截止时间
    ticket.curr_step_agreed = True
    # 一锤定音由谁按下就归谁的侧别（已确认跟进的被代理人亦归 creator 侧）；
    # 纯非参与者 fallback 为接单人侧（语义：轮到问题方确认）
    ticket.step_last_updated_by = _actor_side(ticket, current_user, username) or _ACTOR_SIDE_ASSIGNED
    ticket.step_last_updated_at = func.now()
    await db.commit()
    await db.refresh(ticket)

    user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
    _role = "处理人" if _is_assignee else ("管理员" if can_operate else "")

    await OperationLogService.log(
        db=db, task_id=task_id, op_type=OperationType.UPDATE,
        operator=username, operator_name=user_name,
        detail={
            "curr_step_endtime": endtime.isoformat() if endtime else None,
            "finalized": True,
            "escalate_count": esc_count,
        },
        description=f"{_role}{user_name} 一锤定音设置节点时间" if _role else f"{user_name} 一锤定音设置节点时间",
    )
    await _add_system_comment(
        db, task_id,
        f"{user_name} 设置节点时间为 {_format_shanghai(endtime)}（升级上报后一锤定音，不再协商）",
        username, token,
    )
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass

    # ── 步骤协商通知：一锤定音后通知提单人侧 ──
    try:
        op_side = _actor_side(ticket, current_user, username)
        step_notify_users = await _build_step_notify_users(db, ticket, op_side, username)
        if step_notify_users:
            action_label = f"已定节点「{ticket.curr_step_name}」时间"
            await NotificationUtils.send_step_notification(
                ticket_id=task_id,
                title=ticket.title,
                status_label="节点已定案",
                action_detail=action_label,
                user_names=step_notify_users,
                token=token,
            )
    except Exception as _notify_err:
        logger_task.warning(f"步骤协商通知发送失败 task_id={task_id}: {_notify_err}")

    return await _reload_ticket_with_comments(db, task_id)


class ReopenStepRequest(BaseModel):
    """未解决打回请求：提单人选择重新开始的阶段节点 + 节点结束时间。"""
    curr_step_id: int = Field(..., description="重新开始的阶段节点ID（必须为同 task_type 的节点）")
    curr_step_endtime: datetime = Field(..., description="节点结束时间（ISO 字符串，naive UTC 存库）")


@router.post("/{task_id}/reopen-step", response_model=TicketResponse, summary="未解决打回：回到处理中并从头开始阶段性处理")
async def reopen_step(
    task_id: int,
    body: ReopenStepRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    request: Request = None,
):
    """未解决打回：已解决工单由提单人打回到处理中，阶段性处理从头再开始。

    - 仅已解决（resolved）状态的工单可打回；权限：提单人/管理员/操作权限（AI 工单放行）。
    - 目标节点必须为同 task_type 的节点（通常选择第一阶段）。
    - 打回后：curr_step_agreed=False（等待处理人确认同意）、协商回合重置为 1、回合归属设为提单人（轮到处理人响应）。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # 权限：提单人 / 被代理人(已确认跟进) / 有 operate 权限（AI 工单放行）
    _roles = await get_ticket_roles(db, ticket, current_user)
    if ticket.source != 'ai' and not (
        _roles.is_creator or _roles.is_principal or can_operate
    ):
        raise HTTPException(status_code=403, detail="仅提单人可打回工单")
    await _lock_transition(db, ticket, current_user, _roles)

    # 仅已解决状态可打回
    if ticket.status != TicketStatus.RESOLVED:
        raise HTTPException(status_code=400, detail="仅已解决的工单可打回")

    # 校验目标节点：必须为同 task_type
    row = await db.execute(select(TaskStep).where(TaskStep.id == int(body.curr_step_id)))
    target_step = row.unique().scalar_one_or_none()
    if target_step is None:
        raise HTTPException(status_code=400, detail="所选阶段节点不存在")
    if target_step.task_type != ticket.task_type:
        raise HTTPException(status_code=400, detail="所选阶段节点与工单类型不匹配")

    old_status = ticket.status.value if hasattr(ticket.status, 'value') else str(ticket.status)
    old_step_name = ticket.curr_step_name

    # 状态回到处理中 + 阶段性处理从头开始
    endtime = convert_to_shanghai_time(body.curr_step_endtime)
    ticket.status = TicketStatus.IN_PROGRESS
    ticket.curr_step_id = target_step.id
    ticket.curr_step_name = target_step.step_name
    ticket.curr_step_endtime = endtime
    ticket.deadline_at = endtime  # 打回重设节点时间 → 更新工单截止时间
    ticket.curr_step_agreed = False
    ticket.step_negotiation_round = 0
    ticket.step_phase_round = 0  # 打回重开：阶段回合数归零，回到第一轮
    if old_step_name == "发布" and ticket.task_type == TaskType.RELEASE:
        from app.modules.admin.services.usp_release_generation import cancel_entry
        await db.run_sync(cancel_entry, ticket)
    if target_step.step_name == "发布":
        from app.modules.admin.services.usp_release_generation import enqueue_on_release_step
        version_id = await enqueue_on_release_step(db, ticket, None)
        if version_id:
            from app.modules.admin.services.usp_release_handoff import register
            await db.run_sync(register, ticket, version_id, None, ticket.assigned_to, None, username)
    # 打回提案按真实操作人侧别记录（已确认跟进的被代理人同属 creator 侧）；
    # 纯管理员/运维等非参与者 fallback 为 creator（打回语义即「轮到处理人确认」）
    ticket.step_last_updated_by = _actor_side(ticket, current_user, username) or _ACTOR_SIDE_CREATOR
    ticket.step_last_updated_at = func.now()
    ticket.resolved_at = None
    ticket.updated_at = func.now()
    await db.commit()

    user_name = current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", None) or username
    _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
    endtime_label = _format_shanghai(endtime)

    # 状态变更日志 + 系统评论
    await OperationLogService.log(
        db=db,
        task_id=task_id,
        op_type=OperationType.STATUS_CHANGE,
        operator=username,
        operator_name=user_name,
        to_status=TicketStatus.IN_PROGRESS.value,
        detail={"from": old_status, "to": TicketStatus.IN_PROGRESS.value},
        description=f"{_role}{user_name} 标记工单未解决，打回到处理中" if _role else f"{user_name} 标记工单未解决，打回到处理中",
    )
    # 阶段重置日志
    await OperationLogService.log(
        db=db,
        task_id=task_id,
        op_type=OperationType.UPDATE,
        operator=username,
        operator_name=user_name,
        detail={
            "from_step": old_step_name,
            "to_step": target_step.step_name,
            "curr_step_endtime": endtime.isoformat() if endtime else None,
            "round_reset": 1,
        },
        description=f"{_role}{user_name} 打回重开阶段性处理：从「{target_step.step_name}」重新开始（节点时间 {endtime_label}）" if _role else f"{user_name} 打回重开阶段性处理：从「{target_step.step_name}」重新开始（节点时间 {endtime_label}）",
    )
    await _add_system_comment(
        db, task_id,
        f"{user_name} 标记工单未解决，打回到处理中：阶段性处理从「{target_step.step_name}」重新开始（节点时间 {endtime_label}），等待处理人确认",
        username, token,
    )
    try:
        await ws_broadcast_task_updated(task_id, ticket)
    except Exception:
        pass

    # ── 步骤协商通知：提单人打回，通知处理人侧 ──
    try:
        op_side = _actor_side(ticket, current_user, username)
        step_notify_users = await _build_step_notify_users(db, ticket, op_side, username)
        if step_notify_users:
            action_label = f"工单被打回，重开「{target_step.step_name}」"
            await NotificationUtils.send_step_notification(
                ticket_id=task_id,
                title=ticket.title,
                status_label="工单被打回",
                action_detail=action_label,
                user_names=step_notify_users,
                token=token,
            )
    except Exception as _notify_err:
        logger_task.warning(f"步骤协商通知发送失败 task_id={task_id}: {_notify_err}")

    return await _reload_ticket_with_comments(db, task_id)


@router.post("/{task_id}/resolution-summary")
async def get_resolution_summary(
    task_id: int,
    force: bool = Body(False, embed=True, description="强制重新入队生成（重试场景）"),
    clear: bool = Body(False, embed=True, description="清除已保存的解决方式草稿与生成状态（接单人取消时调用）"),
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """force 启动或重试，clear 取消草稿，普通轮询只读，不增加浏览量。"""
    import logging
    from uuid import uuid4
    from app.models.task import Task

    log = logging.getLogger(__name__)
    query = select(Task).where(Task.id == task_id)
    if force or clear:
        # 与 worker 回写共用行锁，串行化并发点击和取消。
        query = query.with_for_update().execution_options(populate_existing=True)
    ticket = (await db.execute(query)).scalar_one_or_none()
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    meta = dict(ticket.metadata_info or {})
    problem = {"title": ticket.title or "", "description": ticket.description or ""}

    def response(status: str, summary: str = "") -> dict:
        return {"task_id": task_id, "problem": problem, "resolution_summary": summary,
                "has_ai": bool(summary), "status": status}

    state = meta.get("resolution_gen_state")
    summary = meta.get("resolution_summary") or ""
    if state == "confirmed" or (state is None and summary):
        return response("done", summary)
    if state == "done":
        summary = meta.get("resolution_draft") or summary  # 旧版草稿保存在 summary
    if clear:
        for key in ("resolution_draft", "resolution_summary", "resolution_summary_at", "resolution_gen_state",
                    "resolution_requested_at", "resolution_request_id", "resolution_empty_at",
                    "resolution_status", "resolution_claimed", "resolution_claim_token", "resolution_claim_until"):
            meta.pop(key, None)
        ticket.metadata_info = meta
        await db.commit()
        return response("cleared")
    if summary:
        return response("done", summary)

    now = datetime.now(timezone.utc)
    if state == "pending":
        try:
            started = datetime.fromisoformat(meta["resolution_requested_at"])
            # 老版本使用服务器本地时间，新请求使用带时区的 UTC 时间。
            age = (now - started.astimezone(timezone.utc)).total_seconds()
        except (KeyError, ValueError, TypeError):
            age = None
        if age is not None and 0 <= age < 30:
            return response("pending")
        state = "failed"
    if not force:
        return response(state if state in ("empty", "failed") else "idle")

    request_id = uuid4().hex
    meta.update(resolution_gen_state="pending", resolution_requested_at=now.isoformat(),
                resolution_request_id=request_id)
    meta.pop("resolution_empty_at", None)
    for key in ("resolution_claimed", "resolution_claim_token", "resolution_claim_until"):
        meta.pop(key, None)
    # 先持久化请求并释放行锁，Redis 只负责加速唤醒。即使推送失败，扫描也能领取。
    ticket.metadata_info = meta
    try:
        await db.commit()
    except Exception:
        await db.rollback()
        log.exception("[resolution-summary] task_id=%s 保存请求失败", task_id)
        return response("failed")

    try:
        import redis.asyncio as aioredis
        async with aioredis.from_url(
            f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}",
            socket_connect_timeout=2, socket_timeout=2,
        ) as client:
            await asyncio.wait_for(client.lpush(RESOLUTION_WORKER_QUEUE, f"{task_id}:{request_id}"), 3)
        log.info("[resolution-summary] task_id=%s 已入队到 %s", task_id, RESOLUTION_WORKER_QUEUE)
    except Exception as exc:
        log.warning("[resolution-summary] task_id=%s Redis 通知失败，等待数据库扫描: %s", task_id, exc)
    return response("pending")


@router.patch("/{task_id}/assign", response_model=TicketResponse)
async def assign_task(
    task_id: int,
    user_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    # 放开 admin 限制：允许任何已登录用户改派（兜底双工单场景下提单人需将工单派给项目负责人）。
    try:
        username = current_user.get('username', 'system')
        user_name = current_user.get('name', username)
        token = current_user.get('token')

        ticket = await TicketService.assign_ticket(db, task_id, user_id)
        # ── WS 实时广播：工单改派 ──
        try:
            await ws_broadcast_task_updated(task_id, ticket)
        except Exception:
            pass
        if not ticket:
            raise HTTPException(status_code=404, detail="任务未找到")

        # ── 记录改派操作日志 ──
        user_map = await TicketService._get_user_map(token)
        assignee_name = user_map.get(user_id, user_id)
        _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username) if ticket else ""
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.ASSIGN,
            operator=username,
            operator_name=user_name,
            detail={"new_assignee": user_id},
            description=f"{_role}{user_name} 将工单指派给 {assignee_name}" if _role else f"{user_name} 将工单指派给 {assignee_name}",
        )

        # ── 向讨论区添加系统评论 ──
        await _add_system_comment(db, task_id, f"{user_name} 将工单指派给 {assignee_name}", username, token)

        # 工单转派提醒：通知创建人 + 新被指派人
        _op_keys = set(identity_keys(username)) | {None}
        assign_notify_users = [u for u in {ticket.created_by, user_id} if u not in _op_keys]
        await NotificationUtils.send_ticket_reassign_notification(
            ticket_id=task_id,
            title=ticket.title or '',
            project_name=ticket.project_name or '',
            operator=user_name,
            new_assignee=assignee_name,
            deadline_at=ticket.deadline_at,
            user_names=assign_notify_users,
            token=token,
        )

        # _add_system_comment 的 commit 会使 ticket 的 comments 关系过期，
        # 需重新查询以避免 FastAPI 序列化时触发异步外的懒加载（MissingGreenlet）
        return await _reload_ticket_with_comments(db, task_id)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"分配任务失败: {str(e)}")


class CreatorNameUpdate(BaseModel):
    """更新工单创建人姓名请求体。仅更新 users.name，不改变工单 created_by。"""
    name: str


@router.patch("/{task_id}/creator-name", summary="更新工单创建人姓名（仅处理人/管理员可操作）")
async def update_creator_name(
    task_id: int,
    payload: CreatorNameUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """通过工单 created_by 反查用户表并更新其 name；不改变 created_by 本身。

    权限：仅工单处理人（assigned_to）或管理员可操作。创建人姓名为后端从 users 表
    实时解析的派生字段（无独立列），故更新用户 name 后，工单 created_by_name 自动刷新。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    user_name = (current_user.get('name', username) if isinstance(current_user, dict) else username)
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # 仅工单处理人（assigned_to）或有 operate 权限可修改创建人姓名
    if not can_operate:
        _roles = await get_ticket_roles(db, ticket, current_user)
        if not _roles.is_assignee:
            raise HTTPException(status_code=403, detail="仅工单处理人可修改创建人姓名")

    new_name = (payload.name or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="创建人姓名不能为空")

    created_by = getattr(ticket, "created_by", None)
    if not created_by:
        raise HTTPException(status_code=400, detail="工单无创建人，无法更新姓名")

    # created_by 存 users.id；过渡期历史数据可能是 username，两种键都尝试解析
    creator = db_manager.get_user_by_id(created_by) or db_manager.get_user(created_by)
    if not creator:
        raise HTTPException(status_code=404, detail="创建人用户记录不存在")

    success = db_manager.update_user(creator['id'], name=new_name)
    if not success:
        raise HTTPException(status_code=500, detail="更新创建人姓名失败")

    # 操作日志 + 系统评论（与派单/改派一致，记录操作与操作人）
    token = current_user.get('token') or ''
    try:
        _role = get_role_prefix(getattr(ticket, 'created_by', None), getattr(ticket, 'assigned_to', None), username)
        await OperationLogService.log(
            db=db,
            task_id=task_id,
            op_type=OperationType.UPDATE,
            operator=username,
            operator_name=user_name,
            detail={"field": "created_by_name", "new_name": new_name},
            description=f"{_role}{user_name} 将创建人姓名更新为「{new_name}」" if _role else f"{user_name} 将创建人姓名更新为「{new_name}」",
        )
        await _add_system_comment(db, task_id, f"{user_name} 将创建人姓名更新为「{new_name}」", username, token)
    except Exception:
        pass

    return {"name": new_name, "created_by": created_by}


@router.post("/{task_id}/ai-assign")
async def trigger_ai_assignment(
    task_id: int,
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        token = current_user.get('token')
        result = await TicketService.trigger_ai_assignment(task_id, token)
        if result.get("code") == 404:
            raise HTTPException(status_code=404, detail=result.get("message"))
        elif result.get("code") == 500:
            raise HTTPException(status_code=500, detail=result.get("message"))
        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"触发AI分配处理人失败: {str(e)}")


class ReDispatchRequest(BaseModel):
    """重新派单请求体。preferred_assignee 为用户倾向的派单人（username/userId，必填）；remark 为可选备注。"""
    preferred_assignee: str
    remark: Optional[str] = None


async def _step0_hit_blocks_redispatch(db: AsyncSession, ticket) -> Optional[str]:
    """首轮 Step0 已派上指定人则拦截重派（拼音/弱信号/指定多人同样拦截）。

    找不到人已走智能派单：首轮 matched_pref 不是 True，重派倾向人可以生效。
    展示名用首轮实际接单人，避免「张三、李四」只派了李四却提示张三。
    """
    from app.models.task_dispatch_log import TaskDispatchLog
    from app.models.identity import UserDB

    first = (await db.execute(
        select(TaskDispatchLog)
        .where(TaskDispatchLog.task_id == ticket.id)
        .order_by(TaskDispatchLog.dispatch_round.asc())
        .limit(1).with_for_update().execution_options(populate_existing=True)
    )).scalars().first()
    blocked_id = step0_blocks_redispatch(first)
    if not blocked_id:
        return None
    name = (await db.execute(select(UserDB.name).where(UserDB.id == blocked_id))).scalars().first()
    return name or blocked_id


@router.post("/{task_id}/re-dispatch", response_model=TicketResponse)
async def re_dispatch_task(
    task_id: int,
    payload: ReDispatchRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """重新派单：强制工单回到待派单状态，触发 AI 智能派单重新推荐处理人。

    - 可携带用户倾向的派单人（preferred_assignee，users.id），派单流水线会将其作为强加权信号
      （复用 assigner 既有的 preferred_assignee 字段，见 TicketContext.preferred_assignee）。
    - 实现：清空 assigned_to + 状态回 new + 写入 metadata_info.preferred_assignee，
      再向 Redis 发布 usp:new_ticket 事件，由派单 Worker 立即重新派单（发布失败则依赖定时扫描兜底）。
    """
    import logging
    logger = logging.getLogger(__name__)

    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="任务未找到")

    username = actor_username(current_user)
    user_name = (current_user.get('name', username) if isinstance(current_user, dict) else getattr(current_user, "name", username)) or username
    token = current_user.get('token') if isinstance(current_user, dict) else getattr(current_user, "token", None)
    can_operate = has_permission_code(current_user, "backend:tasks:operate")

    # 权限口径对齐 update_task：有 operate 权限 / 提单人 / 处理人 / 被代理人(已确认跟进)
    # customer 收敛为展示用联系人，不再参与权限（决策 6）
    _roles = await get_ticket_roles(db, ticket, current_user)
    if not can_operate and not (_roles.is_assignee or _roles.is_creator or _roles.is_principal):
        raise HTTPException(status_code=403, detail="无权限重新派单此任务")
    dispatchable = {
        TicketStatus.NEW, TicketStatus.IN_PROGRESS, TicketStatus.PENDING,
        TicketStatus.PENDING_REQUESTED, TicketStatus.UNSOLVABLE_REQUESTED,
    }
    if ticket.status not in dispatchable:
        raise HTTPException(status_code=400, detail="当前状态不能重新派单")

    def dispatch_snapshot(row):
        return row.status, row.assigned_to, (row.metadata_info or {}).get("dispatch_version")

    before = dispatch_snapshot(ticket)
    # 派单 Worker 只处理 source='ai' 的工单（manual 系统任务由兜底双工单直接指定处理人，不走 AI 派单），
    # 若允许 manual 工单重派，Worker 永远查不到它，会一直卡在「派单中」。
    if (ticket.source or "") != "ai":
        raise HTTPException(status_code=400, detail="该工单非智能派单工单，无法重新派单")
    preferred = to_user_id((payload.preferred_assignee or "").strip()) or (payload.preferred_assignee or "").strip()
    if not preferred:
        raise HTTPException(status_code=400, detail="请选择倾向处理人")
    remark = (payload.remark or "").strip()

    from uuid import uuid4
    from app.models.task import Task
    # 只在写回阶段锁行，刷新可能已被派单或摘要任务修改的元数据。
    ticket = await db.scalar(select(Task).where(Task.id == task_id).with_for_update()
                             .execution_options(populate_existing=True))
    if not ticket or ticket.status not in dispatchable or ticket.source != "ai":
        raise HTTPException(status_code=409, detail="工单状态已变化，请刷新后重试")

    # 等锁期间可能已转派。直接解析锁内数据，不能复用请求级角色缓存或 ORM 旧关系。
    if not can_operate:
        relation = await ProxyRelationService.get_task_relation(db, task_id, lock=True)
        current_roles = resolve_ticket_roles(ticket, current_user, relation, can_operate=False)
        if not (current_roles.is_assignee or current_roles.is_creator or current_roles.is_principal):
            raise HTTPException(status_code=403, detail="无权限重新派单此任务")

    # 首轮 Step0 已派上指定人：再派仍会被 Step0 盖掉，拦截。
    # 指定人找不到、已走智能派单：允许重派。
    _blocked = await _step0_hit_blocks_redispatch(db, ticket)
    if _blocked:
        raise HTTPException(
            status_code=400,
            detail=f"该工单已指定处理人「{_blocked}」，重新派单不会改变接单人",
        )

    if dispatch_snapshot(ticket) != before:
        raise HTTPException(409, detail="派单状态或处理人已变化，请刷新后重试")

    # 复位前捕获旧值，供操作日志角色判定（复位后 assigned_to 已清空）
    created_by = ticket.created_by
    old_assigned_to = ticket.assigned_to

    # 重置派单状态：清空处理人 + 状态回 new
    ticket.assigned_to = None
    ticket.status = TicketStatus.NEW

    # 写入用户倾向派单人；派单详情已不再写 metadata_info（统一走 task_dispatch_log，见 §4.2/§九-M1），
    # 此处 pop 仅用于清理历史遗留的旧派单元数据（worker 已不再写入这些键）
    meta = dict(ticket.metadata_info or {})
    meta.pop("dispatch_start_version", None)
    meta.pop("dispatch_return_owner", None)
    meta.pop("dispatch_waiting_start", None)
    meta["dispatch_version"] = uuid4().hex
    meta.pop("dispatch_retry_at", None)
    meta["preferred_assignee"] = preferred
    if old_assigned_to:
        meta["prev_assignee"] = old_assigned_to
    if remark:
        meta["preferred_assignee_remark"] = remark
    else:
        meta.pop("preferred_assignee_remark", None)
    for k in ("assignee_name", "assignee_id", "assign_confidence",
              "assign_reasoning", "assign_decision_type", "assigned_at"):
        meta.pop(k, None)
    ticket.metadata_info = meta

    await db.commit()

    # 重置派单清空了处理人 → 旧处理人的待发提醒作废
    NotificationOutboxService.cancel_task_notifications(ticket.id)

    # 触发派单 Worker：向 Redis 发布 usp:new_ticket（与 AI 服务 publish_new_ticket 同通道）
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(
            f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"
        )
        try:
            await r.publish("usp:new_ticket", str(int(task_id)))
        finally:
            await r.aclose()
    except Exception as e:
        logger.warning(f"重新派单发布 Redis 事件失败（将依赖定时扫描兜底）: {e}")

    # 操作日志 + 系统评论
    _role = get_role_prefix(created_by, old_assigned_to, username)
    user_map = await TicketService._get_user_map(token)
    pref_name = user_map.get(preferred, preferred)
    base = f"重新派单，倾向处理人 {pref_name}"
    desc = f"{_role}{user_name} {base}" if _role else f"{user_name} {base}"
    comment_text = f"{user_name} {base}"
    if remark:
        comment_text += f"（备注：{remark}）"
    # 方案 A：默认重派算不准确；若上一轮 preferred 与本次相同 → 倾向人×2，不算不准确
    prev_pref = ""
    try:
        from app.models.task_dispatch_log import TaskDispatchLog
        last_log = (
            await db.execute(
                select(TaskDispatchLog)
                .where(TaskDispatchLog.task_id == int(task_id))
                .order_by(TaskDispatchLog.dispatch_round.desc())
                .limit(1)
            )
        ).scalars().first()
        if last_log is not None:
            prev_pref = str(getattr(last_log, "preferred_id", None) or "").strip()
    except Exception as e:
        logger_task.warning(f"读取上一轮 preferred_id 失败 task_id={task_id}: {e}")
    twice = bool(preferred and prev_pref and preferred == prev_pref)
    redispatch_detail = {
        "preferred_assignee": preferred,
        "remark": remark or None,
        "channel": "redispatch",
        "from_assignee": (old_assigned_to or "").strip() or None,
        "preferred_twice_confirm": twice,
    }
    if twice:
        redispatch_detail["kind_source"] = "preferred_twice"
    else:
        redispatch_detail["redispatch_verdict"] = "inaccurate"
        redispatch_detail["kind_source"] = "scheme_a_auto"
        redispatch_detail["learn_at"] = datetime.utcnow().isoformat() + "Z"

    await OperationLogService.log(
        db=db,
        task_id=task_id,
        op_type=OperationType.REASSIGN,
        operator=username,
        operator_name=user_name,
        detail=redispatch_detail,
        description=desc,
    )
    await _add_system_comment(db, task_id, comment_text, username, token)

    return await _reload_ticket_with_comments(db, task_id)


@router.get("/{task_id}/operation-logs", response_model=List[dict])
async def get_task_operation_logs(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    """获取工单操作日志列表（按时间倒序）"""
    try:
        logs = await OperationLogService.list_by_task(db, task_id)

        # 操作日志保留审计原文，响应只展示仍然公开的评论预览。
        # 旧日志无 comment_id，仅在同一作者的公开正文仍匹配时保留预览。
        public_ids = set()
        public_previews = set()
        if any(log.operation_type == OperationType.COMMENT for log in logs):
            from app.models.task import TaskComment
            rows = await db.execute(select(
                TaskComment.id, TaskComment.created_by, func.substr(TaskComment.content, 1, 101)
            ).where(TaskComment.task_id == task_id, TaskComment.is_public.is_(True)))
            for cid, author, text in rows:
                public_ids.add(cid)
                text = (text or "").strip()
                if text:
                    public_previews.add((author, text[:100] + ("..." if len(text) > 100 else "")))

        # 转换为前端需要的格式
        result = []
        for log in logs:
            description = log.description
            if log.operation_type == OperationType.COMMENT:
                cid = log.detail.get("comment_id") if isinstance(log.detail, dict) else None
                if cid is not None:
                    visible = cid in public_ids
                else:
                    visible = "添加了" in (description or "") and "评论" not in (description or "")
                    for marker in ("添加了评论：", "并附带评论 "):
                        _, sep, preview = (description or "").partition(marker)
                        if sep:
                            visible = (log.operator, preview) in public_previews
                            break
                if not visible:
                    description = "添加了评论"
            result.append({
                "id": log.id,
                "task_id": log.task_id,
                "operation_type": log.operation_type.value if hasattr(log.operation_type, 'value') else str(log.operation_type),
                "operator": log.operator,
                "operator_name": log.operator_name,
                "to_status": log.to_status,
                "detail": log.detail,
                "description": description,
                "created_at": log.created_at.isoformat() if log.created_at else None,
                "ended_at": log.ended_at.isoformat() if log.ended_at else None,
                "duration_seconds": log.duration_seconds,
            })
        return result
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"获取工单操作日志失败: task_id={task_id}, error={str(e)}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"获取工单操作日志失败: {str(e)}")


class ViewEndRequest(BaseModel):
    duration_seconds: int


@router.post("/{task_id}/view-end")
async def report_view_duration(
    task_id: int,
    payload: ViewEndRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """回传用户查看工单的停留时长。

    前端在用户离开页面（pagehide / visibilitychange→hidden / 组件卸载）时调用，
    将累计的可见停留秒数回传给后端，后端累加到最近一条 VIEW 操作记录上。
    使用 JWT 中的 sub 作为操作人标识，与查看记录创建时的去重逻辑一致。
    """
    import logging
    logger = logging.getLogger(__name__)

    auth_header = request.headers.get("Authorization")
    token = auth_header[7:] if auth_header and auth_header.startswith("Bearer ") else None
    if not token:
        raise HTTPException(status_code=401, detail="未授权")

    try:
        from app.core.security import decode_token
        payload_jwt = decode_token(token)
        username = payload_jwt.get("sub") if payload_jwt else None
        if not username:
            raise HTTPException(status_code=401, detail="无效的令牌")
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"view-end token decode failed: {e}")
        raise HTTPException(status_code=401, detail="令牌解析失败")

    duration = int(payload.duration_seconds or 0)
    ok = await OperationLogService.update_view_duration(
        db=db,
        task_id=task_id,
        username=username,
        duration_seconds=duration,
    )
    return {"ok": ok, "duration_seconds": duration}


@router.post("/comments/attachments")
async def upload_comment_attachment(
    file: UploadFile = File(...),
    temp_id: str = Form(...),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        file_bytes = await file.read()

        bucket_name = settings.COMMENT_BUCKET
        object_name = f"{temp_id}/{file.filename}"
        object_path = f"{bucket_name}/{object_name}"

        success = minio_client.upload_bytes(
            file_bytes=file_bytes,
            object_path=object_path,
            content_type=file.content_type
        )

        if not success:
            raise HTTPException(status_code=500, detail="上传附件失败")

        if temp_id not in comment_attachment_map:
            comment_attachment_map[temp_id] = []
        comment_attachment_map[temp_id].append(object_path)

        # ORS-1035：图片后台 VLM 打标（字节在手，不重读 MinIO；失败静默）。
        # 描述落 _COMMENT_IMAGE_DESC，评论落库时写回 attachments JSON，
        # 供讨论摘要/归档初稿等文本消费方使用。
        if _is_image_filename(file.filename or ""):
            _schedule_comment_image_describe(object_path, file_bytes)

        # 返回 object_path，前端可直接透传给建单接口的 attachments 字段，
        # 无需依赖进程内存 comment_attachment_map 的 temp_id 解析（跨进程/重启更稳）。
        return {"message": "上传附件成功", "object_path": object_path}
    except Exception as e:
        import logging
        logging.getLogger(__name__).error(
            f"[attach-upload] 上传附件失败 temp_id={temp_id} filename={getattr(file, 'filename', '?')} bucket={settings.COMMENT_BUCKET}",
            exc_info=True,
        )
        raise HTTPException(status_code=500, detail=f"上传附件失败: {str(e)}")


@router.post("/comments/attachments/delete")
async def delete_comment_attachment(
        temp_id: str = Form(...),
        file_name: str = Form(...),
        current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        bucket_name = settings.COMMENT_BUCKET
        object_name = f"{temp_id}/{file_name}"
        object_path = f"{bucket_name}/{object_name}"

        if temp_id in comment_attachment_map:
            if object_path in comment_attachment_map[temp_id]:
                comment_attachment_map[temp_id].remove(object_path)
                if len(comment_attachment_map[temp_id]) == 0:
                    del comment_attachment_map[temp_id]

        success = minio_client.delete_file(object_path)

        if not success:
            raise HTTPException(status_code=500, detail="删除附件失败")

        return {"message": "删除附件成功"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"删除附件失败: {str(e)}")


@router.post("/cuiban-notification")
async def send_cuiban_notification(
    notification_data: TicketCuibanNotification,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    try:
        ticket_id = notification_data.ticket_id
        notify_type = notification_data.notify_type
        assigned_to = notification_data.assigned_to

        if ticket_id:
            ticket = await TicketService.get_ticket_by_id(db, ticket_id)
            if not ticket:
                raise HTTPException(status_code=404, detail="任务未找到")

            # 通知目标：优先用前端传的 assigned_to（用户选择），其次用工单的 assigned_to
            target_user = notification_data.assigned_to or ticket.assigned_to
            if not target_user:
                raise HTTPException(status_code=400, detail="请选择通知对象")

            user_names = [target_user]

            if notification_data.to_admin:
                user_names.extend(['wechat_oM1WF6jUTn', 'wechat_oM1WF6hHVK'])

            # ── 工作时间排程分流 ──────────────────────────────
            # 逾期/临期等「系统自动提醒」不即时推送，改按各接收人所在时区的工作时间排程；
            # 人工催办、@提醒、状态变更等实时性强的类型，以及管理员 force 的紧急通知，仍立即发。
            force = bool(notification_data.force)
            if force and "admin" not in (current_user.get('permissions') or []):
                raise HTTPException(status_code=403, detail="仅管理员可强制立即发送")

            if not force and WorkingTimeService.should_schedule(notify_type):
                scheduled = []
                seen = set()
                for recipient in user_names:
                    if not recipient or recipient in seen:
                        continue
                    seen.add(recipient)
                    scheduled.append(
                        NotificationOutboxService.schedule(
                            notify_type=notify_type,
                            recipient_id=recipient,
                            task_id=ticket_id,
                            deadline_at=ticket.deadline_at,
                            occurrence=notification_data.occurrence,
                        )
                    )
                return {
                    "code": 200,
                    "message": "通知已按接收人工作时间排程",
                    "scheduled": scheduled,
                }

            yuqi_day = ""
            if ticket.deadline_at:
                # 统一按 UTC 比较：deadline_at 存的是 UTC，本地 naive now 会差一个时区
                deadline_utc = WorkingTimeService.to_utc(ticket.deadline_at)
                if WorkingTimeService.now_utc() > deadline_utc:
                    yuqi_seconds = (WorkingTimeService.now_utc() - deadline_utc).total_seconds()
                    yuqi_days = yuqi_seconds / (24 * 3600)
                    yuqi_day = f"{yuqi_days:.0f}"

            token = current_user.get('token')
            user_map = await TicketService._get_user_map(token)
            assigned_name = user_map.get(target_user, target_user)

            result = await NotificationUtils.send_ticket_cuiban_notification(
                ticket_id=ticket_id,
                notify_type=notify_type,
                project_name=ticket.project_name or "",
                ticket_name=ticket.title or "",
                assigned_name=assigned_name,
                deadline_at=ticket.deadline_at,
                create_at=ticket.created_at,
                user_names=user_names,
                token=token,
                yuqi_day=yuqi_day,
                # 模板时间按目标接收人时区渲染（多接收人共用目标用户的时区）
                tz_name=(WorkingTimeService.get_user_context(target_user) or {}).get("timezone"),
            )

        else:
            # 无 ticket_id 的分支原本按「每日统计」用模板 2，但该模板实为「工单处理结果通知」，
            # 字段语义不符，且当前无调用方。这里直接拒绝，避免发出空模板或错配内容。
            raise HTTPException(status_code=400, detail="缺少 ticket_id：统计类通知暂不支持")

        return result
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"发送催办通知失败: {str(e)}")


@router.post("/ticket-create-notification")
async def send_ticket_create_notification(
    body: TicketCreateNotificationRequest,
    db: AsyncSession = Depends(get_db),
    _: str = Depends(verify_sync_api_key),
):
    """新建工单通知（内部接口，供 AI 派单服务调用）。

    调用方仅传入 task_id（+ 可选 operator），后端按 task_id 查询完整工单后，
    组装标题/项目/截止时间/受理人等字段，向受理人发起「新建工单」通知。
    鉴权走 X-API-Key（与用户 JWT 分离），需与后端 HELPDESK_SYNC_API_KEY 一致。
    """
    import logging
    logger = logging.getLogger(__name__)
    try:
        ticket = await TicketService.get_ticket_by_id(db, body.task_id)
        if not ticket:
            raise HTTPException(status_code=404, detail="工单不存在")
        if not ticket.assigned_to:
            raise HTTPException(status_code=400, detail="工单尚未指派受理人，无法发送新建通知")

        # 派单人 = 工单创建人（发起人），从 created_by 转换为用户名
        user_map = await TicketService._get_user_map(None)
        operator = user_map.get(ticket.created_by, ticket.created_by)

        # 知识补充单：编号位用 kb-n、项目位用「知识补充」（自动派单补发通知也一致）
        number_label, project_label = _kb_supplement_notify_labels(ticket)

        result = await NotificationUtils.send_ticket_create_notification(
            ticket_id=ticket.id,
            title=ticket.title or "",
            project_name=project_label or ticket.project_name or "",
            operator=operator,
            deadline_at=ticket.deadline_at,
            user_names=[ticket.assigned_to],
            token=None,
            number_label=number_label,
        )
        logger.info(f"新建工单通知已发送: task_id={body.task_id}, assignee={ticket.assigned_to}, operator={operator}")
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"发送新建工单通知失败 task_id={body.task_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"发送新建工单通知失败: {str(e)}")


@router.post("/robot-alarm-notification")
async def send_robot_alarm_notification(
    body: RobotAlarmNotificationRequest,
    key: str = Depends(verify_robot_alarm_api_key),
):
    """设备报警提醒对外接口（供内部其他后端服务调用）。

    调用方直接传入报警字段，后端按 template.yaml 模板 10 组装后发送微信模板消息。
    鉴权仿企业微信 webhook，URL 携带 ?key=，需与后端 ROBOT_ALARM_API_KEY 一致。

    模板字段顺序：[报警机型, 设备编号, 报警原因, 告警级别, 告警时间]

    收件人解析（重要）：
      - `project_code` 实际是 `project.id`，先据此查 user_project_roles 拿到项目全部关联用户。
      - `users` 列表传入的不是 user.username，而是 user.external_credentials.usp.username 值；
        后端将 `users` 与项目成员的 usp.username 比对，命中者用其真实 user.username 发通知。
      - 未命中项目成员的入参会被丢弃（防止跨项目越权通知），并记录 warning 日志。
      - 全部未命中或项目无成员 → 400。
    """
    import logging
    logger = logging.getLogger(__name__)
    try:
        if not body.users:
            raise HTTPException(status_code=400, detail="users 不能为空")

        # 1. 通过 project_id (= project_code) 查询项目成员，含 external_credentials
        members = await run_in_threadpool(
            IdentityService.get_project_members,
            body.project_code,
            True,  # include_usp=True
        )
        if not members:
            raise HTTPException(
                status_code=404,
                detail=f"项目 {body.project_code} 无关联成员或项目不存在",
            )

        # 2. 构建 usp_username -> user.username 映射（仅项目成员）
        usp_to_username: Dict[str, str] = {}
        for m in members:
            ext = m.get("external_credentials") or {}
            if not isinstance(ext, dict):
                continue
            usp_username = (ext.get("usp") or {}).get("username") or ""
            usp_username = usp_username.strip()
            if usp_username and m.get("username"):
                usp_to_username[usp_username] = m["username"]

        # 3. 比对入参 users 与项目成员，得到真实通知目标 username
        requested = [u.strip() for u in body.users if u and u.strip()]
        recipients: List[str] = []
        unmatched: List[str] = []
        seen: set = set()
        for usp_name in requested:
            real_username = usp_to_username.get(usp_name)
            if real_username and real_username not in seen:
                seen.add(real_username)
                recipients.append(real_username)
            else:
                unmatched.append(usp_name)

        if unmatched:
            logger.warning(
                f"设备报警通知: project_code={body.project_code} 存在未匹配项目成员的入参 users={unmatched}，已丢弃"
            )

        if not recipients:
            raise HTTPException(
                status_code=400,
                detail=f"users 中无任何值匹配项目 {body.project_code} 成员的 external_credentials.usp.username",
            )

        # 4. 发送通知（传入真实 username，send_robot_alarm_notification 内部经 to_usernames 再归一）
        result = await NotificationUtils.send_robot_alarm_notification(
            robot_type=body.robot_type,
            robot_id=body.robot_id,
            content=body.content,
            level=body.level,
            start_time=body.start_time,
            user_names=recipients,
            token=None,
            project_code=body.project_code,
        )
        logger.info(
            f"设备报警通知已发送: project_code={body.project_code}, robot_type={body.robot_type}, "
            f"robot_id={body.robot_id}, level={body.level}, recipients={recipients}, unmatched={unmatched}"
        )
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"发送设备报警通知失败 project_code={body.project_code}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"发送设备报警通知失败: {str(e)}")


@router.post("/{task_id}/internal/broadcast-comment")
async def internal_broadcast_comment(
    task_id: int,
    comment_id: int = Body(..., embed=True),
    _: str = Depends(verify_sync_api_key),
):
    """AI 服务写库后回调：把指定评论实时广播到 WS 房间（跨进程 pub-sub）。

    AI 服务是独立进程，持有 DB 连接但不持有后端 WS 连接；故它在 task_comments 写库后
    best-effort 回调此端点，由后端按 comment_id 加载评论并广播 comment.created，
    使在线客户端实时上屏 AI 回复（讨论/摘要/诊断）。
    鉴权走 X-API-Key（与用户 JWT 分离），需与后端 HELPDESK_SYNC_API_KEY 一致。
    """
    from app.models.task import TaskComment
    from app.core.db import SessionLocal
    db = SessionLocal()
    try:
        comment = db.get(TaskComment, comment_id)
    finally:
        db.close()
    if not comment or comment.task_id != task_id:
        raise HTTPException(status_code=404, detail="评论不存在")
    await ws_broadcast_comment("comment.created", task_id, comment)
    return {"code": 0, "message": "broadcasted"}


@router.get("/attachments/download")
async def download_attachment(
    path: str = Query(..., description="MinIO 对象路径，如 bucket/object_key"),
    filename: Optional[str] = Query(None, description="下载时的文件名"),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token)
):
    """代理下载 MinIO 文件：从 MinIO 读取文件流，通过后端返回给前端下载。

    支持任意格式下载；查找策略：
    1) 严格按存储路径 bucket/object 查找；
    2) 跨已知 bucket 兜底（同一 object 名可能落在不同 bucket）；
    3) 对 object 名做 URL 编码后再试一次（兼容个别上传把中文名编码存储的情况）。
    不再静默吞掉 S3Error，便于定位 404。
    """
    import logging
    from fastapi.responses import StreamingResponse
    from io import BytesIO
    from urllib.parse import unquote, quote
    import os

    logger = logging.getLogger(__name__)

    # 二进制 / 办公 / 压缩等无法在浏览器内联渲染的格式：强制 octet-stream，
    # 避免浏览器把压缩包等当「文档」尝试渲染（控制台 "interpreted as Document" 警告）而走下载。
    BINARY_EXTS = {
        '.zip', '.bz2', '.gz', '.tar', '.tgz', '.rar', '.7z', '.xz',
        '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx',
        '.exe', '.dmg', '.apk', '.bin', '.iso',
    }

    try:
        decoded_path = unquote(path)

        if decoded_path.startswith('http://') or decoded_path.startswith('https://'):
            from urllib.parse import urlparse
            parsed = urlparse(decoded_path)
            decoded_path = parsed.path.lstrip('/')

        parts = decoded_path.split('/', 1)
        if len(parts) != 2:
            raise HTTPException(status_code=400, detail=f"无效的文件路径: {path}")

        bucket_name, object_name = parts
        download_name = filename or os.path.basename(object_name)
        encoded_name = f"UTF-8''{quote(download_name)}"

        known_buckets = [settings.MINIO_BUCKET, settings.COMMENT_BUCKET, settings.FILE_IMAGES]

        # 候选 (bucket, object) 组合：严格路径 → 跨 bucket 兜底 → 编码 object 名再各试一次
        candidates = [(bucket_name, object_name)]
        for b in known_buckets:
            candidates.append((b, object_name))
        candidates.append((bucket_name, quote(object_name)))
        for b in known_buckets:
            candidates.append((b, quote(object_name)))

        last_err: Optional[Exception] = None
        for bucket, obj in candidates:
            try:
                if not minio_client.check_bucket_exists(bucket):
                    continue

                stat = minio_client.get_file_info(f"{bucket}/{obj}")
                if not stat:
                    continue

                data = minio_client.client.get_object(bucket, obj)
                file_data = data.read()
                data.close()

                ext = os.path.splitext(download_name)[1].lower()
                if ext in BINARY_EXTS:
                    media_type = 'application/octet-stream'
                elif ext == '.pdf':
                    media_type = 'application/pdf'
                elif ext == '.json':
                    media_type = 'application/json'
                else:
                    media_type = stat.content_type or 'application/octet-stream'

                return StreamingResponse(
                    BytesIO(file_data),
                    media_type=media_type,
                    headers={
                        'Content-Disposition': f"attachment; filename*={encoded_name}",
                        'Content-Length': str(len(file_data)),
                        'Access-Control-Expose-Headers': 'Content-Disposition',
                        'Cache-Control': 'no-store',
                    }
                )
            except HTTPException:
                raise
            except Exception as e:  # noqa: BLE001 - 记录真实原因而非静默跳过
                last_err = e
                logger.warning('[attachments/download] 候选 (%s/%s) 失败: %s', bucket, obj, e)
                continue

        detail = f"文件不存在: {bucket_name}/{object_name}"
        if last_err:
            detail += f"（末次错误: {last_err}）"
        raise HTTPException(status_code=404, detail=detail)

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"下载文件失败: {str(e)}")


# ==================== 工单关联（task_relations） ====================


async def _check_relation_block(
    db: AsyncSession,
    task_id: int,
    current_status: TicketStatus,
    target_status: TicketStatus,
    policies: Optional[Dict[str, Any]] = None,
) -> List[BlockedTaskInfo]:
    """检查工单状态变更是否被前置工单或子任务阻塞（受 system_config 动态开关控制）。

    阻塞规则（默认值，可由管理员页面在线开关）：
      - in_progress → resolved：所有 predecessor 前置工单需已完成（resolved/closed）
      - resolved → closed：上述前置校验 + subtask 子工单需已完成（resolved/closed/canceled）

    policies: 可选，预加载的策略字典（避免每次查 DB）。若为 None 会自动从 system_config 读取。

    返回空列表表示无阻塞；返回 BlockedTaskInfo 列表表示被阻塞的工单清单。
    """
    blocked: List[BlockedTaskInfo] = []

    # 延迟读取配置
    if policies is None:
        try:
            policies = await get_all_policies(db)
        except Exception:
            # 配置读取失败时，退化为保守策略（默认全部开启阻塞）
            policies = {
                "block_predecessor_on_resolved": True,
                "block_predecessor_on_closed": True,
                "block_subtask_on_resolved": False,
                "block_subtask_on_closed": False,
            }

    # ── 前置工单阻塞 ──
    need_predecessor_check = (
        (target_status == TicketStatus.RESOLVED and policies.get("block_predecessor_on_resolved", True))
        or (target_status == TicketStatus.CLOSED and policies.get("block_predecessor_on_closed", True))
    )
    if need_predecessor_check:
        result = await db.execute(
            select(TaskRelation, Task).join(Task, Task.id == TaskRelation.target_task_id)
            .where(
                TaskRelation.source_task_id == task_id,
                TaskRelation.relation_type == RelationType.PREDECESSOR,
            )
        )
        for rel, pred_task in result.unique().all():
            pred_status = pred_task.status.value if hasattr(pred_task.status, 'value') else str(pred_task.status)
            if pred_status not in ('resolved', 'closed'):
                blocked.append(BlockedTaskInfo(
                    task_id=pred_task.id,
                    title=pred_task.title,
                    status=pred_status,
                    reason='predecessor',
                ))

    # ── 子工单阻塞（默认关闭：弱关联不阻塞任何状态流转） ──
    need_subtask_check = (
        (target_status == TicketStatus.RESOLVED and policies.get("block_subtask_on_resolved", False))
        or (target_status == TicketStatus.CLOSED and policies.get("block_subtask_on_closed", False))
    )
    if need_subtask_check:
        result = await db.execute(
            select(TaskRelation, Task).join(Task, Task.id == TaskRelation.target_task_id)
            .where(
                TaskRelation.source_task_id == task_id,
                TaskRelation.relation_type == RelationType.SUBTASK,
            )
        )
        for rel, sub_task in result.unique().all():
            sub_status = sub_task.status.value if hasattr(sub_task.status, 'value') else str(sub_task.status)
            if sub_status not in ('resolved', 'closed', 'canceled'):
                blocked.append(BlockedTaskInfo(
                    task_id=sub_task.id,
                    title=sub_task.title,
                    status=sub_status,
                    reason='subtask',
                ))

    return blocked


async def _sync_duplicate_status(
    db: AsyncSession,
    source_task_id: int,
    new_status: TicketStatus,
    actor_name: str,
    policies: Optional[Dict[str, Any]] = None,
    token: str = "",
    resolution_summary: Optional[str] = None,
) -> int:
    """将 source_task 的状态同步给所有 DUPLICATE 关联网单（一跳）。

    只有当 policies.duplicate_status_sync_enabled = true 时才执行。
    使用 session-level skip_sync 上下文变量防止 A→B→A 循环。
    每个被同步的工单都会写入操作日志 + 系统评论，并广播 WS。
    RESOLVED 状态会携带 resolution_summary（优先用传入值，否则用默认提示）。

    返回被同步的工单数。
    """
    if policies is None:
        try:
            policies = await get_all_policies(db)
        except Exception:
            return 0

    if not policies.get("duplicate_status_sync_enabled", False):
        return 0

    # ── 单次 SQL 查询：只取与 source_task_id 有 DUPLICATE 关系的一跳 ──
    from sqlalchemy import or_, and_
    stmt = (
        select(TaskRelation, Task)
        .join(
            Task,
            or_(
                and_(TaskRelation.source_task_id == source_task_id, Task.id == TaskRelation.target_task_id),
                and_(TaskRelation.target_task_id == source_task_id, Task.id == TaskRelation.source_task_id),
            ),
        )
        .where(
            TaskRelation.relation_type == RelationType.DUPLICATE,
            or_(
                TaskRelation.source_task_id == source_task_id,
                TaskRelation.target_task_id == source_task_id,
            ),
        )
    )
    result = await db.execute(stmt)

    targets: Dict[int, Task] = {}
    for rel, t in result.unique().all():
        if t and t.id != source_task_id and t.source != "learning_review":
            targets[t.id] = t

    if not targets:
        return 0

    new_status_val = new_status.value if hasattr(new_status, 'value') else str(new_status)

    synced_count = 0
    for tid, target_task in targets.items():
        if target_task.status == new_status:
            continue

        old_status_val = target_task.status.value if hasattr(target_task.status, 'value') else str(target_task.status)

        if new_status in (TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.ARCHIVED):
            from app.modules.admin.services.usp_release_binding import paired, ticket_version
            if ticket_version(target_task) and await db.run_sync(paired, target_task):
                continue

        # 直接 ORM 更新状态——跳过 update_task_status 的额外校验（管理员显式开启的策略）
        target_task.status = new_status
        synced_count += 1

        # 写操作日志
        await OperationLogService.log(
            db=db,
            task_id=tid,
            op_type=OperationType.STATUS_CHANGE,
            operator=actor_name,
            operator_name=actor_name,
            to_status=new_status_val,
            detail={
                "from": old_status_val,
                "to": new_status_val,
                "synced_from": source_task_id,
                "sync_type": "duplicate",
            },
            description=f"{actor_name} 将工单状态变更为「{STATUS_LABEL.get(new_status_val, new_status_val)}」（重复工单同步）",
        )

        # 加系统评论（让被同步工单的讨论区也留痕）
        await _add_system_comment(
            db, tid,
            f"状态变更为「{STATUS_LABEL.get(new_status_val, new_status_val)}」——来自工单 #{source_task_id} 的重复同步",
            actor_name, token,
        )

    if synced_count > 0:
        await db.commit()

        # 同步到的状态可能是终态 → 取消被同步工单尚未发出的提醒
        if new_status in (TaskStatus.RESOLVED, TaskStatus.CLOSED, TaskStatus.ARCHIVED, TaskStatus.CANCELED):
            for tid in list(targets.keys()):
                NotificationOutboxService.cancel_task_notifications(tid)

        # 广播 WS
        for tid in list(targets.keys()):
            try:
                await ws_broadcast_task_updated(tid)
            except Exception:
                pass

    return synced_count


async def _has_cycle(db: AsyncSession, source_id: int, target_id: int) -> bool:
    """DFS 检测 predecessor 关系是否成环：若从 target_id 出发沿 predecessor 边能回到 source_id，则成环。"""
    adj: Dict[int, List[int]] = {}
    all_result = await db.execute(
        select(TaskRelation.source_task_id, TaskRelation.target_task_id).where(
            TaskRelation.relation_type == RelationType.PREDECESSOR
        )
    )
    for s, t in all_result.all():
        adj.setdefault(s, []).append(t)

    # DFS 从 target_id 出发，看能否到达 source_id
    visited = set()
    stack = [target_id]
    while stack:
        node = stack.pop()
        if node == source_id:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(adj.get(node, []))
    return False


# ── 关系树查询 ──

class RelationTreeNode(BaseModel):
    """关系树节点（一个工单的概要）"""
    id: int
    title: str
    status: str
    created_by_name: Optional[str] = None
    assigned_to_name: Optional[str] = None


class RelationTreeEdge(BaseModel):
    """关系树边（两个节点间的关系）"""
    source: int
    target: int
    relation_type: RelationType


class RelationTreeResponse(BaseModel):
    """关系树响应

    root_id:    渲染根节点（subtask 树最顶层的父工单）
    current_id: 用户实际打开的工单（用于前端高亮「当前」标签）
    nodes:      所有可达节点
    edges:      所有可达边
    """
    root_id: int
    current_id: int
    nodes: List[RelationTreeNode]
    edges: List[RelationTreeEdge]


async def _collect_relation_tree(
    db: AsyncSession,
    root_id: int,
    max_depth: int = 8,
) -> RelationTreeResponse:
    """从 root_id 出发，沿 subtask（向下）、predecessor（向上）、duplicate（平级）
    三个方向 BFS 遍历，收集所有可达节点和边。

    防环：visited 集合避免重复；subtask 不会成环（一个子任务只挂一个父）；
    predecessor 已有建关系时的成环校验，这里 BFS 也会兜底。
    """
    # 一次查出全表关系（数据量小，O(N) 可接受）
    result = await db.execute(select(TaskRelation))
    all_rels = result.scalars().all()

    # 构建邻接表：按关系类型分组
    # subtask: source(父) → [target(子)]，同时反向建 parent 映射
    # predecessor: source → [target(前置)]
    # duplicate: source ↔ target
    subtask_children: Dict[int, List[int]] = {}
    subtask_parent: Dict[int, int] = {}          # key=子, value=父
    predecessor_of: Dict[int, List[int]] = {}   # key=工单, value=它的前置工单IDs
    predecessor_dependents: Dict[int, List[int]] = {}  # key=前置工单, value=依赖它的工单IDs（反向）
    duplicate_with: Dict[int, set] = {}           # key=工单, value=重复工单IDs
    all_task_ids: set = {root_id}
    for rel in all_rels:
        if rel.relation_type == RelationType.SUBTASK:
            subtask_children.setdefault(rel.source_task_id, []).append(rel.target_task_id)
            subtask_parent[rel.target_task_id] = rel.source_task_id
            all_task_ids.add(rel.source_task_id)
            all_task_ids.add(rel.target_task_id)
        elif rel.relation_type == RelationType.PREDECESSOR:
            predecessor_of.setdefault(rel.source_task_id, []).append(rel.target_task_id)
            predecessor_dependents.setdefault(rel.target_task_id, []).append(rel.source_task_id)
            all_task_ids.add(rel.source_task_id)
            all_task_ids.add(rel.target_task_id)
        elif rel.relation_type == RelationType.DUPLICATE:
            duplicate_with.setdefault(rel.source_task_id, set()).add(rel.target_task_id)
            duplicate_with.setdefault(rel.target_task_id, set()).add(rel.source_task_id)
            all_task_ids.add(rel.source_task_id)
            all_task_ids.add(rel.target_task_id)

    # 向上追溯真正的 subtask 根节点（确保渲染从最顶层父工单开始）
    render_root_id = root_id
    _seen: set = set()
    while render_root_id in subtask_parent and render_root_id not in _seen:
        _seen.add(render_root_id)
        render_root_id = subtask_parent[render_root_id]

    # BFS：从 render_root_id（真正的 subtask 根）出发，沿三个方向遍历
    visited: set = set()
    queue: List[tuple] = [(render_root_id, 0)]
    visited.add(render_root_id)
    reachable: set = {render_root_id, root_id}  # root_id（当前工单）也必须在内

    while queue:
        current, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        # subtask：向下遍历子节点
        for child_id in subtask_children.get(current, []):
            reachable.add(child_id)
            if child_id not in visited:
                visited.add(child_id)
                queue.append((child_id, depth + 1))
        # subtask 反向：向上遍历父节点（当 BFS 从非根节点进入子树时补全祖先）
        if current in subtask_parent:
            parent_id = subtask_parent[current]
            reachable.add(parent_id)
            if parent_id not in visited:
                visited.add(parent_id)
                queue.append((parent_id, depth + 1))
        for pred_id in predecessor_of.get(current, []):
            reachable.add(pred_id)
            if pred_id not in visited:
                visited.add(pred_id)
                queue.append((pred_id, depth + 1))
        # 反向：谁依赖 current 作为前置（dependents）
        for dep_id in predecessor_dependents.get(current, []):
            reachable.add(dep_id)
            if dep_id not in visited:
                visited.add(dep_id)
                queue.append((dep_id, depth + 1))
        for dup_id in duplicate_with.get(current, set()):
            reachable.add(dup_id)
            if dup_id not in visited:
                visited.add(dup_id)
                queue.append((dup_id, depth + 1))

    # BFS 结束后，在 reachable 内部重新确定真正的 subtask 根节点
    # （之前的 render_root_id 只从当前工单向上追溯，可能没追溯到真正的根）
    has_subtask = any(
        t in subtask_children or t in subtask_parent
        for t in reachable
    )
    if has_subtask:
        # reachable 中有 subtask 关系：找"不在 subtask_parent 里，但有 subtask 子节点"的节点
        subtask_roots = [
            t for t in reachable
            if t not in subtask_parent and subtask_children.get(t)
        ]
        if subtask_roots:
            render_root_id = min(subtask_roots)  # 多个根时选 ID 最小的（稳定）

    if not reachable:
        reachable = {root_id}
    task_result = await db.execute(
        select(Task).where(Task.id.in_(reachable))
    )
    task_map: Dict[int, Task] = {t.id: t for t in task_result.scalars().all()}

    # 构建 nodes
    nodes: List[RelationTreeNode] = []
    for tid in sorted(reachable):
        t = task_map.get(tid)
        if not t:
            continue
        status_val = t.status.value if hasattr(t.status, 'value') else str(t.status)
        nodes.append(RelationTreeNode(
            id=t.id,
            title=t.title,
            status=status_val,
            created_by_name=t.created_by_name if hasattr(t, 'created_by_name') else None,
            assigned_to_name=t.assigned_to_name if hasattr(t, 'assigned_to_name') else None,
        ))

    # 构建 edges（只保留两端都在 reachable 内的边）
    edges: List[RelationTreeEdge] = []
    for rel in all_rels:
        if rel.source_task_id in reachable and rel.target_task_id in reachable:
            edges.append(RelationTreeEdge(
                source=rel.source_task_id,
                target=rel.target_task_id,
                relation_type=rel.relation_type,
            ))

    return RelationTreeResponse(root_id=render_root_id, current_id=root_id, nodes=nodes, edges=edges)


@router.get("/{task_id}/relations/tree", response_model=RelationTreeResponse)
async def get_task_relation_tree(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
    max_depth: int = Query(8, ge=1, le=20, description="BFS 遍历深度上限"),
):
    """获取工单的完整关系树（从当前工单出发，BFS 遍历 subtask/predecessor/duplicate 三个方向）"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")
    return await _collect_relation_tree(db, task_id, max_depth=max_depth)


@router.get("/{task_id}/relations", response_model=List[TaskRelationResponse])
async def get_task_relations(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """获取工单的所有关联（双向：当前工单作为 source 或 target 的关系）"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    # 查询双向关系
    result = await db.execute(
        select(TaskRelation, Task).outerjoin(
            Task, Task.id == TaskRelation.target_task_id
        ).where(
            (TaskRelation.source_task_id == task_id) | (TaskRelation.target_task_id == task_id)
        )
    )

    relations: List[TaskRelationResponse] = []
    for rel, target in result.unique().all():
        # 加载 source 侧工单（若当前工单是 target）
        source = None
        if rel.source_task_id != task_id:
            from sqlalchemy import select as _sel
            src_result = await db.execute(_sel(Task).where(Task.id == rel.source_task_id))
            source = src_result.scalar_one_or_none()

        # 加载 target 侧工单（若当前工单是 source）
        target_info = None
        if rel.target_task_id != task_id and target:
            target_info = target

        relations.append(TaskRelationResponse(
            id=rel.id,
            source_task_id=rel.source_task_id,
            target_task_id=rel.target_task_id,
            relation_type=rel.relation_type,
            created_by=rel.created_by,
            created_at=rel.created_at,
            target=TaskRelationBrief.model_validate(target_info) if target_info else None,
            source=TaskRelationBrief.model_validate(source) if source else None,
        ))

    return relations


@router.post("/{task_id}/relations", response_model=TaskRelationResponse)
async def create_task_relation(
    task_id: int,
    body: TaskRelationCreate,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """创建工单关联"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    # 权限：独立权限码
    if not has_permission_code(current_user, 'backend:tasks:relation'):
        raise HTTPException(status_code=403, detail="无权限创建工单关联")

    # 校验目标工单存在
    target_ticket = await TicketService.get_ticket_by_id(db, body.target_task_id)
    if not target_ticket:
        raise HTTPException(status_code=404, detail="目标工单不存在")

    # 禁止自引用
    if task_id == body.target_task_id:
        raise HTTPException(status_code=400, detail="不能关联自己")

    # 重复检查
    existing = await db.execute(
        select(TaskRelation).where(
            TaskRelation.source_task_id == task_id,
            TaskRelation.target_task_id == body.target_task_id,
            TaskRelation.relation_type == body.relation_type,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="该关联已存在")

    # subtask 唯一性：一个子任务只能挂一个父工单
    if body.relation_type == RelationType.SUBTASK:
        dup_sub = await db.execute(
            select(TaskRelation).where(
                TaskRelation.target_task_id == body.target_task_id,
                TaskRelation.relation_type == RelationType.SUBTASK,
            )
        )
        if dup_sub.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="目标工单已是子任务，只能挂一个父工单")

    # predecessor 成环检测
    if body.relation_type == RelationType.PREDECESSOR:
        if await _has_cycle(db, task_id, body.target_task_id):
            raise HTTPException(status_code=400, detail="该关联会形成前置工单循环，不允许")

    # 冲突校验：同一对工单不能同时有 predecessor 和 subtask
    # 检查 target 是否已经是 source 的子任务
    conflict = await db.execute(
        select(TaskRelation).where(
            TaskRelation.source_task_id == task_id,
            TaskRelation.target_task_id == body.target_task_id,
            TaskRelation.relation_type.in_([RelationType.PREDECESSOR, RelationType.SUBTASK]),
        )
    )
    if conflict.scalar_one_or_none():
        existing_type = conflict.scalar_one().relation_type
        raise HTTPException(
            status_code=400,
            detail=f"两个工单已存在 {existing_type.value} 关系，不能同时建立前置/子任务关系",
        )

    username = actor_username(current_user)
    new_rel = TaskRelation(
        source_task_id=task_id,
        target_task_id=body.target_task_id,
        relation_type=body.relation_type,
        created_by=username,
    )
    db.add(new_rel)
    await db.commit()
    await db.refresh(new_rel)

    # 组装返回（带 target/source 概要）
    rel = new_rel
    result = await db.execute(
        select(TaskRelation).where(TaskRelation.id == rel.id)
    )
    refetched = result.scalar_one()
    target = await db.execute(select(Task).where(Task.id == refetched.target_task_id))
    target_t = target.scalar_one_or_none()
    source_t = None
    if refetched.source_task_id != task_id:
        src = await db.execute(select(Task).where(Task.id == refetched.source_task_id))
        source_t = src.scalar_one_or_none()

    return TaskRelationResponse(
        id=refetched.id,
        source_task_id=refetched.source_task_id,
        target_task_id=refetched.target_task_id,
        relation_type=refetched.relation_type,
        created_by=refetched.created_by,
        created_at=refetched.created_at,
        target=TaskRelationBrief.model_validate(target_t) if target_t else None,
        source=TaskRelationBrief.model_validate(source_t) if source_t else None,
    )


@router.delete("/{task_id}/relations/{relation_id}", response_model=dict)
async def delete_task_relation(
    task_id: int,
    relation_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """删除工单关联"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    # 权限：独立权限码
    if not has_permission_code(current_user, 'backend:tasks:relation'):
        raise HTTPException(status_code=403, detail="无权限删除工单关联")

    result = await db.execute(
        select(TaskRelation).where(
            TaskRelation.id == relation_id,
            (TaskRelation.source_task_id == task_id) | (TaskRelation.target_task_id == task_id),
        )
    )
    rel = result.scalar_one_or_none()
    if not rel:
        raise HTTPException(status_code=404, detail="关联不存在")

    await db.delete(rel)
    await db.commit()
    return {"message": "删除成功"}


# ───────────────────────────────────────────────────────────────────────────
# 业务角色参与人（手动分配）
# ───────────────────────────────────────────────────────────────────────────

@router.get("/{task_id}/participants/roles",
            response_model=Dict[str, List[str]],
            summary="读取工单业务角色参与人")
async def get_participant_roles(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """返回 { 角色名: [username...] } 字典；保证包含 DEFAULT_PARTICIPANT_ROLES（空数组占位）。"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    rows = (await db.execute(
        select(TaskParticipantRole.role, TaskParticipantRole.username)
        .where(TaskParticipantRole.task_id == task_id)
    )).all()

    result: Dict[str, List[str]] = {r: [] for r in DEFAULT_PARTICIPANT_ROLES}
    for role, username in rows:
        if role not in result:
            result[role] = []
        if username not in result[role]:
            result[role].append(username)
    return result


@router.put("/{task_id}/participants/roles",
            response_model=Dict[str, List[str]],
            summary="全量 replace 工单业务角色参与人")
async def upsert_participant_roles(
    task_id: int,
    body: ParticipantRolesUpsertRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """客户端发送完整映射，后端先删后插，幂等。"""
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    # 权限：处理人 / 创建人 / 管理员
    # 注意：tasks.assigned_to / created_by 写入时已归一成 users.id（见 to_user_id），
    # 旧工单也可能存 username——必须用 user_matches 双边匹配，否则处理人会被 403 误拦。
    username = current_user.get("username") if isinstance(current_user, dict) else None
    is_operator = (
        user_matches(current_user, ticket.assigned_to, ticket.created_by)
        or has_permission_code(current_user, 'backend:tasks:operate')
    )
    if not is_operator:
        raise HTTPException(status_code=403, detail="仅处理人、创建人或管理员可设置参与人")

    cleaned = body.clean()

    # 0. 先抓取旧名单，用于对比出「本次新增」的参与人（只通知新增，避免反复重发）
    old_rows = (await db.execute(
        select(TaskParticipantRole.username).where(TaskParticipantRole.task_id == task_id)
    )).all()
    old_usernames: set = {r[0] for r in old_rows if r[0]}
    new_usernames: set = {u for users in cleaned.values() for u in users}
    added_usernames = [u for u in new_usernames if u not in old_usernames]

    # 1. 全删
    await db.execute(
        delete(TaskParticipantRole).where(TaskParticipantRole.task_id == task_id)
    )
    # 2. 全插
    for role, users in cleaned.items():
        for u in users:
            await db.execute(
                mysql_insert(TaskParticipantRole).values(
                    task_id=task_id, username=u, role=role, set_by=username,
                )
            )
    await db.commit()

    # 2.5 本次新增的参与人发送参与人通知（模板 11 复用）
    if added_usernames:
        operator_name = current_user.get("name", username) if isinstance(current_user, dict) else username
        token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
        # 需求单处于「评审」阶段时，无论前端是否显式传 notify_override，
        # 通知文案统一为「有需求待你参与评审」（覆盖默认的「将你添加为参与人」）
        notify_override = body.notify_override
        _tt_str = str(getattr(ticket.ticket_type, "value", ticket.ticket_type) or "").strip().lower()
        _step_name = str(getattr(ticket, "curr_step_name", "") or "").strip()
        if _tt_str == "requirement" and _step_name == "评审" and not notify_override:
            notify_override = "有需求待你参与评审"
        try:
            await NotificationUtils.send_participant_notification(
                ticket_id=task_id, title=ticket.title or "",
                operator_name=operator_name, user_names=added_usernames,
                token=token or None,
                action_detail_override=notify_override,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"手动参与人通知发送失败 task_id={task_id}: {e}")

    # 3. 返回（含默认角色空数组占位）
    rows = (await db.execute(
        select(TaskParticipantRole.role, TaskParticipantRole.username)
        .where(TaskParticipantRole.task_id == task_id)
    )).all()
    result: Dict[str, List[str]] = {r: [] for r in DEFAULT_PARTICIPANT_ROLES}
    for role, uname in rows:
        if role not in result:
            result[role] = []
        result[role].append(uname)
    return result


# ───────────────────────────────────────────────────────────────────────────
# 需求评审：评审人打分 + 评审意见（存 metadata_info.review_feedbacks）
# ───────────────────────────────────────────────────────────────────────────

class RequirementReviewSubmitRequest(BaseModel):
    """POST /tasks/{id}/requirement-review 提交需求评审打分与意见。"""
    score: int = Field(..., ge=1, le=5, description="打分档次 1-5（5=完全理解需求）")
    comment: str = Field(default="", max_length=1000, description="评审意见")


@router.post("/{task_id}/requirement-review",
             summary="提交需求评审打分与意见")
async def submit_requirement_review(
    task_id: int,
    body: RequirementReviewSubmitRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """需求单处于「评审」阶段时，评审参与人提交打分（1-5 档）与评审意见。

    数据存 ``metadata_info.review_feedbacks[username] = {score, comment, at}``，
    同一评审人重复提交覆盖旧值。仅允许需求单且处于「评审」阶段。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    _tt_str = str(getattr(ticket.task_type, "value", ticket.task_type) or "").strip().lower()
    if _tt_str != "requirement":
        raise HTTPException(status_code=400, detail="仅需求单可提交评审意见")
    if str(getattr(ticket, "curr_step_name", "") or "").strip() != "评审":
        raise HTTPException(status_code=400, detail="工单未处于「评审」阶段，无法提交评审")

    username = actor_username(current_user)
    if not username:
        raise HTTPException(status_code=401, detail="无法识别当前用户")

    meta = await _locked_metadata(db, ticket)
    feedbacks = dict(meta.get("review_feedbacks") or {})
    feedbacks[username] = {
        "score": body.score,
        "comment": body.comment or "",
        "at": int(time.time()),
    }
    meta["review_feedbacks"] = feedbacks
    ticket.metadata_info = meta
    ticket.updated_at = func.now()
    await db.commit()

    return {"code": 0, "data": {"task_id": task_id, "review_feedbacks": feedbacks}}


class RequirementSupplementSubmitRequest(BaseModel):
    """POST /tasks/{id}/requirement-supplement 处理人补充需求后重新提交评审。"""
    supplement_text: str = Field(..., min_length=1, max_length=5000, description="补充完善后的需求描述")
    requirement_doc_url: Optional[str] = Field(
        default=None, max_length=512, description="关联的需求文档链接（doc-service 生成的 URL）"
    )


@router.post("/{task_id}/requirement-supplement",
             summary="处理人补充需求后重新提交评审")
async def submit_requirement_supplement(
    task_id: int,
    body: RequirementSupplementSubmitRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """处理人补充完善需求，提交后：

    1. 重置评审截止时间（默认顺延 48 小时）
    2. 清空上次评审打分（review_feedbacks），重新结算标记 review_settled=False
    3. review_phase 从 supplementing 回到 in_review（status 保持 in_progress 不变）
    4. 通知所有评审参与人「有需求待你参与评审」
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    _tt_str = str(getattr(ticket.task_type, "value", ticket.task_type) or "").strip().lower()
    if _tt_str != "requirement":
        raise HTTPException(status_code=400, detail="仅需求单可补充需求")

    meta = await _locked_metadata(db, ticket)
    # 检查 meta 标记而非 status：仅 review_phase=supplementing 时可提交补充
    if str(meta.get("review_phase", "") or "").strip() != "supplementing":
        raise HTTPException(status_code=400, detail="工单未处于「补充需求」阶段")

    # 权限：处理人或创建人
    username = actor_username(current_user)
    is_operator = user_matches(current_user, ticket.assigned_to, ticket.created_by)
    if not is_operator:
        raise HTTPException(status_code=403, detail="仅处理人或创建人可提交补充需求")

    # 保存补充记录（追加到历史，不覆盖）
    supplements = list(meta.get("requirement_supplements") or [])
    supplements.append({
        "by": username,
        "text": body.supplement_text,
        "at": int(time.time()),
    })
    meta["requirement_supplements"] = supplements
    # 关联需求文档链接（如有）：覆盖之前的链接
    if body.requirement_doc_url:
        meta["requirement_doc_url"] = body.requirement_doc_url
    # 重置评审状态：清空旧打分、取消结算标记、review_phase 回到 in_review
    meta["review_feedbacks"] = {}
    meta["review_settled"] = False
    meta["review_need_supplement"] = False
    meta["review_phase"] = "in_review"
    meta.pop("review_avg_score", None)
    ticket.metadata_info = meta

    # 重置评审截止时间（48H）；status 保持 in_progress 不变
    # curr_step_endtime 约定用 naive UTC 存库（与其他节点时间写入一致）
    from datetime import datetime, timedelta
    ticket.curr_step_endtime = datetime.utcnow() + timedelta(hours=48)

    await db.commit()

    # 通知所有评审参与人重新打分（复用模板 11）
    operator_name = current_user.get("name", username) if isinstance(current_user, dict) else username
    token = request.headers.get("Authorization", "").replace("Bearer ", "") if request else ""
    # 收集评审参与人 username
    reviewer_usernames: List[str] = []
    reviewer_rows = (await db.execute(
        select(TaskParticipantRole.username).where(TaskParticipantRole.task_id == task_id)
    )).all()
    reviewer_usernames = [r[0] for r in reviewer_rows if r[0]]
    if reviewer_usernames:
        try:
            await NotificationUtils.send_participant_notification(
                ticket_id=task_id, title=ticket.title or "",
                operator_name=operator_name, user_names=reviewer_usernames,
                token=token or None,
                action_detail_override="有需求待你参与评审（需求已补充，请重新打分）",
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"补充需求后通知评审人失败 task_id={task_id}: {e}")

    return {
        "code": 0,
        "data": {
            "task_id": task_id,
            "status": ticket.status,
            "review_phase": "in_review",
            "curr_step_endtime": str(ticket.curr_step_endtime),
            "review_feedbacks": {},
        },
    }


class RequirementDocItem(BaseModel):
    """关联的需求文档条目：id（智库文档 ID）+ title（文档标题）+ url（跳转链接）。"""
    id: str = Field(..., max_length=128)
    title: str = Field(..., max_length=256)
    url: str = Field(..., max_length=512)
    # 创建该文档的前端会话 id（由本系统 knowledge 会话创建时注入，可选）
    conversation_id: Optional[str] = Field(None, max_length=64)


class RequirementDocLinkRequest(BaseModel):
    """PUT /tasks/{id}/requirement-doc 关联/更新需求文档列表。

    - requirement_docs: 完整的文档列表（整体覆盖式保存，传空列表表示清空所有关联）
    - requirement_doc_url: 兼容旧字段（单 URL），仅当 requirement_docs 为空时使用
    """
    requirement_docs: Optional[list[RequirementDocItem]] = Field(
        default=None, description="关联的需求文档列表（整体覆盖式保存）"
    )
    requirement_doc_url: Optional[str] = Field(
        default=None, max_length=512, description="兼容旧字段：单文档 URL；传空字符串表示解除关联"
    )


@router.put("/{task_id}/requirement-doc",
            summary="关联或更新需求文档列表")
async def link_requirement_doc(
    task_id: int,
    body: RequirementDocLinkRequest,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    """在工单 metadata_info 中存/删 ``requirement_docs``（列表）。

    用于「添加需求文档」按钮：关联多个已创建的需求文档或解除关联。
    处理人/创建人/管理员可操作。
    """
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")

    username = actor_username(current_user)
    is_operator = user_matches(current_user, ticket.assigned_to, ticket.created_by)
    if not is_operator:
        raise HTTPException(status_code=403, detail="仅处理人或创建人可关联需求文档")

    meta = await _locked_metadata(db, ticket)

    # URL 协议白名单：仅允许 http:// 或 https://，拦截 javascript: 等恶意协议
    import re as _re
    _SAFE_URL = _re.compile(r'^https?://', _re.IGNORECASE)

    def _filter_safe_docs(docs: list[dict]) -> list[dict]:
        return [d for d in docs if isinstance(d, dict) and _SAFE_URL.match(str(d.get("url") or ""))]

    # 优先使用新字段 requirement_docs（数组）；兼容旧字段 requirement_doc_url（单字符串）
    if body.requirement_docs is not None:
        docs = [d.model_dump() for d in body.requirement_docs]
        docs = _filter_safe_docs(docs)
        meta["requirement_docs"] = docs
        # 清理旧字段，避免双写
        meta.pop("requirement_doc_url", None)
    elif body.requirement_doc_url is not None:
        # 兼容旧路径：单 URL → 数组
        url = body.requirement_doc_url.strip()
        if url and _SAFE_URL.match(url):
            meta["requirement_docs"] = [{"id": "", "title": "", "url": url}]
        else:
            meta.pop("requirement_docs", None)
        meta["requirement_doc_url"] = url if _SAFE_URL.match(url) else None
    else:
        # 两个字段都未传，不做任何变更
        pass

    ticket.metadata_info = meta
    ticket.updated_at = func.now()
    await db.commit()

    return {
        "code": 0,
        "data": {
            "task_id": task_id,
            "requirement_docs": meta.get("requirement_docs", []),
            "requirement_doc_url": meta.get("requirement_doc_url"),
        },
    }


# ───────────────────────────────────────────────────────────────────────────
# 「与我相关」已读/移除（仅影响当前用户的 related 视图）
# ───────────────────────────────────────────────────────────────────────────

@router.post("/{task_id}/related-dismiss", summary="从我的「与我相关」中移除该工单")
async def dismiss_related_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    username = actor_username(current_user)
    if not username:
        raise HTTPException(status_code=401, detail="无法识别当前用户")
    ticket = await TicketService.get_ticket_by_id(db, task_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="工单不存在")
    exists = (await db.execute(
        select(TaskRelatedDismissal.id).where(
            TaskRelatedDismissal.task_id == task_id,
            TaskRelatedDismissal.username == username,
        )
    )).first()
    if not exists:
        db.add(TaskRelatedDismissal(task_id=task_id, username=username))
        await db.commit()
    return {"code": 0, "data": {"task_id": task_id, "dismissed": True}}


@router.delete("/{task_id}/related-dismiss", summary="恢复该工单到我的「与我相关」")
async def restore_related_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: Dict[str, Any] = Depends(get_current_active_user_from_token),
):
    username = actor_username(current_user)
    if not username:
        raise HTTPException(status_code=401, detail="无法识别当前用户")
    await db.execute(
        delete(TaskRelatedDismissal).where(
            TaskRelatedDismissal.task_id == task_id,
            TaskRelatedDismissal.username == username,
        )
    )
    await db.commit()
    return {"code": 0, "data": {"task_id": task_id, "dismissed": False}}


async def _fetch_participant_roles(db: AsyncSession, task_id: int) -> Dict[str, List[str]]:
    """从 task_participant_roles 表读回参与人角色映射（保证包含 DEFAULT_PARTICIPANT_ROLES 占位）。"""
    rows = (await db.execute(
        select(TaskParticipantRole.role, TaskParticipantRole.username)
        .where(TaskParticipantRole.task_id == task_id)
    )).all()
    result: Dict[str, List[str]] = {r: [] for r in DEFAULT_PARTICIPANT_ROLES}
    for role, uname in rows:
        if role not in result:
            result[role] = []
        if uname not in result[role]:
            result[role].append(uname)
    return result


