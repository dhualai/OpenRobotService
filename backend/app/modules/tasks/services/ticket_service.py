import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from typing import List, Optional, Dict, Any
from datetime import datetime, date, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, or_, and_, case, false, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import joinedload
from sqlalchemy.orm.attributes import set_committed_value
from starlette.concurrency import run_in_threadpool

from app.modules.tasks.models.ticket import Ticket, TicketComment, TicketStatus, TicketPriority, TicketType
from app.models.task import TaskFollower, TaskParticipant, TaskRelatedDismissal, TaskRelation, RelationType, TaskStep, ArchiveReport, TaskType
from app.models.task_proxy_relation import TaskProxyRelation, ProxyRelationStatus
from app.models.identity import UserDB
from app.modules.tasks.schemas.ticket import TicketCreate, TicketUpdate, TicketCommentCreate, TicketCommentUpdate, TicketQueryParams, TicketFilterRequest, TicketListItemResponse, QuotedComment
from app.core.config import settings
from app.models.task_metadata import editable_metadata, invalidate_resolution
from app.utils.notification_utils import NotificationUtils
from app.utils.image_processor import ImageProcessor
from app.services.user_service import user_service
from app.core.user_identity import identity_keys, to_user_id, to_username
from app.modules.tasks import participant_service
from app.modules.tasks.participant_defaults import project_default_participants
from app.modules.tasks.usp_participant_sync import (
    fetch_default_participants_standalone,
)
from app.models.task import OperationType, TaskOperationLog, TaskParticipantRole

logger = logging.getLogger(__name__)


async def _commit_comment(db, ticket_id, fields, *, comment_id=None, deleting=False):
    """重试只覆盖数据库事务。附件已解析，通知和刷新留到提交成功后。"""
    from .proactive import prepare_comment_change, record_change, transaction_rolled_back

    for attempt in range(3):
        try:
            if comment_id is None:
                await db.execute(update(Ticket).where(Ticket.id == ticket_id).values(
                    reply_count=Ticket.reply_count + 1).execution_options(synchronize_session=False))
                comment = TicketComment(ticket_id=ticket_id, **fields)
                db.add(comment)
            else:
                # 与主动发布保持相同锁顺序。等待期间可能已有并发删除，必须重新读取。
                task = (await db.execute(select(Ticket).where(Ticket.id == ticket_id)
                                         .with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
                if task is None:
                    return None
                result = await db.execute(select(TicketComment).where(
                    TicketComment.id == comment_id, TicketComment.task_id == ticket_id,
                ).with_for_update().execution_options(populate_existing=True))
                comment = result.scalar_one_or_none()
                if comment is None:
                    return None
                comment._was_public = comment.is_public
                await db.run_sync(prepare_comment_change, task, comment, False if deleting else fields.get("is_public"))
                if deleting:
                    await db.execute(update(Ticket).where(Ticket.id == ticket_id, Ticket.reply_count > 0).values(
                        reply_count=Ticket.reply_count - 1).execution_options(synchronize_session=False))
                else:
                    comment.updated_at = func.now()
                    for key, value in fields.items():
                        setattr(comment, key, value)

            # 连续两次整笔回滚后，仅保存可补偿的事件，避免可选待办再次阻断评论。
            hidden = comment_id is not None and comment._was_public and not comment.is_public
            await db.run_sync(record_change, comment, deleting or hidden, attempt == 2)
            if deleting:
                await db.delete(comment)
            await db.commit()
            return comment
        except DBAPIError as exc:
            if exc.connection_invalidated or not transaction_rolled_back(exc):
                raise
            await db.rollback()
            if attempt == 2:
                raise
            logger.warning("评论事务回滚，重试 task=%s attempt=%s", ticket_id, attempt + 1)
            await asyncio.sleep(0.02 * (attempt + 1))


def _open_requirement_review():
    meta = Ticket.metadata_info
    return and_(
        Ticket.task_type == TaskType.REQUIREMENT,
        Ticket.status == TicketStatus.IN_PROGRESS,
        func.coalesce(Ticket.curr_step_name, "") == "评审",
        func.coalesce(meta["review_phase"].as_string(), "").in_(("", "in_review")),
        meta["review_settled"].as_boolean().is_not(True),
    )


def _review_pending_for(username, user_id):
    """列表标签和过滤共用。同一轮按登录名或历史用户 ID 判断是否已打分。"""
    keys = {key for key in (username, user_id) if key}
    if not keys:
        return false()
    participants = select(TaskParticipantRole.task_id).where(TaskParticipantRole.username.in_(keys))
    feedbacks = Ticket.metadata_info["review_feedbacks"]
    return and_(
        _open_requirement_review(),
        Ticket.id.in_(participants),
        *(feedbacks[key]["score"].as_integer().is_(None) for key in keys),
    )


def _handled_by(keys):
    detail = TaskOperationLog.detail
    change = detail['assignee_change']
    step_change = and_(
        TaskOperationLog.operation_type == OperationType.UPDATE,
        or_(
            change['from_assignee'].as_string().in_(keys),
            change['to_assignee'].as_string().in_(keys),
            and_(
                change['from_assignee'].as_string().is_(None),
                detail['from_step'].as_string().is_not(None),
                detail['to_step'].as_string().is_not(None),
                TaskOperationLog.operator.in_(keys),
            ),
        ),
    )
    stage_transfer = and_(
        TaskOperationLog.operation_type == OperationType.REASSIGN,
        detail['kind'].as_string() == 'stage',
        or_(detail['from_assignee'].as_string().in_(keys), detail['new_assignee'].as_string().in_(keys)),
    )
    history = select(TaskOperationLog.task_id).where(or_(step_change, stage_transfer))
    return or_(
        Ticket.assigned_to.in_(keys),
        and_(Ticket.task_type.in_((TaskType.REQUIREMENT, TaskType.BUG, TaskType.RELEASE)), Ticket.id.in_(history)),
    )


def _added_participant_by(keys):
    roles = select(TaskParticipantRole.task_id).where(TaskParticipantRole.username.in_(keys))
    already_commented = select(TicketComment.id).where(
        TicketComment.task_id == TaskParticipant.task_id,
        TicketComment.created_by.in_(keys),
        TicketComment.created_at <= TaskParticipant.created_at,
    ).exists()
    invited = select(TaskParticipant.task_id).where(TaskParticipant.username.in_(keys), ~already_commented)
    return or_(Ticket.id.in_(roles), Ticket.id.in_(invited))


def _assignee_action():
    # 挂起单由处理人恢复。单向阶段任务没有提单人协商回合。
    waiting_for_creator = and_(
        Ticket.status.in_((TicketStatus.NEW, TicketStatus.IN_PROGRESS)),
        Ticket.task_type.notin_((TaskType.REQUIREMENT, TaskType.RELEASE, TaskType.FIX)),
        Ticket.curr_step_id.is_not(None),
        Ticket.curr_step_agreed.is_(False),
        Ticket.step_last_updated_by == "assigned",
    )
    # 尚未配置评审人时仍需处理人安排评审。配置后等待打分和结算。
    waiting_for_review = and_(
        _open_requirement_review(),
        Ticket.id.in_(select(TaskParticipantRole.task_id)),
    )
    return and_(waiting_for_creator.is_not(True), waiting_for_review.is_not(True))


@asynccontextmanager
async def _write_transaction(db: AsyncSession):
    """在请求级 AsyncSession 上执行写事务。

    FastAPI 的异步会话依赖在请求内共享：调用方在 ``create_ticket`` 之前若已用同一
    会话做过只读查询（如 USP 基线权限校验），SQLAlchemy 的 autobegin 已开启事务，
    此时再调用 ``db.begin()`` 会抛出
    ``A transaction is already begun on this Session.``。
    已有事务时复用当前事务，退出时提交、异常回滚；无事务时保持原有 begin 语义。
    """
    if db.in_transaction():
        try:
            yield
        except BaseException:
            await db.rollback()
            raise
        else:
            await db.commit()
    else:
        async with db.begin():
            yield


# ──────────────────────────────────────────────────────────────
# AI 服务 Assigner Worker 集成：Redis Pub/Sub
# ──────────────────────────────────────────────────────────────
# 频道名和消息格式与 ai/core/memory.py 的 publish_new_ticket 完全一致
#   await client.publish("usp:new_ticket", str(task_id))
_ASSIGNER_PUBSUB_CHANNEL = "usp:new_ticket"


# ──────────────────────────────────────────────────────────────
# 排程提醒的取消（通知 Outbox）
# ──────────────────────────────────────────────────────────────
# 工单进入这些状态后，尚未发出的逾期/临期提醒不应再打扰。
# ARCHIVING 是过渡态（处理人正在提交归档报告），不取消；ARCHIVED 才是终态。
_REMINDER_CANCELLED_STATUSES = (
    TicketStatus.RESOLVED,
    TicketStatus.CLOSED,
    TicketStatus.ARCHIVED,
    TicketStatus.CANCELED,
    TicketStatus.UNSOLVABLE,
)


def _cancel_reminders_safely(ticket_id: int) -> None:
    """取消该工单在 Outbox 中尚未发出的排程提醒（pending / sending）。

    必须在 ``await db.commit()`` 之后调用：Outbox 用独立会话读写，
    提前调用看不到本事务的变更，也可能与主事务争抢同一行锁。

    失败只记日志，绝不影响工单主流程——提醒是次要链路。
    """
    if not ticket_id:
        return
    try:
        # 局部导入：notification_outbox_service.dispatch() 反向延迟导入 TicketService，
        # 顶层互相导入会在启动期形成循环依赖。
        from app.services.notification_outbox_service import NotificationOutboxService
        cancelled = NotificationOutboxService.cancel_task_notifications(ticket_id)
        if cancelled:
            logger.info(f"工单 {ticket_id} 已取消 {cancelled} 条待发提醒")
    except Exception as e:  # noqa: BLE001
        logger.warning(f"取消工单 {ticket_id} 排程提醒失败: {e}")


async def _publish_new_ticket_to_assigner(task_id: int) -> None:
    """发布新工单到 AI 服务 Assigner Worker（异步，fire-and-forget）。

    Assigner Worker（ai/agents/.../assigner/pipeline/worker.py）订阅
    ``usp:new_ticket``，收到后会触发 DispatchFlow 完整流水线派单
    （Step0 指定人 → Step1 部门收紧 → Step2~4 召回精排 → Step6 LLM 决策 → Step7 兜底）。

    与 ChatPanel 提单走的是**同一条派单路径**，派单质量和一致性有保证。

    失败降级：Redis 不可用（未启动 / 连接超时） → 静默跳过，工单
    assigned_to 保持 NULL、status=NEW，靠 Assigner Worker 的定时 MySQL
    扫描兜底（通常分钟级，而非 24H）。
    """
    _log = logging.getLogger(__name__)
    try:
        import redis.asyncio as redis_async
        url = f"redis://{settings.REDIS_HOST}:{settings.REDIS_PORT}/{settings.REDIS_DB}"
        client = redis_async.from_url(
            url, decode_responses=True,
            socket_connect_timeout=2, socket_timeout=2,
        )
        try:
            await client.ping()
            await client.publish(_ASSIGNER_PUBSUB_CHANNEL, str(task_id))
            _log.info(f"已发布新工单到 Assigner Worker: ticket_id={task_id}")
        finally:
            await client.close()
    except Exception as e:
        # 降级：不阻塞 create_ticket 返回，Worker 定时扫描兜底
        _log.warning(f"发布到 Assigner Worker 失败 ticket_id={task_id}: {e}")


def convert_to_shanghai_time(dt: Optional[datetime]) -> Optional[datetime]:
    """deadline_at 写入前的时区归一。

    DB 已强制会话 UTC（db.py 的 _ensure_utc_session），naive DateTime 列统一存 UTC。
    前端 dayjs(...).toISOString() 传入的是 UTC aware datetime，这里剥时区转 naive UTC 即可，
    不再转 +8（否则前端 parseUtcDate 补 Z 会双重 +8）。
    """
    if dt is None:
        return None

    if dt.tzinfo is not None:
        utc_dt = dt.astimezone(timezone.utc)
        return utc_dt.replace(tzinfo=None)

    return dt


def is_valid_id(id_value):
    return isinstance(id_value, int) and id_value > 0


def _cleanup_task_log_cache(ticket_id) -> None:
    """工单已解决/已关闭时，后台线程同步调用 AI 服务清理该工单的日志附件缓存。

    逻辑上只删 AI 侧缓存的日志文件 + 内存索引，不影响工单主流程；失败仅记日志。
    """
    try:
        import httpx
    except Exception:
        return
    try:
        url = f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/task/log-cache/cleanup"
        with httpx.Client(timeout=10.0) as client:
            client.post(url, json={"task_id": str(ticket_id)})
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"清理工单日志缓存失败 ticket_id={ticket_id}: {e}"
        )


def spawn_log_cache_cleanup(ticket_id) -> None:
    """为已解决/关闭的工单派发后台日志缓存清理线程（best-effort，不阻塞主流程）。"""
    try:
        t = threading.Thread(
            target=_cleanup_task_log_cache, args=(ticket_id,), daemon=True
        )
        t.start()
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"派发日志缓存清理线程失败 ticket_id={ticket_id}: {e}"
        )


async def lock_task_transition(db, ticket):
    """核对授权和流转依赖的快照；Worker 单独刷新冷却时间不算换轮。"""
    fields = ("status", "assigned_to", "created_by", "source", "task_type", "curr_step_id",
              "curr_step_name", "curr_step_agreed", "curr_step_endtime", "step_phase_round",
              "step_negotiation_round", "step_last_updated_by", "escalate_count")

    def snapshot():
        meta = getattr(ticket, "metadata_info", None) or {}
        return (tuple(getattr(ticket, name, None) for name in fields),
                meta.get("dispatch_version"), meta.get("dispatch_return_owner"))

    before = snapshot()
    await db.refresh(ticket, with_for_update=True)
    if before != snapshot():
        raise HTTPException(409, "工单状态、阶段或派单信息已变化，请刷新后重试")


def _retire_dispatch(meta, ticket, old_status, old_owner):
    """撤销在途启动。回到待启动态时，旧 NEW 任务也不能抢占下一轮。"""
    from uuid import uuid4

    meta.pop("dispatch_start_version", None)
    meta.pop("dispatch_return_owner", None)
    if ticket.status == TicketStatus.NEW and old_status != TicketStatus.NEW:
        if ticket.source == "ai" or meta.get("dispatch_version"):
            meta["dispatch_version"] = uuid4().hex
            meta["dispatch_waiting_start"] = True
    elif ticket.status == TicketStatus.NEW and old_owner and not ticket.assigned_to:
        meta["dispatch_version"] = uuid4().hex
        meta.pop("dispatch_retry_at", None)


class TicketService:
    @classmethod
    async def _get_user_map(cls, token: Optional[str] = None) -> Dict[str, str]:
        # 用户映射加载是同步 pymysql；未命中缓存时丢进线程池执行，
        # 避免冷启动/失效重建期间阻塞事件循环（连带拖慢同进程其他请求）
        return await run_in_threadpool(user_service.get_user_map)

    @classmethod
    async def _get_user_ids_by_name(cls, name: str, token: Optional[str] = None) -> List[str]:
        user_map = await cls._get_user_map(token)
        matched_ids = []
        
        for user_id, user_name in user_map.items():
            if isinstance(user_name, str) and name.lower() in user_name.lower():
                matched_ids.append(user_id)
        for key in cls._assignee_match_values(name):
            if key not in matched_ids:
                matched_ids.append(key)
        return matched_ids

    @staticmethod
    def _assignee_match_values(raw: str) -> List[str]:
        """assigned_to / created_by 存 users.id，筛选值可能仍是 username，两边都认。"""
        return identity_keys(raw)

    @staticmethod
    async def _principal_task_ids(db: AsyncSession, current_user_name: str) -> List[int]:
        """当前用户作为**被代理人**的工单 id 列表（供列表过滤拼 SQL 条件）。

        代提改造（决策 10）：pending 也可在「待我处理」看到（需确认跟进），
        故不按状态过滤；具体可见性由工单状态另行约束。
        """
        keys = TicketService._assignee_match_values(current_user_name)
        if not keys:
            return []
        try:
            from app.models.task_proxy_relation import TaskProxyRelation

            result = await db.execute(
                select(TaskProxyRelation.task_id).where(
                    TaskProxyRelation.principal_id.in_(keys)
                )
            )
            return [row[0] for row in result.all() if row[0]]
        except Exception as e:
            logger.warning(f"查询被代理工单失败 user={current_user_name}: {e}")
            return []

    @staticmethod
    async def _notify_principal_key(db: AsyncSession, task_id: Optional[int]) -> Optional[str]:
        """取本单**已确认跟进**的被代理人标识（用于通知并集）。

        决策 10：pending 期间被代理人只读、不参与协商，故不接收状态变更通知，
        仅接收代提成功那一封（由 create_ticket 单独发送）。
        """
        if not task_id:
            return None
        try:
            from app.modules.tasks.services.proxy_relation_service import ProxyRelationService

            rel = await ProxyRelationService.get_task_relation(db, task_id)
            if rel and rel.relation_status == ProxyRelationStatus.ACKNOWLEDGED:
                return rel.principal_id
        except Exception as e:
            logger.warning(f"取被代理人通知标识失败 task_id={task_id}: {e}")
        return None

    @staticmethod
    async def _attach_proxy_relations(
        db: AsyncSession,
        tickets: List[Any],
        user_map: Dict[str, str],
        current_username: Optional[str],
    ) -> None:
        """批量回填列表卡片的代理关系信息（单次 IN 查询，避免 N+1）。

        回填字段（挂在 ORM 实例上，由响应模型决定是否输出）：
        - proxy_relation_status：pending / acknowledged / declined
        - proxy_agent_name / proxy_principal_name：参与人姓名（来自 user_map）
        - is_proxy_agent / is_principal / is_proxy_assignee：当前登录用户视角标记，
          供前端免二次判定（is_proxy_assignee = 我是本单接单人，供接单人视角展示「谁代谁提单」）
        """
        if not tickets:
            return
        try:
            task_ids = [t.id for t in tickets if getattr(t, "id", None)]
            if not task_ids:
                return
            rows = await db.execute(
                select(TaskProxyRelation).where(TaskProxyRelation.task_id.in_(task_ids))
            )
            rel_map: Dict[int, TaskProxyRelation] = {}
            for rel in rows.scalars().all():
                rel_map.setdefault(rel.task_id, rel)

            if not rel_map:
                return

            me_keys = set(TicketService._assignee_match_values(current_username or ""))
            for ticket in tickets:
                rel = rel_map.get(getattr(ticket, "id", None))
                if not rel:
                    continue
                is_proxy_agent = bool(me_keys) and rel.agent_id in me_keys
                is_principal = bool(me_keys) and rel.principal_id in me_keys
                is_proxy_assignee = (
                    bool(me_keys) and getattr(ticket, "assigned_to", None) in me_keys
                )
                # 脱敏：仅当当前用户是本单参与人（代理人/被代理人/提单人/处理人）时，
                # 才下发「谁代谁提单」的姓名，避免通过列表接口探测他人代理关系。
                # 接单人本就是参与人 → 姓名照常下发，故接单人视角可直接看到双方姓名。
                is_participant = (
                    is_proxy_agent
                    or is_principal
                    or (bool(me_keys) and getattr(ticket, "created_by", None) in me_keys)
                    or is_proxy_assignee
                )
                setattr(ticket, "proxy_relation_status", rel.relation_status)
                setattr(ticket, "is_proxy_agent", is_proxy_agent)
                setattr(ticket, "is_principal", is_principal)
                setattr(ticket, "is_proxy_assignee", is_proxy_assignee)
                if is_participant:
                    setattr(
                        ticket, "proxy_agent_name",
                        user_map.get(rel.agent_id) or rel.agent_username or rel.agent_id,
                    )
                    # 被代提人姓名：仅取注册用户实名（user_map 命中）；
                    # 未注册 / 未实名的 wechat id 不裸奔，回 None 由前端缺省「代未知用户提交」。
                    setattr(
                        ticket, "proxy_principal_name",
                        user_map.get(rel.principal_id),
                    )
                else:
                    setattr(ticket, "proxy_agent_name", None)
                    setattr(ticket, "proxy_principal_name", None)
        except Exception as e:
            logger.warning(f"回填代提关系失败: {e}")

    @staticmethod
    def _redispatch_tip(log, user_map: Dict[str, str]) -> Optional[str]:
        """生成派单结果提醒的一句话摘要（无提醒返回 None）。

        与重派 / Step0 指定人同一出口：见 redispatch_tip_service.build_redispatch_tip。
        """
        from app.services.redispatch_tip_service import build_redispatch_tip
        return build_redispatch_tip(log, user_map)

    @staticmethod
    async def _redispatch_tips_map(
        db: AsyncSession, ids: List[int], user_map: Dict[str, str],
    ) -> Dict[int, Optional[str]]:
        """批量取各工单最新一条派单日志 → redispatch_tip（避免 N+1 查询）。

        单条 SQL：按 task_id + dispatch_round 排序，每组首行即最新一轮。
        """
        from sqlalchemy import select as _sel
        from app.models.task_dispatch_log import TaskDispatchLog
        if not ids:
            return {}
        rows = (await db.execute(
            _sel(TaskDispatchLog)
            .where(TaskDispatchLog.task_id.in_(ids))
            .order_by(TaskDispatchLog.task_id.asc(), TaskDispatchLog.dispatch_round.desc())
        )).scalars().all()
        seen: set = set()
        tips: Dict[int, Optional[str]] = {}
        for r in rows:
            if r.task_id in seen:
                continue
            seen.add(r.task_id)
            tips[r.task_id] = TicketService._redispatch_tip(r, user_map)
        return tips

    @staticmethod
    async def _resolve_principal(
        on_behalf_of: Optional[str],
        created_by_id: str,
        created_by_name: str,
        user_map: Dict[str, str],
    ) -> Optional[str]:
        """解析代提的被代理人 users.id（含在职校验）。

        返回 None 表示普通自提单。校验不通过抛 ProxyRelationError：
        - 被代理人不存在 / 已停用（微信模板消息依赖 openid，非在职用户收不到提醒）
        - 等于代理人自己（「代自己提单」无意义，应为普通提单）

        安全：以服务端查询为准，不信任前端传入的 id 形态。
        """
        raw = (on_behalf_of or "").strip()
        if not raw:
            return None

        from app.modules.tasks.services.proxy_relation_service import ProxyRelationError
        from app.core.db import SessionLocal
        from app.models.identity import UserDB

        def _query():
            sync_db = SessionLocal()
            try:
                return (
                    sync_db.query(UserDB)
                    .filter((UserDB.id == raw) | (UserDB.username == raw))
                    .first()
                )
            finally:
                sync_db.close()

        user = await run_in_threadpool(_query)
        if not user:
            raise ProxyRelationError("被代理人不存在", 400)
        if (getattr(user, "status", "") or "").lower() != "active":
            raise ProxyRelationError("被代理人已停用，无法办理代提（将收不到提醒）", 400)

        principal_id = (user.id or "").strip()
        if not principal_id:
            raise ProxyRelationError("被代理人身份异常", 400)
        if principal_id == created_by_id or principal_id == (created_by_name or "").strip():
            raise ProxyRelationError("请勿为本人代提，直接提交即可", 400)
        return principal_id

    @staticmethod
    async def create_ticket(db: AsyncSession, ticket_data: TicketCreate, created_by: str, comment_attachment_map: dict, token: Optional[str] = None,
                            notify_project_label: Optional[str] = None,
                            notify_number_label: Optional[str] = None) -> Ticket:
        """notify_project_label / notify_number_label：仅用于「新建工单提醒」的展示。

        知识补充这类没有项目的专属单：编号位传 kb-n（模板是字符型字段，中文会被微信拒），
        项目位传「知识补充」，让接单人在通知里一眼区分；不传则用真实 ticket.id /
        ticket.project_name（项目为空时通知层兜底「无」）。链接始终按真实 id 打开。"""
        processed_attachments = []
        for attachment in ticket_data.attachments or []:
            # dict 附件（{object_path, filename} 结构，如远程截图）已是最终结构，直接落库；
            # 字符串才可能是 temp_id（需展开）或已就绪的 object_path（直接落库）。
            if isinstance(attachment, dict):
                processed_attachments.append(attachment)
                continue
            if attachment in comment_attachment_map:
                processed_attachments.extend(comment_attachment_map[attachment])
                comment_attachment_map[attachment].clear()
            else:
                processed_attachments.append(attachment)
        
        processed_description, _ = ImageProcessor.process_content_for_storage(
            ticket_data.description,
            0,
            0
        )

        created_by_id = to_user_id(created_by) or created_by
        assigned_to_raw = ticket_data.assigned_to
        # 前端显式传了 assigned_to → 用它；没传 → 留 None，创建后立即触发 AI 派单

        # ── 业务专属时间字段：从 metadata_info 或 schema 顶层字段规整 ──
        meta = ticket_data.metadata_info or {}

        def _parse_date(raw) -> Optional[datetime]:
            """解析日期字符串或 datetime，规整成 naive datetime（UTC 会话下会被 convert_to_shanghai_time 处理）。"""
            if raw is None:
                return None
            if isinstance(raw, datetime):
                return raw
            if isinstance(raw, date):
                return datetime.combine(raw, datetime.min.time())
            if not isinstance(raw, str):
                return None
            s = raw.strip()
            if not s:
                return None
            # 支持 ISO 8601 / YYYY-MM-DD / YYYY/MM/DD 等
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S",
                        "%Y-%m-%d", "%Y/%m/%d"):
                try:
                    return datetime.strptime(s.replace("Z", "+00:00") if fmt.startswith("%Y-%m-%dT%H:%M:%S") else s, fmt)
                except ValueError:
                    continue
            return None

        # 需求单期望交付：schema 顶层优先，兜底 metadata_info.expected_date（兼容旧前端）
        expected_date_val = ticket_data.expected_delivery_date \
            or _parse_date(meta.get("expected_date"))
        # 版本单计划发布时间：schema 顶层优先，兜底 metadata_info.planned_release_at
        planned_release_val = ticket_data.planned_release_at \
            or _parse_date(meta.get("planned_release_at"))

        # metadata_info 里的两个旧字段：如果已经解析成功、schema 顶层有值，就把旧字段删掉避免双写
        cleaned_meta = dict(meta)
        if ticket_data.expected_delivery_date or "expected_date" in meta:
            cleaned_meta.pop("expected_date", None)
        if ticket_data.planned_release_at or "planned_release_at" in meta:
            cleaned_meta.pop("planned_release_at", None)
        # 如果 metadata_info 里还剩业务专属字段，保留它们；旧字段清完就不写 JSON 了
        metadata_info_to_store = cleaned_meta if cleaned_meta else None
        assigned_to_id = (to_user_id(assigned_to_raw) or assigned_to_raw) if assigned_to_raw else None

        user_map = await TicketService._get_user_map(token)
        created_by_name = user_map.get(created_by_id, created_by)

        # 代他人提单：解析被代理人（必须在职注册用户，微信推送依赖 openid）。
        # 校验失败直接抛错，避免建出无人可跟进的"半吊子"代提单。
        principal_id = await TicketService._resolve_principal(
            ticket_data.on_behalf_of, created_by_id, created_by_name, user_map
        )

        async with _write_transaction(db):
            _new_participants: List[str] = []
            db_ticket = Ticket(
                title=ticket_data.title,
                description=processed_description,
                ticket_type=ticket_data.ticket_type,
                priority=ticket_data.priority,
                related_resource_id=ticket_data.related_resource_id,
                created_by=created_by_id,
                tags=ticket_data.tags,
                metadata_info=metadata_info_to_store,
                project_name=ticket_data.project_name,
                project_id=ticket_data.project_id,
                deadline_at=convert_to_shanghai_time(ticket_data.deadline_at),
                # 业务专属时间列（从 metadata_info 提升的强类型字段）
                expected_delivery_date=convert_to_shanghai_time(expected_date_val),
                planned_release_at=convert_to_shanghai_time(planned_release_val),
                # 接单人：尊重前端传入的 assigned_to（兜底双工单场景下工单2 直接指定项目负责人）；
                # 未传时回退为创建人（原有行为）。传了 assigned_to 说明已明确派单，状态置为 IN_PROGRESS，
                # 否则工单会留在 NEW 被派单 Worker 再次派单。
                assigned_to=assigned_to_id,
                customer=ticket_data.customer,
                attachments=processed_attachments,
                status=TicketStatus.IN_PROGRESS if assigned_to_raw else TicketStatus.NEW
            )
            db.add(db_ticket)
            await db.flush()

            # 项目工单默认相关参与人（如张会丽）：写参与关系，事务提交后发参与人通知
            for _participant_username in project_default_participants(
                ticket_data.project_id, ticket_data.project_name,
                ticket_data.ticket_type, ticket_data.title,
            ):
                db.add(TaskParticipant(task_id=db_ticket.id, username=_participant_username))
                _new_participants.append(_participant_username)

            # ── USP 默认业务角色参与人（REQUIREMENT / FIX 工单）──
            task_type_str = str(getattr(ticket_data.ticket_type, "value", ticket_data.ticket_type) or "").strip().lower()
            if task_type_str in ("requirement", "fix"):
                # 从 metadata_info 中提取 usp_version（关联版本号）
                _meta = ticket_data.metadata_info or {}
                _usp_vid = None
                if isinstance(_meta, dict):
                    _uv = _meta.get("usp_version")
                    if isinstance(_uv, dict):
                        _usp_vid = _uv.get("id") or _uv.get("semver")
                    elif isinstance(_uv, str):
                        _usp_vid = _uv
                try:
                    _defaults = await run_in_threadpool(
                        fetch_default_participants_standalone,
                        task_type_str,
                        _usp_vid,
                    )
                    _set_by_username = created_by_name or created_by
                    for _role, _usernames in _defaults.items():
                        for _uname in _usernames:
                            db.add(TaskParticipantRole(
                                task_id=db_ticket.id,
                                username=_uname,
                                role=_role,
                                set_by=_set_by_username,
                            ))
                            _new_participants.append(_uname)
                    if any(_defaults.values()):
                        logger.info(
                            "create_ticket: 工单 %s (type=%s) 预填 USP 默认参与人：%s",
                            db_ticket.id, task_type_str,
                            {r: len(v) for r, v in _defaults.items() if v},
                        )
                except Exception:
                    # USP 默认参与人拉取失败不应阻塞工单创建
                    logger.exception("create_ticket: 拉取 USP 默认参与人失败，已忽略")

            # 初始化协商节点
            # 优先级：前端显式传入的 curr_step_id → 后端按 ticket_type 自动取 TaskStep 模板第一个节点
            step_id = ticket_data.curr_step_id if ticket_data.curr_step_id is not None else db_ticket.curr_step_id
            if step_id is None:
                # 只取正常业务步骤（sequence >= 0），排除特殊 step（等待外部条件/前置工单）
                step_result = await db.execute(
                    select(TaskStep)
                    .where(
                        TaskStep.task_type == ticket_data.ticket_type,
                        TaskStep.sequence >= 0,
                    )
                    .order_by(TaskStep.sequence.asc())
                    .limit(1)
                )
                step_row = step_result.unique().scalar_one_or_none()
                step_id = step_row.id if step_row else None
                step_name = step_row.step_name if step_row else None
            else:
                # 前端传了 curr_step_id → 反查 step_name 补全
                step_result = await db.execute(select(TaskStep).where(TaskStep.id == int(step_id)))
                step_row = step_result.unique().scalar_one_or_none()
                step_name = step_row.step_name if step_row else None
                if step_row and step_row.task_type != ticket_data.ticket_type:
                    # step 模板不属于该 ticket_type → 忽略，让下面兜底取第一个
                    step_id = None
                    step_name = None

            if step_id is not None:
                db_ticket.curr_step_id = int(step_id)
                db_ticket.curr_step_name = step_name or ''
                # 节点结束时间：前端显式传的 curr_step_endtime > deadline_at > +7 天兜底
                if ticket_data.curr_step_endtime is not None:
                    db_ticket.curr_step_endtime = ticket_data.curr_step_endtime
                elif db_ticket.curr_step_endtime is None:
                    db_ticket.curr_step_endtime = (
                        db_ticket.deadline_at
                        or datetime.now(timezone.utc) + timedelta(days=7)
                    )
                # 若前端没传 deadline_at，用节点结束时间反填
                if db_ticket.deadline_at is None:
                    db_ticket.deadline_at = db_ticket.curr_step_endtime

            ticket_id = db_ticket.id

        result = await db.execute(
            select(Ticket)
            .where(Ticket.id == db_ticket.id)
            .options(joinedload(Ticket.comments.and_(TicketComment.is_public.is_(True))))
            .execution_options(populate_existing=True)
        )

        ticket = result.unique().scalar_one()
        setattr(ticket, "created_by_name", created_by_name)
        setattr(ticket, "reporter_name", created_by_name)
        setattr(ticket, "assigned_to_name", created_by_name)
        setattr(ticket, "assignee_name", created_by_name)

        # 新建工单时自动加入的默认参与人（项目工单 + USP 默认业务角色）发送参与人通知
        if _new_participants:
            try:
                await NotificationUtils.send_participant_notification(
                    ticket_id=ticket.id,
                    title=ticket.title or "",
                    operator_name=created_by_name or created_by,
                    user_names=list(set(_new_participants)),
                    token=token,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"新建工单参与人通知发送失败 ticket_id={ticket.id}: {e}")

        # 新建工单通知：显式指派受理人时（双工单工单2 / 直接指派），通知受理人
        import logging
        logger = logging.getLogger(__name__)
        if ticket_data.assigned_to:
            logger.info(f"准备发送新建工单通知: ticket_id={ticket.id}, assignee={ticket_data.assigned_to}, operator={created_by_name}")
            try:
                await NotificationUtils.send_ticket_create_notification(
                    ticket_id=ticket.id,
                    title=ticket.title or "",
                    project_name=notify_project_label or ticket.project_name or "",
                    operator=created_by_name,
                    deadline_at=ticket.deadline_at,
                    user_names=[assigned_to_id or ticket_data.assigned_to],
                    token=token,
                    number_label=notify_number_label,
                )
                logger.info(f"新建工单通知已发送: ticket_id={ticket.id}, assignee={ticket_data.assigned_to}")
            except Exception as e:
                logger.warning(f"新建工单通知发送失败 ticket_id={ticket.id}: {e}")
        else:
            logger.info(f"工单未显式指派受理人，跳过新建通知: ticket_id={ticket.id}, assigned_to={ticket.assigned_to}")

        # ── 未显式指定处理人 → 发布到 AI 服务 Assigner Worker 立即派单 ──
        # 与 ChatPanel 提单走同一条派单路径（DispatchFlow Step0~Step7 完整流水线）。
        # 派单是**异步**的——publish 之后 create_ticket 立即返回，Assigner Worker
        # 在另一端收到 Redis Pub/Sub 后执行派单并写回 tasks.assigned_to。
        # 派单完成后 Assigner Worker 内部会发通知，create_ticket 侧不再等待。
        if not assigned_to_raw:
            await _publish_new_ticket_to_assigner(ticket.id)

        # 代他人提单：写入关系（pending）并通知被代理人。
        # 失败不阻塞提单主流程（工单已落库，代理人仍是 created_by，可正常推进）。
        if principal_id:
            try:
                from app.modules.tasks.services.proxy_relation_service import (
                    ProxyRelationService,
                )
                relation = await ProxyRelationService.create_relation(
                    db,
                    task_id=ticket.id,
                    agent_id=created_by_id,
                    agent_username=to_username(created_by_id),
                    principal_id=principal_id,
                    principal_username=to_username(principal_id),
                )
                if relation:
                    await db.commit()
                    principal_name = user_map.get(principal_id, principal_id)
                    await ProxyRelationService.mark_notified(db, relation.id)
                    await db.commit()
                    # 通知被代理人：复用模板 5，发起人写「张三（代你提交）」
                    await NotificationUtils.send_proxy_relation_notification(
                        ticket_id=ticket.id,
                        title=ticket.title or "",
                        project_name=ticket.project_name or "",
                        agent_name=created_by_name,
                        principal_name=principal_name,
                        action="created",
                        user_names=[principal_id],
                        token=token,
                    )
                    logger.info(
                        f"代提关系已建立并通知被代理人: task_id={ticket.id} "
                        f"agent={created_by_id} principal={principal_id}"
                    )
            except Exception as e:
                logger.warning(
                    f"代提关系写入/通知失败 task_id={ticket.id} principal={principal_id}: {e}"
                )

        return ticket

    @staticmethod
    def _apply_string_op(query, column, value: str, op: Optional[str], default_op: str = 'equals'):
        effective_op = op or default_op
        if effective_op == 'contains':
            return query.where(column.ilike(f'%{value}%'))
        elif effective_op == 'notEquals':
            return query.where(column != value)
        else:
            return query.where(column == value)

    @staticmethod
    def _apply_int_op(query, column, value: int, op: Optional[str]):
        if op == 'gt':
            return query.where(column > value)
        elif op == 'gte':
            return query.where(column >= value)
        elif op == 'lt':
            return query.where(column < value)
        elif op == 'lte':
            return query.where(column <= value)
        elif op == 'ne':
            return query.where(column != value)
        else:
            return query.where(column == value)

    @staticmethod
    async def get_tickets(db: AsyncSession, query_params: TicketQueryParams, token: Optional[str] = None) -> Dict[str, Any]:
        query = select(Ticket).where(Ticket.id.isnot(None))

        if query_params.id is not None:
            query = TicketService._apply_int_op(
                query, Ticket.id, query_params.id, query_params.id_op)

        if query_params.title:
            query = TicketService._apply_string_op(
                query, Ticket.title, query_params.title, query_params.title_op, 'contains')

        if query_params.status:
            status_values = [s.strip() for s in query_params.status.split(',')]
            status_enums = []
            for status_str in status_values:
                try:
                    status_enum = TicketStatus(status_str)
                    status_enums.append(status_enum)
                except ValueError:
                    continue

            if status_enums:
                query = query.where(Ticket.status.in_(status_enums))

        if query_params.priority is not None:
            query = query.where(Ticket.priority == query_params.priority)

        if query_params.ticket_type is not None:
            query = query.where(Ticket.ticket_type == query_params.ticket_type)

        if query_params.created_by:
            keys = TicketService._assignee_match_values(query_params.created_by)
            op = query_params.created_by_op or 'equals'
            if op == 'contains' and keys:
                query = query.where(or_(*[Ticket.created_by.ilike(f"%{k}%") for k in keys]))
            elif op == 'notEquals' and keys:
                query = query.where(~Ticket.created_by.in_(keys))
            elif keys:
                query = query.where(Ticket.created_by.in_(keys))

        if query_params.created_by_name:
            matched_ids = await TicketService._get_user_ids_by_name(query_params.created_by_name, token)
            if matched_ids:
                query = query.where(Ticket.created_by.in_(matched_ids))

        if query_params.assigned_to:
            keys = TicketService._assignee_match_values(query_params.assigned_to)
            op = query_params.assigned_to_op or 'equals'
            if op == 'contains' and keys:
                query = query.where(or_(*[Ticket.assigned_to.ilike(f"%{k}%") for k in keys]))
            elif op == 'notEquals' and keys:
                query = query.where(~Ticket.assigned_to.in_(keys))
            elif keys:
                query = query.where(Ticket.assigned_to.in_(keys))

        if query_params.assigned_to_name:
            matched_ids = await TicketService._get_user_ids_by_name(query_params.assigned_to_name, token)
            if matched_ids:
                query = query.where(Ticket.assigned_to.in_(matched_ids))

        if query_params.customer:
            keys = TicketService._assignee_match_values(query_params.customer)
            op = query_params.customer_op or 'equals'
            if op == 'contains' and keys:
                query = query.where(or_(*[Ticket.customer.ilike(f"%{k}%") for k in keys]))
            elif op == 'notEquals' and keys:
                query = query.where(~Ticket.customer.in_(keys))
            elif keys:
                query = query.where(Ticket.customer.in_(keys))

        if query_params.customer_name:
            matched_ids = await TicketService._get_user_ids_by_name(query_params.customer_name, token)
            if matched_ids:
                query = query.where(Ticket.customer.in_(matched_ids))

        if query_params.related_resource_id:
            query = TicketService._apply_int_op(
                query, Ticket.related_resource_id, query_params.related_resource_id, query_params.related_resource_id_op)

        if query_params.project_name:
            query = TicketService._apply_string_op(
                query, Ticket.project_name, query_params.project_name, query_params.project_name_op, 'contains')

        if query_params.project_id:
            query = TicketService._apply_string_op(
                query, Ticket.project_id, query_params.project_id, query_params.project_id_op, 'equals')

        if query_params.source:
            query = TicketService._apply_string_op(
                query, Ticket.source, query_params.source, query_params.source_op, 'equals')

        if query_params.deadline_at:
            query = query.where(Ticket.deadline_at == query_params.deadline_at)

        if query_params.created_at_start:
            query = query.where(Ticket.created_at >= query_params.created_at_start)
        if query_params.created_at_end:
            query = query.where(Ticket.created_at <= query_params.created_at_end)

        if query_params.updated_at_start:
            query = query.where(Ticket.updated_at >= query_params.updated_at_start)
        if query_params.updated_at_end:
            query = query.where(Ticket.updated_at <= query_params.updated_at_end)

        if query_params.resolved_at_start:
            query = query.where(Ticket.resolved_at >= query_params.resolved_at_start)
        if query_params.resolved_at_end:
            query = query.where(Ticket.resolved_at <= query_params.resolved_at_end)

        if query_params.closed_at_start:
            query = query.where(Ticket.closed_at >= query_params.closed_at_start)
        if query_params.closed_at_end:
            query = query.where(Ticket.closed_at <= query_params.closed_at_end)

        if query_params.deadline_at_start:
            query = query.where(Ticket.deadline_at >= query_params.deadline_at_start)
        if query_params.deadline_at_end:
            query = query.where(Ticket.deadline_at <= query_params.deadline_at_end)

        if query_params.keyword:
            keyword = f"%{query_params.keyword}%"
            query = query.where(
                or_(
                    Ticket.title.ilike(keyword),
                    Ticket.description.ilike(keyword)
                )
            )

        if query_params.tag:
            query = query.where(Ticket.tags.contains([query_params.tag]))

        count_query = select(func.count(Ticket.id)).select_from(Ticket)
        if query.whereclause is not None:
            count_query = count_query.where(query.whereclause)

        total_result = await db.execute(count_query)
        total = total_result.scalar_one()

        page = query_params.page
        size = query_params.size
        skip = (page - 1) * size

        query = query.order_by(Ticket.created_at.desc(), Ticket.id.desc()).offset(skip).limit(size)

        result = await db.execute(query)
        tickets = result.scalars().all()

        user_map = await TicketService._get_user_map(token)
        
        for ticket in tickets:
            setattr(ticket, "created_by_name", user_map.get(ticket.created_by, ticket.created_by))
            setattr(ticket, "reporter_name", user_map.get(ticket.created_by, ticket.created_by))
            if ticket.assigned_to:
                setattr(ticket, "assigned_to_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
                setattr(ticket, "assignee_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
            if ticket.customer:
                setattr(ticket, "customer_name", user_map.get(ticket.customer, ticket.customer))

        # 二次派单感知增强（M3）：批量生成派单结果提醒 redispatch_tip（避免 N+1）
        tip_map = await TicketService._redispatch_tips_map(db, [t.id for t in tickets], user_map)
        for ticket in tickets:
            setattr(ticket, "redispatch_tip", tip_map.get(ticket.id))

        # 父子工单 / 前置依赖关系：批量注入 parent_id、predecessor_ids、child_count、child_done
        extra_tickets = await TicketService._attach_relation_fields(
            db, tickets, with_relations=query_params.with_relations, user_map=user_map, token=token,
        )

        related_items = [TicketListItemResponse.model_validate(t) for t in extra_tickets]

        pages = (total + size - 1) // size

        return {
            "items": tickets,
            "total": total,
            "page": page,
            "size": size,
            "pages": pages,
            "related_tickets": related_items,
        }

    @staticmethod
    async def _attach_relation_fields(
        db: AsyncSession,
        tickets: list,
        with_relations: bool = False,
        user_map: Optional[Dict[str, Any]] = None,
        token: Optional[str] = None,
    ) -> list:
        """批量注入父子工单 / 前置依赖关系字段（避免 N+1）。

        同时被 get_tickets（GET /）和 filter_tickets（POST /filter）调用。

        :param with_relations: 若为 True，会额外查出"在关联表中存在但不在当前页 tickets 里"
                               的工单，返回它们的 ORM 列表（供调用方组装 related_tickets）；
                               False 时仅回填字段并返回空列表，省掉额外查询。
        :param user_map:       可选，用于给 extra_tickets 回填 created_by_name / assigned_to_name
                               等展示字段，便于直接 model_validate 为 TicketListItemResponse。
        :param token:          可选，user_map 缺失时回退调用 _get_user_map。
        """
        ticket_ids = [t.id for t in tickets]
        parent_of = {}              # child_id -> parent_id
        predecessor_map = {}        # ticket_id -> [target_task_id]
        child_count_map = {}        # parent_id -> int
        child_of_parent = {}        # parent_id -> [child_id, ...]（用于后续查 child_done）
        relations = []
        all_rel_ids = set(ticket_ids)
        if ticket_ids:
            # BFS 扩展关联闭包：从当前页 ticket_ids 出发，迭代查询所有
            # 父子 / 前置依赖关系，直到没有新工单被发现。这样多层子工单
            # （A→B→C）也能完整暴露给前端，而不是只停在第一层。
            frontier = set(ticket_ids)
            seen_rel_ids = set()
            while frontier:
                rel_stmt = select(TaskRelation).where(
                    TaskRelation.relation_type.in_([RelationType.SUBTASK, RelationType.PREDECESSOR])
                ).where(
                    or_(
                        TaskRelation.source_task_id.in_(frontier),
                        TaskRelation.target_task_id.in_(frontier),
                    )
                )
                rel_result = await db.execute(rel_stmt)
                new_batch = [r for r in rel_result.scalars().all() if r.id not in seen_rel_ids]
                if not new_batch:
                    break
                for r in new_batch:
                    seen_rel_ids.add(r.id)
                    relations.append(r)
                    all_rel_ids.add(r.source_task_id)
                    all_rel_ids.add(r.target_task_id)
                frontier = all_rel_ids - frontier

            child_ids_for_status = set()
            for r in relations:
                if r.relation_type == RelationType.SUBTASK:
                    # 所有 relations 都进 map（不加 ticket_ids 限制）——这样 extra_tickets 里的关联工单
                    # 也能拿到 parent_id / child_count / child_done，不用等 with_relations 才查
                    parent_of[r.target_task_id] = r.source_task_id
                    child_count_map[r.source_task_id] = child_count_map.get(r.source_task_id, 0) + 1
                    child_of_parent.setdefault(r.source_task_id, []).append(r.target_task_id)
                    child_ids_for_status.add(r.target_task_id)
                elif r.relation_type == RelationType.PREDECESSOR:
                    predecessor_map.setdefault(r.source_task_id, []).append(r.target_task_id)

            child_done_map = {}
            if child_ids_for_status:
                status_stmt = select(Ticket.id, Ticket.status).where(Ticket.id.in_(list(child_ids_for_status)))
                status_result = await db.execute(status_stmt)
                child_status = dict(status_result.all())
                done_statuses = {TicketStatus.RESOLVED, TicketStatus.CLOSED, TicketStatus.ARCHIVED}
                for pid, cids in child_of_parent.items():
                    child_done_map[pid] = sum(1 for cid in cids if child_status.get(cid) in done_statuses)

        for ticket in tickets:
            setattr(ticket, "parent_id", parent_of.get(ticket.id))
            setattr(ticket, "predecessor_ids", predecessor_map.get(ticket.id, []))
            setattr(ticket, "child_count", child_count_map.get(ticket.id, 0))
            setattr(ticket, "child_done", child_done_map.get(ticket.id, 0))

        # ── with_relations：把"关系里出现但不在当前页"的工单完整查出来 ──────────
        if not with_relations or not relations:
            return []

        ticket_id_set = set(ticket_ids)
        extra_ids = list(all_rel_ids - ticket_id_set)
        if not extra_ids:
            return []

        extra_stmt = select(Ticket).where(Ticket.id.in_(extra_ids))
        extra_result = await db.execute(extra_stmt)
        extra_tickets = list(extra_result.scalars().all())

        # extra_tickets 也需要展示字段，方便 model_validate 为 TicketListItemResponse
        if user_map is None:
            user_map = await TicketService._get_user_map(token)
        for ticket in extra_tickets:
            setattr(ticket, "created_by_name", user_map.get(ticket.created_by, ticket.created_by))
            setattr(ticket, "reporter_name", user_map.get(ticket.created_by, ticket.created_by))
            if ticket.assigned_to:
                setattr(ticket, "assigned_to_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
                setattr(ticket, "assignee_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
            if ticket.customer:
                setattr(ticket, "customer_name", user_map.get(ticket.customer, ticket.customer))
            # 复用上面已构建的关系 map：extra_tickets.id 恰好在 map 的 key 或 value 里
            setattr(ticket, "parent_id", parent_of.get(ticket.id))
            setattr(ticket, "predecessor_ids", predecessor_map.get(ticket.id, []))
            setattr(ticket, "child_count", child_count_map.get(ticket.id, 0))
            setattr(ticket, "child_done", child_done_map.get(ticket.id, 0))

        return extra_tickets

    @staticmethod
    async def _build_single_filter(query, f, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username=None, current_user_id=None):
        field = f.field
        op = f.op
        value = f.value

        if field not in FIELD_MAPPING:
            return query

        column, field_type = FIELD_MAPPING[field]

        # 「我关注的」：不映射到 Task 列，按当前登录用户走关注表子查询。
        # 安全：忽略前端 value，统一用服务端解析的 current_username，杜绝越权看他人关注列表。
        # 必须在 is_null/not_null 之前拦截（此处 column 为 None）。
        if field_type == 'followed':
            if not current_username:
                # 无用户上下文（理论上不会发生）则不命中任何工单
                return query.where(Ticket.id.is_(None))
            follower_subq = select(TaskFollower.task_id).where(
                TaskFollower.username == current_username
            )
            # op=ne/not_in：反向排除当前用户已关注（收藏）的工单
            # （「与我相关」排除已收藏，收藏的工单只留在「我关注的」）
            if op in ('ne', 'not_in'):
                return query.where(Ticket.id.notin_(follower_subq))
            return query.where(Ticket.id.in_(follower_subq))

        # 「我参与的」：同上，走 task_participants 表子查询。
        # 用于「与我相关」过滤纳入参与工单的场景。
        if field_type == 'participated':
            if not current_username:
                return query.where(Ticket.id.is_(None))
            participant_subq = select(TaskParticipant.task_id).where(
                TaskParticipant.username == current_username
            )
            return query.where(Ticket.id.in_(participant_subq))

        if field_type in ('handled_by', 'added_participant', 'commented'):
            keys = {key for key in (current_username, current_user_id) if key}
            if not keys:
                return query.where(false())
            if field_type == 'handled_by':
                return query.where(_handled_by(keys))
            if field_type == 'added_participant':
                return query.where(_added_participant_by(keys))
            comments = select(TaskOperationLog.task_id).where(
                TaskOperationLog.operation_type == OperationType.COMMENT,
                TaskOperationLog.operator.in_(keys),
            )
            return query.where(Ticket.id.in_(comments))

        if field_type == 'assignee_action':
            return query.where(_assignee_action())

        if field_type == 'review_participant':
            return query.where(_review_pending_for(current_username, current_user_id))

        # 「与我相关」人工已读/移除：仅 related 视图带此条件，排除当前用户已标记的工单
        if field_type == 'related_dismissed':
            if not current_username:
                return query.where(Ticket.id.is_(None))
            dismissed_subq = select(TaskRelatedDismissal.task_id).where(
                TaskRelatedDismissal.username == current_username
            )
            if op == 'eq' and value:
                return query.where(Ticket.id.in_(dismissed_subq))
            return query.where(Ticket.id.notin_(dismissed_subq))

        # 「我是被代理人的」：走 task_proxy_relation 表子查询。
        # 安全：忽略前端 value，统一用服务端解析的 current_username，杜绝越权看他人代提关系。
        if field_type == 'principal':
            if not current_username:
                return query.where(Ticket.id.is_(None))
            principal_keys = TicketService._assignee_match_values(current_username)
            principal_subq = select(TaskProxyRelation.task_id).where(
                TaskProxyRelation.principal_id.in_(principal_keys)
            )
            return query.where(Ticket.id.in_(principal_subq))

        # 「代理关系状态」：按 relation_status 过滤（pending / acknowledged / declined）
        if field_type == 'proxy_status':
            statuses = value if isinstance(value, list) else [value]
            statuses = [str(s).strip() for s in statuses if str(s or "").strip()]
            if not statuses:
                return query
            rel_subq = select(TaskProxyRelation.task_id).where(
                TaskProxyRelation.relation_status.in_(statuses)
            )
            if op == 'ne':
                return query.where(Ticket.id.notin_(rel_subq))
            return query.where(Ticket.id.in_(rel_subq))

        # 「我归档的」：ArchiveReport.created_by = 当前用户（id + username 双键）
        if field_type == 'archive_creator':
            keys = [k for k in (current_user_id, current_username) if k]
            if not keys:
                return query.where(Ticket.id.is_(None))
            archive_creator_subq = select(ArchiveReport.task_id).where(
                ArchiveReport.created_by.in_(keys)
            ).distinct()
            return query.where(Ticket.id.in_(archive_creator_subq))

        # 「待我审核」：ArchiveReport.reviewer = 当前用户（双键） 且 submit_status='submitted'
        if field_type == 'archive_reviewer_pending':
            keys = [k for k in (current_user_id, current_username) if k]
            if not keys:
                return query.where(Ticket.id.is_(None))
            archive_reviewer_subq = select(ArchiveReport.task_id).where(
                ArchiveReport.reviewer.in_(keys),
                ArchiveReport.submit_status == 'submitted',
            ).distinct()
            return query.where(Ticket.id.in_(archive_reviewer_subq))

        if op == 'is_null':
            return query.where(column.is_(None))
        elif op == 'not_null':
            return query.where(column.isnot(None))

        if field_type == 'name':
            matched_ids = await TicketService._get_user_ids_by_name(value, token)
            if matched_ids:
                return query.where(column.in_(matched_ids))
            else:
                return query.where(column.in_(['__no_match__']))

        if field_type == 'number':
            if op not in NUMBER_OPS:
                op = 'eq'
            if op == 'gt':
                return query.where(column > value)
            elif op == 'lt':
                return query.where(column < value)
            elif op == 'ge':
                return query.where(column >= value)
            elif op == 'le':
                return query.where(column <= value)
            elif op == 'eq':
                return query.where(column == value)
            elif op == 'ne':
                return query.where(column != value)

        elif field_type == 'text':
            if op not in TEXT_OPS:
                op = 'contains'
            assignee_keys = (
                TicketService._assignee_match_values(str(value))
                if field in ('assignedTo', 'createdBy', 'customer') and isinstance(value, str)
                else None
            )
            if op == 'contains':
                if assignee_keys:
                    return query.where(or_(*[column.ilike(f"%{k}%") for k in assignee_keys]))
                return query.where(column.ilike(f"%{value}%"))
            elif op == 'not_contains':
                if assignee_keys:
                    return query.where(~or_(*[column.ilike(f"%{k}%") for k in assignee_keys]))
                return query.where(~column.ilike(f"%{value}%"))
            elif op == 'eq':
                if assignee_keys:
                    return query.where(column.in_(assignee_keys))
                return query.where(column == value)
            elif op == 'ne':
                if assignee_keys:
                    return query.where(~column.in_(assignee_keys))
                return query.where(column != value)

        elif field_type == 'enum':
            if op not in ENUM_OPS:
                op = 'eq'
            if op == 'eq':
                return query.where(column == value)
            elif op == 'ne':
                return query.where(column != value)
            elif op == 'in':
                return query.where(column.in_(value))
            elif op == 'not_in':
                return query.where(~column.in_(value))

        elif field_type == 'datetime':
            if op not in DATETIME_OPS:
                op = 'eq'
            if op == 'gt':
                return query.where(column > value)
            elif op == 'lt':
                return query.where(column < value)
            elif op == 'ge':
                return query.where(column >= value)
            elif op == 'le':
                return query.where(column <= value)
            elif op == 'eq':
                return query.where(column == value)
            elif op == 'ne':
                return query.where(column != value)

        return query

    @staticmethod
    async def _apply_nested_filter(query, filter_item, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username=None, current_user_id=None):
        if filter_item.or_conditions:
            or_conditions = []
            for or_item in filter_item.or_conditions:
                if or_item.and_conditions:
                    and_query = select(Ticket)
                    for and_item in or_item.and_conditions:
                        and_query = await TicketService._apply_nested_filter(and_query, and_item, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username, current_user_id)
                    if and_query.whereclause is not None:
                        or_conditions.append(and_query.whereclause)
                elif or_item.field:
                    simple_query = select(Ticket)
                    simple_query = await TicketService._build_single_filter(simple_query, or_item, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username, current_user_id)
                    if simple_query.whereclause is not None:
                        or_conditions.append(simple_query.whereclause)
            # 未识别的分支不能用 id IS NOT NULL 占位，否则 OR 会命中全部工单。
            return query.where(or_(*or_conditions) if or_conditions else false())

        if filter_item.and_conditions:
            for and_item in filter_item.and_conditions:
                query = await TicketService._apply_nested_filter(query, and_item, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username, current_user_id)
            return query

        if filter_item.field:
            return await TicketService._build_single_filter(query, filter_item, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username, current_user_id)

        return query

    @staticmethod
    async def _build_filter_query(filter_request: TicketFilterRequest, token: Optional[str] = None, current_username: Optional[str] = None, current_user_id: Optional[str] = None):
        """构建复合过滤查询（含排序），供列表查询与纯计数（角标）共用。"""
        query = select(Ticket).where(Ticket.id.isnot(None))

        FIELD_MAPPING = {
            'id': (Ticket.id, 'number'),
            'title': (Ticket.title, 'text'),
            'status': (Ticket.status, 'enum'),
            'priority': (Ticket.priority, 'enum'),
            # 注意：必须用真实列 task_type（ticket_type 是模型上的 property，不能参与 SQL 表达式）
            'ticketType': (Ticket.task_type, 'enum'),
            'createdBy': (Ticket.created_by, 'text'),
            'createdByName': (Ticket.created_by, 'name'),
            'assignedTo': (Ticket.assigned_to, 'text'),
            'assignedToName': (Ticket.assigned_to, 'name'),
            'customer': (Ticket.customer, 'text'),
            'customerName': (Ticket.customer, 'name'),
            'relatedResourceId': (Ticket.related_resource_id, 'number'),
            'projectName': (Ticket.project_name, 'text'),
            'projectId': (Ticket.project_id, 'text'),
            'source': (Ticket.source, 'text'),
            'createdAt': (Ticket.created_at, 'datetime'),
            'updatedAt': (Ticket.updated_at, 'datetime'),
            'resolvedAt': (Ticket.resolved_at, 'datetime'),
            'closedAt': (Ticket.closed_at, 'datetime'),
            'deadlineAt': (Ticket.deadline_at, 'datetime'),
            # 业务周期（本周/本月/本年）统一比较的时间基准：
            # 需求单/版本单按「要上的时间」（期望交付日 / 计划发布时间），其余工单按创建时间；
            # 特殊日期为空时回退创建时间，保证每张单都能被周期过滤命中。
            'bizPeriodAt': (
                case(
                    (
                        Ticket.task_type.in_([TaskType.REQUIREMENT, TaskType.RELEASE]),
                        func.coalesce(Ticket.expected_delivery_date, Ticket.planned_release_at, Ticket.created_at),
                    ),
                    else_=Ticket.created_at,
                ),
                'datetime',
            ),
            # 回合协商：支持按"最近改 step 的操作方侧标识"过滤（assigned/creator）
            'stepUpdatedBy': (Ticket.step_last_updated_by, 'enum'),
            'currStepId': (Ticket.curr_step_id, 'number'),
            'assigneeAction': (None, 'assignee_action'),
            # 当前协商节点是否已协商一致：用于"待我处理"按回合精确过滤
            'currStepAgreed': (Ticket.curr_step_agreed, 'enum'),
            # 「我关注的」：column 留空，特殊类型 followed 走关注表子查询（见 _build_single_filter）
            'followedBy': (None, 'followed'),
            # 「我参与的」：column 留空，特殊类型 participated 走参与人表子查询
            'participatedBy': (None, 'participated'),
            'handledBy': (None, 'handled_by'),
            'addedParticipantBy': (None, 'added_participant'),
            'commentedBy': (None, 'commented'),
            # 「需求评审待办」：当前用户在该需求单的评审参与人（task_participant_roles）中，
            # 且工单正处于「评审」阶段（ticket_type=requirement + curr_step_name=评审）
            'reviewParticipantBy': (None, 'review_participant'),
            # 「与我相关」人工已读/移除：排除当前用户标记过的工单
            'relatedDismissed': (None, 'related_dismissed'),
            # 「我代提的」：created_by 即代理人，语义与 createdBy 相同但语义更清晰
            'agentBy': (Ticket.created_by, 'text'),
            # 「我是被代理人的」：column 留空，特殊类型 principal 走关系表子查询
            'principalBy': (None, 'principal'),
            # 代理关系状态：pending / acknowledged / declined
            'proxyRelationStatus': (None, 'proxy_status'),
            # 「我归档的」：走 archive_reports 表子查询，created_by 双键匹配
            'archiveCreatedBy': (None, 'archive_creator'),
            # 「待我审核」：走 archive_reports 表子查询，reviewer 双键匹配 + submit_status='submitted'
            'archiveReviewerPending': (None, 'archive_reviewer_pending'),
            # 知识补充单标记（metadata_info.ticket_kind）：
            # 补充单审核通过会自动关单，列表需要它把「已关闭的补充单」保留在「与我相关」里，
            # 否则提单人/接单人审核完就再也找不到这张工单了。
            'ticketKind': (Ticket.metadata_info["ticket_kind"].as_string(), 'text'),
        }
        # 注意：新增字段必须进白名单（不接受任意字段名），并在此处集中校验（见 _build_single_filter）。

        NUMBER_OPS = {'gt', 'lt', 'ge', 'le', 'eq', 'ne', 'is_null', 'not_null'}
        TEXT_OPS = {'contains', 'not_contains', 'eq', 'ne', 'is_null', 'not_null'}
        ENUM_OPS = {'eq', 'ne', 'in', 'not_in', 'is_null', 'not_null'}
        DATETIME_OPS = {'gt', 'lt', 'ge', 'le', 'eq', 'ne', 'is_null', 'not_null'}

        for f in filter_request.filters:
            query = await TicketService._apply_nested_filter(query, f, FIELD_MAPPING, NUMBER_OPS, TEXT_OPS, ENUM_OPS, DATETIME_OPS, token, current_username, current_user_id)

        if filter_request.sorts:
            for sort in filter_request.sorts:
                field = sort.field
                direction = sort.direction.lower()

                # 「已到期优先」：deadline 已过且仍在办的工单置顶（「待我处理」分类下前端附加此排序键）。
                # DB 会话固定 UTC（db.py 的 _ensure_utc_session），func.now() 与 naive UTC 的 deadline_at 可直接比较；
                # 到期口径与 get_user_ticket_stats 一致（不含 pending_requested 时亦保守加入）。
                if field == 'overdueFirst':
                    overdue_flag = case(
                        (
                            and_(
                                Ticket.deadline_at.isnot(None),
                                Ticket.deadline_at < func.now(),
                                Ticket.status.in_([
                                    TicketStatus.NEW, TicketStatus.IN_PROGRESS,
                                    TicketStatus.PENDING_REQUESTED, TicketStatus.PENDING,
                                ]),
                            ),
                            0,
                        ),
                        else_=1,
                    )
                    query = query.order_by(overdue_flag.asc() if direction == 'asc' else overdue_flag.desc())
                    continue

                if field not in FIELD_MAPPING:
                    continue

                column, _ = FIELD_MAPPING[field]
                # followedBy 等无真实列的特殊字段仅用于过滤，不可排序
                if column is None:
                    continue

                if field == 'priority':
                    # 优先级枚举列存字符串，直接 order by 是字母序（high<low<medium<urgent），
                    # 用 CASE 显式加权保证权重序：low(1) < medium(2) < high(3) < urgent(4)
                    weight = case(
                        (Ticket.priority == TicketPriority.URGENT, 4),
                        (Ticket.priority == TicketPriority.HIGH, 3),
                        (Ticket.priority == TicketPriority.MEDIUM, 2),
                        else_=1,
                    )
                    query = query.order_by(weight.desc() if direction == 'desc' else weight.asc())
                elif direction == 'asc':
                    query = query.order_by(column.asc())
                else:
                    query = query.order_by(column.desc())
        else:
            query = query.order_by(Ticket.created_at.desc())

        # 稳定次键：主排序字段（尤其 priority）大量并列时，MySQL 不保证同行相对顺序，
        # OFFSET 翻页会出现第 1/2 页重复。id 唯一，始终垫在最后（调用方已按 id 排则跳过）。
        if not any(s.field == "id" for s in (filter_request.sorts or [])):
            query = query.order_by(Ticket.id.desc())

        return query

    @staticmethod
    async def _count_by_query(db: AsyncSession, query) -> int:
        """按已有查询的 where 条件统计总数（count + select 共用同一过滤口径）。"""
        count_query = select(func.count(Ticket.id)).select_from(Ticket)
        if query.whereclause is not None:
            count_query = count_query.where(query.whereclause)

        total_result = await db.execute(count_query)
        return total_result.scalar_one()

    @classmethod
    async def count_tickets(cls, db: AsyncSession, filter_request: TicketFilterRequest, token: Optional[str] = None, current_username: Optional[str] = None, current_user_id: Optional[str] = None) -> int:
        """纯计数：只统计复合过滤命中的总数，不取明细、不拼用户名（批量角标接口复用）。"""
        query = await cls._build_filter_query(filter_request, token, current_username, current_user_id)
        return await cls._count_by_query(db, query)

    @staticmethod
    async def filter_tickets(db: AsyncSession, filter_request: TicketFilterRequest, token: Optional[str] = None, current_username: Optional[str] = None, current_user_id: Optional[str] = None) -> Dict[str, Any]:
        query = await TicketService._build_filter_query(filter_request, token, current_username, current_user_id)

        total = await TicketService._count_by_query(db, query)

        page = filter_request.page
        size = filter_request.size
        skip = (page - 1) * size

        query = query.offset(skip).limit(size)
        result = await db.execute(query.add_columns(_review_pending_for(current_username, current_user_id)))
        tickets = []
        for ticket, pending_review in result:
            ticket.review_pending_mine = bool(pending_review)
            tickets.append(ticket)

        user_map = await TicketService._get_user_map(token)

        for ticket in tickets:
            setattr(ticket, "created_by_name", user_map.get(ticket.created_by, ticket.created_by))
            setattr(ticket, "reporter_name", user_map.get(ticket.created_by, ticket.created_by))
            if ticket.assigned_to:
                setattr(ticket, "assigned_to_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
                setattr(ticket, "assignee_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
            if ticket.customer:
                setattr(ticket, "customer_name", user_map.get(ticket.customer, ticket.customer))

        # 批量回填「当前用户是否已关注」：一次 IN 查询避免 N+1（列表规模通常 ≤20）
        if current_username and tickets:
            followed_rows = await db.execute(
                select(TaskFollower.task_id).where(
                    TaskFollower.username == current_username,
                    TaskFollower.task_id.in_([t.id for t in tickets]),
                )
            )
            followed_ids = set(followed_rows.scalars().all())
            for ticket in tickets:
                setattr(ticket, "is_followed", ticket.id in followed_ids)

        # 批量回填「参与人」（评论参与人 + 业务角色参与人合并，不区分来源）：
        # 一次 IN 聚合（评论数 + 未读红点），避免 N+1。
        # participant_service 是同步 Session 操作（与 read_receipt 同构），
        # 这里丢进线程池执行，避免阻塞事件循环。
        # 见 participant_service.fetch_participants_map_merged（含排序与红点口径）。
        if tickets:
            participants_map = await run_in_threadpool(
                participant_service.fetch_participants_map_merged,
                [t.id for t in tickets],
                current_username,
            )
            for ticket in tickets:
                setattr(ticket, "participants", participants_map.get(ticket.id, []))

        # 批量回填「代提关系」：一次 IN 查询，避免 N+1（列表规模通常 ≤20）。
        # 仅回填展示所需字段（谁代谁 + 状态），不暴露给非参与人由响应模型裁剪。
        if tickets:
            await TicketService._attach_proxy_relations(
                db, tickets, user_map, current_username
            )

        # 父子工单 / 前置依赖关系：批量注入 parent_id、predecessor_ids、child_count、child_done
        extra_tickets = await TicketService._attach_relation_fields(
            db, tickets, with_relations=filter_request.with_relations, user_map=user_map, token=token,
        )

        related_items = [TicketListItemResponse.model_validate(t) for t in extra_tickets]

        pages = (total + size - 1) // size

        return {
            "items": tickets,
            "total": total,
            "page": page,
            "size": size,
            "pages": pages,
            "related_tickets": related_items,
        }

    @staticmethod
    async def get_ticket_by_id(db: AsyncSession, ticket_id: int, load_comments: bool = False, token: Optional[str] = None) -> Optional[Ticket]:
        import logging
        logger = logging.getLogger(__name__)
        
        if not is_valid_id(ticket_id):
            return None
        
        query = select(Ticket).where(Ticket.id == ticket_id)
        
        result = await db.execute(query)
        ticket = result.scalar_one_or_none()
        
        if ticket and not load_comments:
            from sqlalchemy import update
            await db.execute(
                update(Ticket)
                .where(Ticket.id == ticket_id)
                .values(view_count=Ticket.view_count + 1)
            )
            await db.commit()
            result = await db.execute(query)
            ticket = result.scalar_one_or_none()
        
        if ticket:
            user_map = await TicketService._get_user_map(token)
            # user_map 为进程内缓存（10min TTL）；若某 id（新加入用户）解析不到名字会回退成裸 id，
            # 导致前端气泡显示 id 而非名字。检测到缺失时强制失效缓存重建一次，再解析真实名字。
            _need_refresh = (
                (ticket.assigned_to and not user_map.get(ticket.assigned_to))
                or (ticket.created_by and not user_map.get(ticket.created_by))
                or (ticket.customer and not user_map.get(ticket.customer))
            )
            if _need_refresh:
                user_service.invalidate_cache()
                user_map = await TicketService._get_user_map(token)
            setattr(ticket, "created_by_name", user_map.get(ticket.created_by, ticket.created_by))
            setattr(ticket, "reporter_name", user_map.get(ticket.created_by, ticket.created_by))
            if ticket.assigned_to:
                # 只接受解析出的真实姓名，解析不到则返回 None（不回落成裸 id）——
                # 前端据此继续轮询等待真实名字，而不是把 id 当名字展示。
                setattr(ticket, "assigned_to_name", user_map.get(ticket.assigned_to))
                setattr(ticket, "assignee_name", user_map.get(ticket.assigned_to))
            if ticket.customer:
                setattr(ticket, "customer_name", user_map.get(ticket.customer, ticket.customer))
        
        if ticket and load_comments:
            logger.info(f"开始加载评论: ticket_id={ticket_id}")
            try:
                # 手动查询评论列表，避免 async session 下关系懒加载触发 MissingGreenlet
                # （getattr(ticket, 'comments') 在关系未 eager 填充时会走同步 IO → greenlet 报错）
                comments_result = await db.execute(
                    select(TicketComment)
                    .where(TicketComment.task_id == ticket_id, TicketComment.is_public.is_(True))
                    .order_by(TicketComment.created_at.desc())
                )
                comments = comments_result.scalars().all()

                user_map = await TicketService._get_user_map(token)
                for comment in comments:
                    # 复用 _attach_comment_meta：统一拼装 created_by_name / 图片处理 / 引用块 quoted
                    # （修复刷新后引用消息丢失：原仅设 created_by_name 未拼 quoted）
                    await TicketService._attach_comment_meta(db, comment, user_map)

                # 将评论列表固化为已提交值：response_model 序列化发生在 db session 关闭后，
                # 直接访问 ticket.comments 会触发懒加载 → async 下 MissingGreenlet。
                set_committed_value(ticket, 'comments', list(comments))
                logger.info(f"评论加载成功: ticket_id={ticket_id}, comment_count={len(comments)}")
            except Exception as e:
                logger.error(f"评论加载失败: ticket_id={ticket_id}, error={str(e)}", exc_info=True)
                raise
        elif ticket:
            # 未请求评论时也设空列表，避免序列化时触发 lazy load → MissingGreenlet
            set_committed_value(ticket, 'comments', [])

        # ── 填充 current_archive_report（用于前端 archiving 状态下显示编辑入口 / 审核入口）──
        if ticket:
            try:
                report_result = await db.execute(
                    select(ArchiveReport)
                    .where(ArchiveReport.task_id == ticket.id)
                    .order_by(ArchiveReport.version.desc())
                    .limit(1)
                )
                latest_report = report_result.scalar_one_or_none()
                if latest_report:
                    from app.modules.tasks.schemas.archive_report import ArchiveReportResponse
                    from app.core.security import decode_token
                    from app.modules.tasks.services.knowledge_review import projected_report
                    payload = decode_token(token) if token else None
                    viewer_name = (payload or {}).get("sub", "")
                    viewer = (await db.execute(select(UserDB).where(UserDB.username == viewer_name))).scalar_one_or_none() if viewer_name else None
                    actor = {"id": viewer.id, "username": viewer.username} if viewer else {}
                    report_resp = await projected_report(db, latest_report, actor)
                    ticket.current_archive_report = report_resp
                else:
                    ticket.current_archive_report = None
            except Exception as _archive_err:
                logger.warning(f"填充 current_archive_report 失败 task_id={ticket_id}: {_archive_err}")
                ticket.current_archive_report = None

        return ticket

    @staticmethod
    async def update_ticket(db: AsyncSession, ticket_id: int, ticket_update: TicketUpdate,
                            token: Optional[str] = None, operator_id: Optional[str] = None,
                            *, locked_ticket: Optional[Ticket] = None) -> Dict[str, Any]:
        ticket = locked_ticket if locked_ticket is not None else await TicketService.get_ticket_by_id(db, ticket_id)
        if not ticket:
            return {"ticket": None, "notification": None}

        # operation_type / 转派类型原因仅用于操作日志，不入库
        update_data = ticket_update.dict(
            exclude_unset=True,
            exclude={'operation_type', 'reassign_kind', 'reassign_reason'},
        )

        transition = bool({"assigned_to", "status", "ticket_type"} & update_data.keys())
        if transition and locked_ticket is None and ticket.source != "learning_review":
            await lock_task_transition(db, ticket)

        if ticket.source != "learning_review" and getattr(ticket, "task_type", None) == TaskType.RELEASE:
            from app.modules.admin.services.usp_release_binding import check_ticket_update
            await check_ticket_update(db, ticket, update_data)

        if ticket.source == "learning_review" and {"status", "metadata_info", "ticket_type", "assigned_to"}.intersection(update_data):
            from fastapi import HTTPException

            raise HTTPException(422, "题目审核的状态、接单人和关联内容只能通过工单任务中的审核详情修改")

        # 退回先重置为 NEW，再交回创建人。第二个请求迟到时不能覆盖已重启或完成的工单。
        operation = getattr(ticket_update, "operation_type", None)
        if operation == "return" and "assigned_to" in update_data and ticket.status != TicketStatus.NEW:
            from fastapi import HTTPException

            raise HTTPException(status_code=409, detail="工单已离开待启动状态，请刷新后重试")

        # 旧页面可能提交整份快照。只合并允许编辑的字段，不把内部状态放进变更通知。
        patch = editable_metadata(update_data.pop("metadata_info", None))
        input_changed = any(key in update_data and update_data[key] != getattr(ticket, key)
                            for key in ("title", "description"))
        old_status, old_owner = ticket.status, ticket.assigned_to
        if patch or input_changed:
            if not transition:
                await db.refresh(ticket, attribute_names=["metadata_info"], with_for_update=True)
            meta = dict(ticket.metadata_info or {})
            patch = {k: v for k, v in patch.items() if k not in meta or meta[k] != v}
            meta.update(patch)
            if input_changed:
                invalidate_resolution(meta)
            if meta != (ticket.metadata_info or {}):
                ticket.metadata_info = meta

        # ── 记录变更前的 task_type（用于后面判断是否跨类型转换） ──
        _prev_ticket_type = getattr(ticket, "task_type", None)

        # 外部字段名 → SQLAlchemy model 属性名的显式映射
        # （TicketUpdate schema 用 ticket_type，数据库列叫 task_type；
        #  模型上虽然有 ticket_type property 做了转发，但这里显式处理更安全，
        #  避免对 property setter 隐式行为的依赖）
        _field_to_model_attr = {"ticket_type": "task_type"}

        for field, value in update_data.items():
            if field == "deadline_at":
                value = convert_to_shanghai_time(value)
            if field == "curr_step_endtime":
                value = convert_to_shanghai_time(value)
                ticket.deadline_at = value  # 阶段截止时间更新 → 同步镜像 deadline_at（对用户不可见）
            if field == "assigned_to" and value:
                value = to_user_id(value) or value
            model_attr = _field_to_model_attr.get(field, field)
            setattr(ticket, model_attr, value)

        if patch:
            update_data["metadata_info"] = patch

        # ── task_type 变更 → 清理协商/步骤字段 ──
        # 跨类型转换（如 BUG→FIX、FEATURE→REQUIREMENT）时，新类型有专属步骤模板，
        # 旧 curr_step_id 指向的步骤模板不匹配，必须清空让工单回到 NEW 待启动状态。
        _task_type_changed = "ticket_type" in update_data and _prev_ticket_type is not None and ticket.task_type != _prev_ticket_type
        logger.info(
            "[类型转换检查] 工单 %s: update_data_keys=%s, _prev_ticket_type=%s, ticket.task_type=%s, _task_type_changed=%s",
            ticket_id, list(update_data.keys()), _prev_ticket_type, ticket.task_type, _task_type_changed,
        )
        if _task_type_changed:
            _new_type = ticket.task_type
            _prev_type = _prev_ticket_type
            logger.info(
                "[类型转换] 工单 %s ticket_type 从 %s → %s，清理步骤字段 + 状态置 NEW",
                ticket_id, _prev_type, _new_type,
            )
            ticket.curr_step_id = None
            ticket.curr_step_name = None
            ticket.curr_step_endtime = None
            ticket.step_last_updated_by = None
            ticket.step_last_updated_at = None
            ticket.step_negotiation_round = 0
            ticket.step_phase_round = 0
            ticket.curr_step_agreed = False
            # 状态置为 NEW（待启动），让 FIX/REQUIREMENT/RELEASE 类型后续走"启动工单"流程
            if ticket.status not in (TicketStatus.DRAFT, TicketStatus.NEW):
                ticket.status = TicketStatus.NEW
                if "status" not in update_data:
                    update_data["status"] = TicketStatus.NEW

        if transition and ticket.source in ("ai", "manual"):
            meta = dict(ticket.metadata_info or {})
            returned = (operation == "return" and "assigned_to" in update_data
                        and ticket.status == TicketStatus.NEW and ticket.assigned_to
                        and ticket.assigned_to == (to_user_id(ticket.created_by) or ticket.created_by))
            if (old_status != ticket.status or (old_owner or None) != (ticket.assigned_to or None)
                    or _task_type_changed or returned
                    or (operation in ("reassign", "escalate") and "assigned_to" in update_data
                        and meta.get("dispatch_return_owner"))):
                _retire_dispatch(meta, ticket, old_status, old_owner)
                if returned:
                    meta["dispatch_return_owner"] = ticket.assigned_to
                if meta != (ticket.metadata_info or {}):
                    ticket.metadata_info = meta

        if "status" in update_data:
            if update_data["status"] == TicketStatus.RESOLVED and "resolved_at" not in update_data:
                ticket.resolved_at = func.now()
            elif update_data["status"] == TicketStatus.CLOSED and "closed_at" not in update_data:
                ticket.closed_at = func.now()

        ticket.updated_at = func.now()

        await db.commit()

        # 处理人变更 → 旧接收人的排程作废（新处理人由下一轮 DAG 重新排程）；
        # 状态转终态 → 提醒不必再发
        if "assigned_to" in update_data or (
            "status" in update_data and ticket.status in _REMINDER_CANCELLED_STATUSES
        ):
            _cancel_reminders_safely(ticket_id)

        notification_result = None
        try:
            notify_users = []
            if ticket.created_by:
                notify_users.append(ticket.created_by)
            if ticket.assigned_to:
                notify_users.append(ticket.assigned_to)
            # customer 收敛为纯展示「联系人」（可能是非注册用户），不再作为通知收件人；
            # 代提改造后加入被代理人（仅已确认跟进者，pending 期间不打扰）。
            principal_key = await TicketService._notify_principal_key(db, ticket.id)
            if principal_key:
                notify_users.append(principal_key)
            notify_users = list(set(notify_users))
            if operator_id:
                operator_keys = set(identity_keys(operator_id))
                notify_users = [u for u in notify_users if u not in operator_keys]
            if notify_users:
                user_map = await TicketService._get_user_map(token)
                
                # assigned_to 变更由 API 层 send_ticket_reassign_notification 专门处理，
                # 此处仅处理其他字段变更的通知，避免重复发送
                notify_update_data = {k: v for k, v in update_data.items() if k != 'assigned_to'}
                if notify_update_data:
                    update_details = []
                    for field, value in notify_update_data.items():
                        if isinstance(value, list):
                            value_str = ', '.join(str(item) for item in value)
                        else:
                            value_str = str(value)
                        
                        if field == 'customer':
                            value_str = user_map.get(value_str, value_str)
                        
                        update_details.append(f"{field}: {value_str}")
                    update_content = '\n'.join(update_details)
                    
                    operator_name = user_map.get(operator_id, operator_id)
                    notification_result = await NotificationUtils.send_ticket_update_notification(
                        ticket_id=ticket_id,
                        title=ticket.title,
                        operator=operator_name,
                        project_name=ticket.project_name,
                        update_content=update_content,
                        user_names=notify_users,
                        token=token
                    )
        except Exception as e:
            logger.error(f"Failed to send notification for ticket {ticket_id}: {str(e)}")
            notification_result = {
                "code": 500,
                "message": f"通知发送失败: {str(e)}",
                "data": {
                    "status": "failed"
                }
            }

        result = await db.execute(
            select(Ticket)
            .where(Ticket.id == ticket_id)
            .options(joinedload(Ticket.comments.and_(TicketComment.is_public.is_(True))))
            .execution_options(populate_existing=True)
        )
        updated_ticket = result.unique().scalar_one_or_none()
        
        return {
            "ticket": updated_ticket,
            "notification": notification_result
        }

    @staticmethod
    async def delete_ticket(db: AsyncSession, ticket_id: int, can_hard_delete: bool = False) -> bool:
        ticket = await TicketService.get_ticket_by_id(db, ticket_id)
        if not ticket:
            return False
        
        if can_hard_delete:
            from sqlalchemy import delete
            await db.execute(delete(TicketComment).where(TicketComment.task_id == ticket_id))
            await db.delete(ticket)
        else:
            ticket.status = TicketStatus.CLOSED
            ticket.closed_at = func.now()
        
        await db.commit()

        # 删除/软关闭后不再提醒（硬删除时工单已不存在，避免 Worker 反复失败）
        _cancel_reminders_safely(ticket_id)
        return True

    @staticmethod
    async def _attach_comment_meta(db: AsyncSession, comment: TicketComment, user_map: Dict[str, str]) -> TicketComment:
        """为评论附加展示用元数据：创建人姓名、头像、引用评论摘要、响应态内容。"""
        setattr(comment, "created_by_name", user_map.get(comment.created_by, comment.created_by))
        # 头像：created_by 可能是 users.id 也可能是 username，两者都查（离线作者也能取到头像，
        # 修复「气泡头像有时显示、有时文字缺省」——原先前端只依赖在线成员列表拿头像）
        try:
            avatar_res = await db.execute(
                select(UserDB.avatar_resource_id).where(
                    or_(UserDB.id == comment.created_by, UserDB.username == comment.created_by)
                ).limit(1)
            )
            avatar_rid = avatar_res.scalar_one_or_none()
            setattr(comment, "created_by_avatar_resource_id", avatar_rid)
        except Exception:
            setattr(comment, "created_by_avatar_resource_id", None)
        try:
            comment.content = ImageProcessor.process_content_for_response(comment.content)
        except Exception:
            pass
        comment.quoted = None
        reply_to = getattr(comment, "reply_to", None)
        if reply_to:
            try:
                res = await db.execute(select(TicketComment).where(
                    TicketComment.id == reply_to, TicketComment.task_id == comment.task_id,
                    TicketComment.is_public.is_(True)))
                qc = res.scalar_one_or_none()
                if qc:
                    qname = user_map.get(qc.created_by, qc.created_by)
                    setattr(comment, "quoted", QuotedComment(
                        id=qc.id,
                        content=qc.content or "",
                        created_by_name=qname,
                    ))
            except Exception:
                pass
        return comment

    @staticmethod
    async def add_comment(db: AsyncSession, ticket_id: int, comment_data: TicketCommentCreate, created_by: str, comment_attachment_map: dict, token: Optional[str] = None) -> Optional[TicketComment]:
        ticket = await TicketService.get_ticket_by_id(db, ticket_id)
        if not ticket:
            return None

        if comment_data.reply_to is not None:
            target = await db.scalar(select(TicketComment.id).where(
                TicketComment.id == comment_data.reply_to, TicketComment.task_id == ticket_id,
                TicketComment.is_public.is_(True)))
            if target is None:
                raise HTTPException(status_code=400, detail="引用评论不存在或不可见")

        processed_content, _ = ImageProcessor.process_content_for_storage(
            comment_data.content,
            ticket_id,
            0
        )
        processed_attachments = []
        for attachment in comment_data.attachments or []:
            if isinstance(attachment, str) and attachment in comment_attachment_map:
                mapped = list(comment_attachment_map.get(attachment) or [])
                processed_attachments.extend(mapped)
                comment_attachment_map[attachment] = []
                # 内存映射已被其它 worker / 重启清掉时，temp_id 本身不是文件路径
                if mapped or (isinstance(attachment, str) and "/" in attachment):
                    continue
                logger.warning(
                    "评论附件 temp_id 未命中映射且不是对象路径，已丢弃: %s", attachment
                )
                continue
            if isinstance(attachment, str) and "/" not in attachment:
                logger.warning(
                    "评论附件既不是对象路径也不是已知 temp_id，已丢弃: %s", attachment
                )
                continue
            processed_attachments.append(attachment)

        from .proactive import enqueue_comment
        comment = await _commit_comment(db, ticket_id, dict(
            content=processed_content, is_public=comment_data.is_public, attachments=processed_attachments,
            created_by=created_by, reply_to=comment_data.reply_to,
        ))
        await db.refresh(comment)
        await enqueue_comment(comment)
        await db.refresh(ticket)

        user_map = await TicketService._get_user_map(token)
        await TicketService._attach_comment_meta(db, comment, user_map)

        return comment

    @staticmethod
    async def get_comments(db: AsyncSession, ticket_id: int, token: Optional[str] = None) -> List[TicketComment]:
        import logging
        logger = logging.getLogger(__name__)

        result = await db.execute(
            select(TicketComment)
            .where(TicketComment.task_id == ticket_id, TicketComment.is_public.is_(True))
            .order_by(TicketComment.created_at.desc())
            .execution_options(populate_existing=True)
        )
        comments = list(result.scalars().all())
        logger.info(f"查询到评论数: ticket_id={ticket_id}, count={len(comments)}")

        user_map = await TicketService._get_user_map(token)

        for comment in comments:
            await TicketService._attach_comment_meta(db, comment, user_map)

        return comments

    @staticmethod
    async def update_comment(db: AsyncSession, comment_id: int, comment_update: TicketCommentUpdate, comment_attachment_map: dict) -> Optional[TicketComment]:
        result = await db.execute(
            select(TicketComment).where(TicketComment.id == comment_id)
        )
        comment = result.scalar_one_or_none()
        
        if not comment:
            return None
        
        update_data = comment_update.dict(exclude_unset=True)
        
        if "content" in update_data:
            processed_content, _ = ImageProcessor.process_content_for_storage(
                update_data["content"],
                int(comment.ticket_id),
                comment_id
            )
            update_data["content"] = processed_content

        processed_attachments = []
        for attachment in update_data.get("attachments") or []:
            if isinstance(attachment, str) and attachment in comment_attachment_map:
                processed_attachments.extend(comment_attachment_map[attachment])
                comment_attachment_map[attachment].clear()
            else:
                processed_attachments.append(attachment)

        from .proactive import enqueue_comment
        fields = {}
        if update_data.get("is_public") is not None:
            fields["is_public"] = update_data["is_public"]
        if "attachments" in update_data:
            fields["attachments"] = processed_attachments
        if "content" in update_data:
            fields["content"] = update_data["content"]
        comment = await _commit_comment(db, comment.task_id, fields, comment_id=comment_id)
        if comment is None:
            return None
        await db.refresh(comment)
        await enqueue_comment(comment)
        return comment

    @staticmethod
    async def delete_comment(db: AsyncSession, comment_id: int) -> bool:
        result = await db.execute(select(TicketComment.task_id).where(TicketComment.id == comment_id))
        ticket_id = result.scalar_one_or_none()
        if ticket_id is None:
            return False
        return await _commit_comment(db, ticket_id, {}, comment_id=comment_id, deleting=True) is not None

    @staticmethod
    def is_start_retry(ticket, status, assigned_to, auto_dispatch):
        """仅在持有工单锁时判断。旧 AI 客户端启动时不传 auto_dispatch。"""
        if (status != TicketStatus.IN_PROGRESS or ticket.status != TicketStatus.IN_PROGRESS
                or assigned_to or ticket.source not in ("ai", "manual")):
            return False
        meta = ticket.metadata_info or {}
        version = meta.get("dispatch_version")
        return bool(auto_dispatch or (version and meta.get("dispatch_start_version") == version))

    @staticmethod
    async def update_ticket_status(
        db: AsyncSession,
        ticket_id: int,
        status: TicketStatus,
        token: Optional[str] = None,
        operator_id: Optional[str] = None,
        resolution_summary: Optional[str] = None,
        pause_reason: Optional[str] = None,
        reject_reason: Optional[str] = None,
        unsolvable_reason: Optional[str] = None,
        assigned_to: Optional[str] = None,
        auto_dispatch: bool = False,
        locked_ticket: Optional[Ticket] = None,
    ) -> Optional[Ticket]:
        # 路由持锁后不能再次通过详情接口读取，阅读计数提交会释放行锁。
        ticket = locked_ticket
        if ticket is None:
            ticket = await TicketService.get_ticket_by_id(db, ticket_id)
            # 专属审核单在下方直接拒绝通用操作，不进入派单写事务。
            if ticket and ticket.source != "learning_review":
                await lock_task_transition(db, ticket)
        if not ticket:
            return None

        if getattr(ticket, "task_type", None) == TaskType.RELEASE:
            from app.modules.admin.services.usp_release_binding import check_ticket_update
            await check_ticket_update(db, ticket, {"status": status, "assigned_to": assigned_to})

        if ticket.source == "learning_review":
            from fastapi import HTTPException

            raise HTTPException(422, "请在系统任务 → 工单任务中通过审核操作完成题目审核工单")

        if TicketService.is_start_retry(ticket, status, assigned_to, auto_dispatch):
            await db.commit()
            return ticket

        if status == TicketStatus.ARCHIVED:
            from fastapi import HTTPException
            from app.models.wxpay import RewardRecord, RewardStatus
            from app.modules.wxpay.archive_finance import ARCHIVE_FINANCE_SOURCE
            awaiting_finance = (await db.execute(select(RewardRecord.id).where(
                RewardRecord.source_type == ARCHIVE_FINANCE_SOURCE,
                RewardRecord.source_id == str(ticket_id),
                RewardRecord.status.in_([RewardStatus.PENDING_AUDIT, RewardStatus.REJECTED])
            ).limit(1))).scalar_one_or_none()
            if awaiting_finance:
                raise HTTPException(409, "该工单须在奖励管理中完成财务审核后才能知识沉淀")
        
        old_status = ticket.status
        # 只有退回操作登记的临时处理人可被显式自动启动释放，不能覆盖之后的人工指派。
        returned = (auto_dispatch and old_status == TicketStatus.NEW and ticket.assigned_to
                    and (ticket.metadata_info or {}).get("dispatch_return_owner") == ticket.assigned_to)
        start_dispatch = (
            status == TicketStatus.IN_PROGRESS and old_status in (TicketStatus.DRAFT, TicketStatus.NEW)
            and not assigned_to and (not ticket.assigned_to or returned)
            and (ticket.source == "ai" or (ticket.source == "manual" and auto_dispatch))
        )
        ticket.status = status

        # ── 回到 NEW（待处理）状态 → 清空当前 step，让工单像刚创建时一样「待启动」 ──
        # 场景：FIX 工单在「问题确认」步骤标记"不是问题"后回到 NEW，此时应能重新启动
        if status == TicketStatus.NEW:
            ticket.curr_step_id = None
            ticket.curr_step_name = None
            ticket.curr_step_endtime = None

        # ── DRAFT→NEW 启动：可选手动指派处理人 ──
        # 前端启动草稿时，如果用户选了处理人 → 这里直接写 assigned_to；
        # 如果没选 → assigned_to 参数为 None，后续 step 初始化完会触发 AI 派单 Worker。
        # 同时把「旧处理人 / 新处理人」快照挂到 ticket 上，供路由层写 ASSIGN 操作日志
        # （修复：退回后重启并手动指派时，动态里只显示状态推进、不显示派给了谁）。
        _op_previous_assignee = ticket.assigned_to
        if start_dispatch and returned:
            ticket.assigned_to = None
        if assigned_to:
            from app.core.user_identity import to_user_id
            ticket.assigned_to = to_user_id(assigned_to) or assigned_to
        ticket._op_assign_snapshot = {
            "previous_assignee": _op_previous_assignee,
            "new_assignee": ticket.assigned_to if assigned_to else None,
        }

        if status == TicketStatus.RESOLVED:
            ticket.resolved_at = func.now()
        elif status == TicketStatus.CLOSED:
            ticket.closed_at = func.now()
        elif status == TicketStatus.ARCHIVED:
            ticket.archived_at = func.now()

        # 工单进入最终态（已解决/已关闭/已归档/无法解决/已取消）→ 后台清理该工单的日志附件缓存（AI 侧）
        if status in (TicketStatus.RESOLVED, TicketStatus.CLOSED, TicketStatus.ARCHIVED, TicketStatus.UNSOLVABLE, TicketStatus.CANCELED):
            spawn_log_cache_cleanup(ticket_id)

        # 结束工单（resolved）时，若带解决方式，则写入 metadata_info.resolution_summary
        if status == TicketStatus.RESOLVED and resolution_summary is not None:
            meta = dict(ticket.metadata_info or {})
            invalidate_resolution(meta)
            meta["resolution_summary"] = resolution_summary
            from datetime import datetime
            meta["resolution_summary_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            meta["resolution_gen_state"] = "confirmed"
            for key in ("resolution_claimed", "resolution_claim_token", "resolution_claim_until"):
                meta.pop(key, None)
            ticket.metadata_info = meta

        # ── pause_reason / unsolvable_reason / reject_reason 互斥管理 ──
        # pause_reason       仅 PENDING_REQUESTED 状态存在（请求暂停时写入）
        # unsolvable_reason  仅 UNSOLVABLE_REQUESTED 状态存在（标记无法解决时写入）
        # reject_reason      仅 IN_PROGRESS 状态存在（驳回暂停/无法解决时写入）
        meta = dict(ticket.metadata_info or {})
        from datetime import datetime
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if status == TicketStatus.PENDING_REQUESTED and pause_reason is not None:
            meta["pause_reason"] = pause_reason
            meta["pause_reason_at"] = now_str
            meta.pop("reject_reason", None)
            meta.pop("reject_reason_at", None)
            meta.pop("unsolvable_reason", None)
            meta.pop("unsolvable_reason_at", None)
        elif status == TicketStatus.UNSOLVABLE_REQUESTED and unsolvable_reason is not None:
            meta["unsolvable_reason"] = unsolvable_reason
            meta["unsolvable_reason_at"] = now_str
            meta.pop("reject_reason", None)
            meta.pop("reject_reason_at", None)
            meta.pop("pause_reason", None)
            meta.pop("pause_reason_at", None)
        elif status == TicketStatus.IN_PROGRESS and reject_reason is not None:
            # 驳回暂停或驳回无法解决：写入 reject_reason，清除原请求理由
            meta["reject_reason"] = reject_reason
            meta["reject_reason_at"] = now_str
            meta.pop("pause_reason", None)
            meta.pop("pause_reason_at", None)
            meta.pop("unsolvable_reason", None)
            meta.pop("unsolvable_reason_at", None)
        else:
            # 其他状态清除所有三对理由（确认后无保留价值）
            meta.pop("pause_reason", None)
            meta.pop("pause_reason_at", None)
            meta.pop("reject_reason", None)
            meta.pop("reject_reason_at", None)
            meta.pop("unsolvable_reason", None)
            meta.pop("unsolvable_reason_at", None)

        # ── 启动工单（→ IN_PROGRESS）时自动初始化第一个 step ──
        # 背景：DRAFT 草稿创建时、或 NEW 状态（回退/标记不是问题）时都不初始化 curr_step，
        # 前端「启动工单」按钮触发 DRAFT/NEW → IN_PROGRESS 状态变更后补做 step 初始化。
        if ticket.status == TicketStatus.IN_PROGRESS and ticket.curr_step_id is None:
            from sqlalchemy import select as sa_select
            step_row = (await db.execute(sa_select(TaskStep).where(
                TaskStep.task_type == ticket.ticket_type,
                TaskStep.sequence >= 0,
            ).order_by(TaskStep.sequence.asc()).limit(1))).scalar_one_or_none()
            if step_row is not None:
                ticket.curr_step_id = step_row.id
                ticket.curr_step_name = step_row.step_name or ''
                ticket.curr_step_endtime = (
                    ticket.deadline_at
                    if ticket.deadline_at is not None
                    else datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=7)
                )
                # 若 deadline_at 还没填，用 curr_step_endtime 镜像
                if ticket.deadline_at is None:
                    ticket.deadline_at = ticket.curr_step_endtime

        # 新启动独占一个派单版本。恢复处理、普通人工流转不能激活历史启动请求。
        if start_dispatch:
            from uuid import uuid4
            meta["dispatch_start_version"] = meta["dispatch_version"] = uuid4().hex
            meta.pop("dispatch_retry_at", None)
            meta.pop("dispatch_return_owner", None)
            meta.pop("dispatch_waiting_start", None)
        elif old_status != status or assigned_to:
            _retire_dispatch(meta, ticket, old_status, _op_previous_assignee)
        ticket.metadata_info = meta
        ticket.updated_at = func.now()
        await db.commit()

        if start_dispatch:
            try:
                await _publish_new_ticket_to_assigner(ticket_id)
            except Exception:
                logger.warning("启动派单通知失败，等待轮询 ticket_id=%s", ticket_id, exc_info=True)

        # ── 进入终态（含撤回）后，尚未发出的逾期/临期提醒不再打扰 ──
        if status in _REMINDER_CANCELLED_STATUSES:
            _cancel_reminders_safely(ticket_id)

        await TicketService.notify_status_change(db, ticket, status, operator_id, token)

        # 返回给 PATCH /status 接口：轻量查询，不带 joinedload（评论列表在前端 fetch 详情时单独拉）
        result = await db.execute(
            select(Ticket).where(Ticket.id == ticket_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def notify_status_change(db, ticket, status, operator_id, token=None, *, wait=False):
        ticket_id = ticket.id
        # ── 通知发送：轻量路径 → 立即执行；重量 pymysql 用户表查询(_get_user_map) → 后台 fire-and-forget ──
        # 背景：原实现同步 await _get_user_map（pymysql 全量用户表），冷启动/无缓存时阻塞 2-10s。
        # 优化：通知发送内部 send_ticket_update_notification 已是 run_in_executor 立即返回（不阻塞），
        # 但它之前的 _get_user_map 是同步 pymysql 查询（run_in_threadpool），冷启动时慢。
        # 这里把 _get_user_map 也放进后台，让主流程 db.commit() 完立即 return。
        try:
            import asyncio as _aio
            ticket_id_copy = ticket_id
            if ticket.created_by:
                notify_users = [ticket.created_by]
                if ticket.assigned_to:
                    notify_users.append(ticket.assigned_to)
                notify_users = list(set(notify_users))
                if operator_id:
                    notify_users = [u for u in notify_users if u not in set(identity_keys(operator_id))]
            else:
                notify_users = []

            # principal_key 查询轻量（单条 proxy_relation SELECT），留在主流程
            principal_key = await TicketService._notify_principal_key(db, ticket_id_copy)
            if principal_key and principal_key not in notify_users:
                notify_users.append(principal_key)

            if notify_users:
                op_id_copy = operator_id
                token_copy = token
                suffix = '，请及时验证确认' if status == TicketStatus.RESOLVED else ''
                _status_value = status.value

                async def _notify_bg():
                    try:
                        # 后台自行查 user_map（pymysql 冷启动可能 2-5s，不阻塞主请求）
                        umap = await TicketService._get_user_map(token_copy)
                        op_name = umap.get(op_id_copy, op_id_copy or '系统')
                        await NotificationUtils.send_ticket_update_notification(
                            ticket_id=ticket_id_copy,
                            title=ticket.title,
                            operator=op_name,
                            project_name=ticket.project_name,
                            update_content=f"status: {_status_value}",
                            reason_suffix=suffix,
                            user_names=notify_users,
                            token=token_copy,
                        )
                    except Exception as _e:
                        logger = logging.getLogger(__name__)
                        logger.warning(f"后台通知失败 ticket={ticket_id_copy}: {_e}")

                if wait:
                    await _notify_bg()
                else:
                    _aio.create_task(_notify_bg())
        except Exception:
            pass

    @staticmethod
    async def assign_ticket(db: AsyncSession, ticket_id: int, user_id: str) -> Optional[Ticket]:
        ticket = await TicketService.get_ticket_by_id(db, ticket_id)
        if not ticket:
            return None
        if ticket.source != "learning_review":
            await lock_task_transition(db, ticket)
        if ticket.source == "learning_review":
            from fastapi import HTTPException

            raise HTTPException(422, "请在题目审核详情中转派，审核奖金随工单保留")

        if getattr(ticket, "task_type", None) == TaskType.RELEASE:
            from app.modules.admin.services.usp_release_binding import check_ticket_update
            await check_ticket_update(db, ticket, {"assigned_to": user_id})

        # 派单只写 assigned_to，不改状态——工单保持「待处理」，由处理人「首次响应」后才进入「处理中」
        ticket.assigned_to = to_user_id(user_id) or user_id
        meta = dict(ticket.metadata_info or {})
        meta.pop("dispatch_start_version", None)
        meta.pop("dispatch_return_owner", None)
        if meta != (ticket.metadata_info or {}):
            ticket.metadata_info = meta

        await db.commit()

        # 转派后旧处理人的待发提醒作废；新处理人由下一轮 DAG 重新排程
        _cancel_reminders_safely(ticket_id)
        result = await db.execute(
            select(Ticket)
            .where(Ticket.id == ticket_id)
            .options(joinedload(Ticket.comments.and_(TicketComment.is_public.is_(True))))
            .execution_options(populate_existing=True)
        )
        return result.unique().scalar_one_or_none()

    @staticmethod
    async def get_ticket_stats(db: AsyncSession) -> Dict[str, Any]:
        stats = {}

        for status in TicketStatus:
            result = await db.execute(
                select(func.count(Ticket.id)).where(Ticket.status == status)
            )
            count = result.scalar() or 0
            stats[status.value] = count

        total_result = await db.execute(select(func.count(Ticket.id)))
        total = total_result.scalar() or 0

        return {
            "total": total,
            "statistics": stats,
            "breakdown": {
                "opened": stats.get("new", 0) + stats.get("in_progress", 0) + stats.get("pending_requested", 0) + stats.get("pending", 0),
                "closed": stats.get("closed", 0),
                "resolved": stats.get("resolved", 0),
                "in_progress": stats.get("in_progress", 0)
            }
        }

    @staticmethod
    async def get_filtered_tickets(db: AsyncSession, current_user_name: str, page: int = 1, size: int = 10, token: Optional[str] = None) -> Dict[str, Any]:
        identity_keys_me = TicketService._assignee_match_values(current_user_name)
        # 代提改造（决策 6）：resolved 分支的确认方由 customer 改为「提单人(created_by，即代理人)」，
        # 并追加「我是被代理人」的子查询分支，否则被代理人在「待我处理」里看不到需要他确认关闭的单。
        principal_task_ids = await TicketService._principal_task_ids(db, current_user_name)
        resolved_actor_cond = (
            Ticket.created_by.in_(identity_keys_me) if identity_keys_me
            else Ticket.created_by == current_user_name
        )
        resolved_branches = [and_(Ticket.status == TicketStatus.RESOLVED, resolved_actor_cond)]
        if principal_task_ids:
            resolved_branches.append(
                and_(Ticket.status == TicketStatus.RESOLVED, Ticket.id.in_(principal_task_ids))
            )
        filter_condition = or_(
            and_(
                Ticket.status == TicketStatus.NEW,
                Ticket.created_by.in_(identity_keys_me) if identity_keys_me else Ticket.created_by == current_user_name
            ),
            and_(
                Ticket.status.in_([TicketStatus.IN_PROGRESS, TicketStatus.PENDING]),
                Ticket.assigned_to.in_(identity_keys_me) if identity_keys_me else Ticket.assigned_to == current_user_name
            ),
            *resolved_branches
        )

        query = select(Ticket).where(filter_condition)

        count_query = select(func.count(Ticket.id)).where(filter_condition)
        total_result = await db.execute(count_query)
        total = total_result.scalar_one()

        skip = (page - 1) * size

        query = query.order_by(Ticket.created_at.desc(), Ticket.id.desc()).offset(skip).limit(size)

        result = await db.execute(query)
        tickets = result.scalars().all()

        user_map = await TicketService._get_user_map(token)
        
        for ticket in tickets:
            setattr(ticket, "created_by_name", user_map.get(ticket.created_by, ticket.created_by))
            setattr(ticket, "reporter_name", user_map.get(ticket.created_by, ticket.created_by))
            if ticket.assigned_to:
                setattr(ticket, "assigned_to_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
                setattr(ticket, "assignee_name", user_map.get(ticket.assigned_to, ticket.assigned_to))
            if ticket.customer:
                setattr(ticket, "customer_name", user_map.get(ticket.customer, ticket.customer))

        pages = (total + size - 1) // size

        return {
            "items": tickets,
            "total": total,
            "page": page,
            "size": size,
            "pages": pages
        }



    @staticmethod
    async def get_user_ticket_stats(db: AsyncSession, username: str, near_deadline_hours: int = 24) -> Dict[str, Any]:
        now = datetime.now()
        near_deadline = now + timedelta(hours=near_deadline_hours)
        
        keys = TicketService._assignee_match_values(username)
        base_query = select(Ticket).where(Ticket.assigned_to.in_(keys) if keys else Ticket.assigned_to == username)
        
        pending_query = base_query.where(
            Ticket.status.in_([TicketStatus.NEW, TicketStatus.PENDING_REQUESTED, TicketStatus.PENDING, TicketStatus.IN_PROGRESS])
        )
        pending_result = await db.execute(select(func.count()).select_from(pending_query.subquery()))
        pending_count = pending_result.scalar() or 0

        overdue_query = base_query.where(
            and_(
                Ticket.deadline_at.isnot(None),
                Ticket.deadline_at < now,
                Ticket.status.in_([TicketStatus.NEW, TicketStatus.PENDING, TicketStatus.IN_PROGRESS])
            )
        )
        overdue_result = await db.execute(select(func.count()).select_from(overdue_query.subquery()))
        overdue_count = overdue_result.scalar() or 0

        near_overdue_query = base_query.where(
            and_(
                Ticket.deadline_at.isnot(None),
                Ticket.deadline_at >= now,
                Ticket.deadline_at <= near_deadline,
                Ticket.status.in_([TicketStatus.NEW, TicketStatus.PENDING, TicketStatus.IN_PROGRESS])
            )
        )
        near_overdue_result = await db.execute(select(func.count()).select_from(near_overdue_query.subquery()))
        near_overdue_count = near_overdue_result.scalar() or 0

        total_result = await db.execute(select(func.count()).select_from(base_query.subquery()))
        total_count = total_result.scalar() or 0

        status_stats = {}
        for status in TicketStatus:
            status_query = base_query.where(Ticket.status == status)
            status_result = await db.execute(select(func.count()).select_from(status_query.subquery()))
            status_count = status_result.scalar() or 0
            status_stats[status.value] = status_count
        
        return {
            "total": total_count,
            "pending_count": pending_count,
            "overdue_count": overdue_count,
            "near_overdue_count": near_overdue_count,
            "status_stats": status_stats
        }
