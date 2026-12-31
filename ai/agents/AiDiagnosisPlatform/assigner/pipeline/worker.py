"""
派单后台 Worker — Redis Pub/Sub 事件驱动 + 定时扫描兜底

设计原则：
  - Redis Pub/Sub 监听 "usp:new_ticket" 通道，新工单立即派单（事件驱动）
  - 每 N 秒定时扫描 MySQL 兜底，防止 Pub/Sub 丢消息或 Worker 重启期间的工单遗漏
  - 派单结果写回 assigned_to：仅当库里仍未指派（CAS），避免双通道双写
  - 定时扫描顺带把新结单 upsert 进 Qdrant（A 路），不依赖开发者手动补索引
"""

import asyncio
from datetime import datetime, timedelta, timezone
from time import time as _dispatch_epoch
from typing import Optional

from ai.core.logging import get_logger
from ai.agents.AiDiagnosisPlatform.assigner import assign_ticket, load_engineers, ensure_dispatch_ready

logger = get_logger("ASSIGNER")

CHANNEL_NEW_TICKET = "usp:new_ticket"


def _in_learn_window(created_at, learn_at_raw, since: datetime) -> bool:
    """created_at 或审核写入的 learn_at 落在索引窗口内即可学。"""
    if created_at is not None and created_at >= since:
        return True
    raw = str(learn_at_raw or "").strip()
    if not raw:
        return False
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        since_naive = since
        if getattr(since, "tzinfo", None) is not None:
            since_naive = since.astimezone(timezone.utc).replace(tzinfo=None)
        return dt >= since_naive
    except ValueError:
        return False


def _diagnosis_from_meta(meta) -> dict:
    """从 metadata_info.diagnosis 取出派单字段。

    诊断落库是嵌套对象：
      diagnosis.hypotheses / ruled_out / collected_info / rounds / problem_summary
    不是顶层平铺的 diagnosis_hypotheses。
    metadata 为 null 或 {} 时按空白户处理，诊断字段留空。
    """
    from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import _parse_metadata

    parsed = _parse_metadata(meta)
    diag = parsed.get("diagnosis") or {}
    if not isinstance(diag, dict):
        diag = {}
    hyps = diag.get("hypotheses")
    ruled = diag.get("ruled_out")
    collected = diag.get("collected_info")
    rounds = diag.get("rounds")
    summary = diag.get("problem_summary")
    return {
        "diagnosis_hypotheses": hyps if isinstance(hyps, list) else None,
        "diagnosis_ruled_out": ruled if isinstance(ruled, list) else None,
        "diagnosis_collected_info": collected if isinstance(collected, dict) else None,
        "diagnosis_problem_summary": summary.strip() if isinstance(summary, str) and summary.strip() else None,
        "diagnosis_rounds": rounds if isinstance(rounds, int) else None,
    }


def _meta_fields(meta) -> dict:
    """从 metadata_info 取出派单字段。null 与 {} 都当空白户，字段留空。"""
    from ai.agents.AiDiagnosisPlatform.assigner.schemas import REQUEST_FIELDS
    from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import _parse_metadata

    parsed = _parse_metadata(meta)
    return {
        "session_id": parsed.get("session_id") or "",
        "request_fields": {k: parsed[k] for k in REQUEST_FIELDS if isinstance(parsed.get(k), str)},
        "location": parsed.get("location") or "",
        "robot_type": parsed.get("robot_type") or "",
        "fault_code": parsed.get("fault_code") or "",
        "dispatch_version": parsed.get("dispatch_version"),
        "dispatch_retry_at": parsed.get("dispatch_retry_at"),
        "prev_assignee": parsed.get("prev_assignee"),
        "preferred_assignee": parsed.get("preferred_assignee"),
        "preferred_assignee_remark": parsed.get("preferred_assignee_remark"),
        **_diagnosis_from_meta(parsed),
        # 旧讨论摘要可能包含内部评论，只接受明确标为公开的版本。
        "public_ai_summary": (
            parsed["ai_summary"] if parsed.get("ai_summary_public_only") is True
            and isinstance(parsed.get("ai_summary"), str) else None
        ),
        "dispatch_hint": parsed.get("dispatch_hint") or "",
    }


def _pending_assignment():
    """实时通知、轮询和写回共用。进行中仅接受本次启动签发的派单版本。"""
    from app.models.task import Task, TaskStatus, TaskType
    from sqlalchemy import and_, or_

    kb_auto = and_(
        Task.source == "manual",
        Task.task_type == TaskType.SUPPORT,
        Task.metadata_info["ticket_kind"].as_string() == "kb_supplement",
        Task.metadata_info["assign_mode"].as_string() == "auto",
    )
    version = Task.metadata_info["dispatch_version"].as_string()
    started = and_(
        Task.status == TaskStatus.IN_PROGRESS,
        Task.source.in_(("ai", "manual")),
        version != "",
        Task.metadata_info["dispatch_start_version"].as_string() == version,
    )
    return and_(
        or_(Task.assigned_to.is_(None), Task.assigned_to == ""),
        or_(and_(Task.status == TaskStatus.NEW, or_(Task.source == "ai", kb_auto)), started),
    )


def _dispatch_ticket(task) -> dict:
    return {
        "id": task.id,
        "title": task.title or "",
        "description": task.description or "",
        "created_by": task.created_by or "",
        "priority": getattr(task.priority, "value", task.priority) or "中",
        "task_type": getattr(task.task_type, "value", task.task_type) or "other",
        **_meta_fields(task.metadata_info),
        "project_name": task.project_name or "",
        "project_id": task.project_id or "",
        "curr_step_name": task.curr_step_name or "",
    }


class AssignmentWorker:
    """后台派单 Worker

    双通道：
      - 发布订阅：Redis SUBSCRIBE usp:new_ticket → 收到消息立即派单
      - 定时扫描：每 interval 秒扫 MySQL，捡漏（防 Pub/Sub 消息丢失）

    使用方式:
        worker = AssignmentWorker(interval=30)
        task = asyncio.create_task(worker.run())
        # ... 服务运行中 ...
        await worker.stop()  # 优雅关闭
    """

    # Step7 无人可派后，同一工单的最短重试间隔（秒），避免每分钟重复跑完整 LLM 链路
    UNASSIGNABLE_RETRY_SECONDS = 600

    def __init__(self, interval: int = 60):
        self.interval = interval
        self._stop = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._redis = None  # 用于 stop() 时主动断开连接，唤醒 listen()
        # Pub/Sub 与 poll 可能同时捡到同一张单；同进程互斥避免各跑一遍 LLM。
        self._inflight: set = set()
        self._inflight_lock = asyncio.Lock()
        # 增量索引水位：首次扫描向前看 2 小时，之后与 interval 重叠，防重启漏单。
        self._index_since: Optional[datetime] = None
        self._warm_task: Optional[asyncio.Task] = None
        # 技能反哺后台任务引用（防止被 GC；不阻塞派单主流程）
        self._bg_tasks: set = set()

    async def run(self):
        """启动：订阅通道 + 定时扫描 并行"""
        logger.info(f"派单 Worker 启动，扫描间隔={self.interval}s")

        engineers = load_engineers()
        if not engineers:
            logger.warning("工程师画像为空，派单 Worker 将跳过所有工单（等待 users 表人员数据就绪）")
        else:
            logger.info(f"工程师画像已加载: {len(engineers)} 人")

        # 预热派单流水线（首次加载配置 + 构建组件），避免重启后首单卡顿
        try:
            ensure_dispatch_ready()
        except Exception as e:
            logger.warning(f"派单流水线预热失败（将随首单懒加载）: {e}")
        # 向量模型后台预热：不阻塞监听，首单不再背冷启动
        from ai.agents.AiDiagnosisPlatform.assigner import warm_dispatch_caches

        self._warm_task = asyncio.ensure_future(warm_dispatch_caches())

        # 两路并行：事件驱动 + 定时兜底
        await asyncio.gather(
            self._listen_pubsub(),
            self._poll_loop(),
        )

    async def _listen_pubsub(self):
        """订阅 Redis pub/sub 通道，收到新工单消息立即派单。

        Redis 断开/重启时自动重连（退化为仅轮询期间由定时扫描兜底）。
        """
        retry_interval = 5  # 重连间隔（秒）

        while not self._stop.is_set():
            try:
                import redis.asyncio as aioredis
                from ai.config import get_ai_config
                cfg = get_ai_config()
                self._redis = aioredis.from_url(cfg.redis_url or "redis://localhost:6379/0")
                pubsub = self._redis.pubsub()
                await pubsub.subscribe(CHANNEL_NEW_TICKET)
                logger.info(f"派单 Worker 已订阅 Redis 通道: {CHANNEL_NEW_TICKET}")

                async for msg in pubsub.listen():
                    if self._stop.is_set():
                        break
                    if msg["type"] != "message":
                        continue
                    try:
                        task_id = int(msg["data"])
                    except (ValueError, TypeError):
                        logger.warning(f"派单 PubSub 收到无效 task_id: {msg['data']}")
                        continue

                    await self._dispatch_pending(task_id, "PubSub")

                await pubsub.unsubscribe(CHANNEL_NEW_TICKET)
                await self._redis.aclose()
                # 正常退出（收到停止信号）则退出重试循环
                break
            except Exception as e:
                logger.error(f"派单 PubSub 监听异常，{retry_interval}s 后自动重连: {e}", exc_info=True)
                if self._stop.is_set():
                    break
                try:
                    await asyncio.sleep(retry_interval)
                except Exception:
                    break

    async def _poll_loop(self):
        """定时扫描兜底：防 Pub/Sub 丢消息或重启期间遗漏；顺带增量索引结单。"""
        while not self._stop.is_set():
            try:
                await self._scan_and_assign()
            except Exception as e:
                logger.error(f"派单扫描轮次异常: {e}", exc_info=True)
            try:
                await self._scan_and_index_closed()
            except Exception as e:
                logger.error(f"结单增量索引异常: {e}", exc_info=True)

            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
                break
            except asyncio.TimeoutError:
                pass

        logger.info("派单 Worker 定时扫描已停止")

    @staticmethod
    def _get_ticket_by_id(task_id: int, channel: str = "PubSub") -> Optional[dict]:
        """按 ID 查单条待派单工单（已被指派或不存在返回 None）"""
        try:
            from app.models.task import Task
            from app.core.db import SessionLocal
            db = SessionLocal()
            try:
                row = db.query(Task, _pending_assignment()).filter(Task.id == task_id).first()
                if row is None:
                    logger.info(f"派单 {channel} 跳过: task_id={task_id} 工单不存在")
                    return None
                task, eligible = row
                if not eligible:
                    meta = task.metadata_info if isinstance(task.metadata_info, dict) else {}
                    logger.info(
                        f"派单 {channel} 跳过: task_id={task_id} status={task.status.value} "
                        f"已指派={bool(task.assigned_to)} source={task.source} type={task.task_type.value} "
                        f"kind={meta.get('ticket_kind')} assign_mode={meta.get('assign_mode')}"
                    )
                    return None
                return _dispatch_ticket(task)
            finally:
                db.close()
        except Exception as e:
            logger.error(f"按 ID 查工单失败: task_id={task_id}, error={e}", exc_info=True)
            return None

    async def _scan_and_assign(self):
        """扫描待派单工单并逐条指派"""
        # 每轮扫描前检查工程师画像缓存（10分钟 TTL，过期自动重拉）
        engineers = load_engineers()
        if not engineers:
            logger.debug("工程师画像为空，跳过本轮派单扫描")
            return

        ids = self._get_pending_ids()
        if ids:
            logger.info(f"派单扫描: 发现 {len(ids)} 条待派单工单")
        for task_id in ids:
            if self._stop.is_set():
                break
            await self._dispatch_pending(task_id, "扫描")

    async def _dispatch_pending(self, task_id: int, channel: str):
        # 排队期间另一路可能已经完成指派，临执行前再取最新工单。
        if task_id in self._inflight:
            return
        ticket = self._get_ticket_by_id(task_id, channel)
        if ticket is not None:
            try:
                await self._assign_one(ticket)
            except Exception as e:
                logger.error(f"派单 {channel} 失败: task_id={task_id}, error={e}", exc_info=True)

    def _get_pending_ids(self) -> list[int]:
        try:
            from app.models.task import Task
            from app.core.db import SessionLocal

            with SessionLocal() as db:
                rows = db.query(Task.id).filter(_pending_assignment()).order_by(Task.created_at, Task.id)
                return [row.id for row in rows]
        except Exception as e:
            logger.error(f"查询待派单工单失败: {e}", exc_info=True)
            return []

    async def _try_begin_inflight(self, task_id: int) -> bool:
        """本进程已在派这张单则返回 False，调用方应直接跳过。"""
        async with self._inflight_lock:
            if task_id in self._inflight:
                return False
            self._inflight.add(task_id)
            return True

    async def _end_inflight(self, task_id: int) -> None:
        async with self._inflight_lock:
            self._inflight.discard(task_id)

    async def _assign_one(self, ticket: dict):
        """派单一条工单并写回数据库"""
        t_id = ticket["id"]
        if not await self._try_begin_inflight(t_id):
            logger.debug(f"派单跳过 inflight: task_id={t_id}")
            return
        try:
            await self._assign_one_locked(ticket)
        finally:
            await self._end_inflight(t_id)

    async def _assign_one_locked(self, ticket: dict):
        t_id = ticket["id"]
        # 旧工单按最近日志兼容；显式重派已换轮次，不继承上一轮的冷却。
        retry_at = ticket.get("dispatch_retry_at")
        if isinstance(retry_at, (int, float)):
            cooling = _dispatch_epoch() < retry_at
        else:
            cooling = not ticket.get("dispatch_version") and self._recently_unassignable(t_id)
        if cooling:
            logger.debug(f"派单跳过: task_id={t_id} 上次未指派，仍在重试冷却期")
            return
        logger.debug(f"派单中: task_id={t_id}, title={ticket.get('title', '')[:30]}")

        # 人工转派不写 AI 派单日志，优先使用重派接口复位前保存的实际处理人。
        previous = ticket.get("prev_assignee")
        prev_assignee = (previous.strip() if isinstance(previous, str) else "") or self._fetch_prev_assignee(t_id)

        result = await assign_ticket(
            ticket_id=str(t_id),
            title=ticket["title"],
            problem_description=ticket["description"],
            priority=ticket.get("priority", "中"),
            ticket_type=ticket.get("task_type", "other"),
            location=ticket.get("location", ""),
            robot_type=ticket.get("robot_type", ""),
            fault_code=ticket.get("fault_code", ""),
            project_name=ticket.get("project_name", ""),
            project_id=ticket.get("project_id", ""),
            creator=ticket.get("created_by", ""),
            preferred_assignee=ticket.get("preferred_assignee"),
            preferred_assignee_remark=ticket.get("preferred_assignee_remark"),
            prev_assignee=prev_assignee,
            diagnosis_hypotheses=ticket.get("diagnosis_hypotheses"),
            diagnosis_ruled_out=ticket.get("diagnosis_ruled_out"),
            diagnosis_collected_info=ticket.get("diagnosis_collected_info"),
            diagnosis_problem_summary=ticket.get("diagnosis_problem_summary"),
            public_ai_summary=ticket.get("public_ai_summary"),
            diagnosis_rounds=ticket.get("diagnosis_rounds"),
            dispatch_hint=ticket.get("dispatch_hint") or None,
            curr_step_name=ticket.get("curr_step_name") or None,
            request_fields=ticket.get("request_fields"),
        )

        # 派单结果写回数据库
        if not self._update_task_assignee(t_id, result, ticket.get("dispatch_version")):
            return
        if result.engineer_id:
            self._schedule_skill_learning(ticket, result)

        # 同时从 Redis 待派单集合中移除
        try:
            from ai.core import get_memory_manager
            mgr = await get_memory_manager()
            session_id = ticket.get("session_id", "")
            if session_id:
                await mgr.remove_pending_ticket(session_id)
        except Exception:
            pass

        # 新建工单通知：真正派到人之后才回调（未指派失败只写 tip，不发「已派单」通知）。
        if result.engineer_id:
            try:
                import httpx
                from ai.config import get_ai_config
                cfg = get_ai_config()
                if cfg.backend_base_url and cfg.internal_api_key:
                    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
                        resp = await client.post(
                            f"{cfg.backend_base_url}/api/tasks/ticket-create-notification",
                            headers={"X-API-Key": cfg.internal_api_key},
                            json={"task_id": t_id},
                        )
                        if resp.status_code >= 300:
                            logger.warning(
                                f"新建工单通知回调非 2xx: task_id={t_id}, "
                                f"status={resp.status_code}, body={resp.text[:200]}"
                            )
            except Exception as e:
                logger.warning(f"新建工单通知发送失败 task_id={t_id}: {e}")

        if (result.profile or {}).get("unassignable") or not result.engineer_id:
            logger.info(
                f"派单未指派: task_id={t_id}, decision={result.decision_type}, "
                f"reason={(result.reasoning or '')[:80]}"
            )
        else:
            logger.info(
                f"派单完成: task_id={t_id}, assignee={result.engineer_name}, "
                f"confidence={result.confidence_score:.0%}, decision={result.decision_type}"
            )

    @staticmethod
    def _recently_unassignable(task_id: int, now: Optional[datetime] = None) -> bool:
        """最近一轮派单是 unassignable 且仍在冷却期内 → 跳过，避免重复消耗 LLM。"""
        try:
            from app.models.task_dispatch_log import TaskDispatchLog
            from app.core.db import SessionLocal
            db = SessionLocal()
            try:
                last = (
                    db.query(TaskDispatchLog)
                    .filter(TaskDispatchLog.task_id == task_id)
                    .order_by(TaskDispatchLog.dispatch_round.desc())
                    .first()
                )
                if not last or last.assigned_id:
                    return False
                profile = last.profile if isinstance(last.profile, dict) else {}
                if not profile.get("unassignable") or last.created_at is None:
                    return False
                created = last.created_at
                if created.tzinfo is not None:
                    created = created.astimezone(timezone.utc).replace(tzinfo=None)
                current = now or datetime.now(timezone.utc).replace(tzinfo=None)
                if current.tzinfo is not None:
                    current = current.astimezone(timezone.utc).replace(tzinfo=None)
                return (current - created).total_seconds() < AssignmentWorker.UNASSIGNABLE_RETRY_SECONDS
            finally:
                db.close()
        except Exception:
            return False

    def _schedule_skill_learning(self, ticket: dict, result) -> None:
        """把技能反哺放到后台任务，不阻塞派单结果返回。"""
        try:
            profile = result.profile if isinstance(result.profile, dict) else {}
            dual_tree = profile.get("dual_tree") if isinstance(profile.get("dual_tree"), dict) else {}
            domains = str(dual_tree.get("domains") or "").strip()
            domain = domains.split("、")[0] if domains else ""
            if not domain or not result.engineer_id:
                return
            from ai.agents.AiDiagnosisPlatform.assigner.dual_tree.adapter import learn_skill_gap
            task = asyncio.create_task(learn_skill_gap(ticket, domain, result.engineer_id))
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
        except Exception as e:
            logger.debug(f"[派单] 技能反哺任务创建失败（忽略）: {e}")

    @staticmethod
    def _fetch_prev_assignee(task_id: int) -> Optional[str]:
        """取重派单前一轮的原处理人 users.id（读 task_dispatch_log 已存在的最新一条 assigned_id）。

        首次派单（无任何日志）→ 返回 None；重派单时本轮日志尚未写入，
        task_dispatch_log 最新一条即"上一轮"，其 assigned_id 就是被换掉的原处理人。
        """
        try:
            from app.models.task_dispatch_log import TaskDispatchLog
            from app.core.db import SessionLocal
            from sqlalchemy import select
            db = SessionLocal()
            try:
                row = db.execute(
                    select(TaskDispatchLog.assigned_id)
                    .where(TaskDispatchLog.task_id == task_id)
                    .order_by(TaskDispatchLog.dispatch_round.desc())
                    .limit(1)
                ).scalar_one_or_none()
                return row if row else None
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"查询上一轮原处理人失败 task_id={task_id}: {e}")
            return None

    @staticmethod
    def _is_unassigned(assigned_to) -> bool:
        return assigned_to is None or assigned_to == ""

    @staticmethod
    def _claim_unassigned(db, task_id: int, engineer_id: str, version=None) -> int:
        """CAS：仅当工单仍满足派单条件时才写回。"""
        from app.models.task import Task
        from sqlalchemy import func

        return (
            db.query(Task)
            .filter(Task.id == task_id, _pending_assignment(),
                    Task.metadata_info["dispatch_version"].as_string() == version)
            .update(
                {"assigned_to": engineer_id, "updated_at": func.now()},
                synchronize_session="fetch",
            )
        )

    @staticmethod
    def _update_task_assignee(task_id: int, result, version=None) -> bool:
        """将派单结果写回 tasks 表。有处理人时用 CAS，未指派路径不得清空别人刚派上的人。"""
        try:
            from app.models.task import Task, TaskOperationLog, OperationType
            from app.models.task_dispatch_log import TaskDispatchLog
            from app.core.db import SessionLocal
            from sqlalchemy import func, select
            from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import _parse_metadata

            db = SessionLocal()
            try:
                task = db.query(Task).filter(Task.id == task_id).first()
                if not task:
                    logger.warning(f"派单结果写回失败: task_id={task_id} 不存在")
                    return False

                engineer_id = result.engineer_id or None
                # 注意：派单成功只写 assigned_to，不改状态——工单保持「待处理」，
                # 由处理人「首次响应」（POST /{task_id}/respond）后才进入「处理中」。
                if engineer_id:
                    claimed = AssignmentWorker._claim_unassigned(db, task_id, engineer_id, version)
                    if claimed != 1:
                        db.rollback()
                        logger.info(
                            f"派单写回跳过: task_id={task_id} 已被指派或不再满足派单条件，不覆盖、不双写日志"
                        )
                        return False
                    db.refresh(task)
                else:
                    # 无人可派：不要把别人刚写上的 assigned_to 清成 None。
                    if not AssignmentWorker._is_unassigned(task.assigned_to):
                        db.rollback()
                        logger.info(
                            f"派单写回跳过: task_id={task_id} 已有处理人，unassignable 不落库"
                        )
                        return False

                    # 无人可派也会写日志和触发冷却，必须与重派串行并校验同一轮。
                    task = db.query(Task).filter(
                        Task.id == task_id, _pending_assignment(),
                        Task.metadata_info["dispatch_version"].as_string() == version,
                    ).populate_existing().with_for_update().first()
                    if task is None:
                        db.rollback()
                        return False

                prev_round = db.scalar(
                    select(func.coalesce(func.max(TaskDispatchLog.dispatch_round), 0))
                    .where(TaskDispatchLog.task_id == task.id)
                ) or 0
                prof = dict(result.profile or {})
                unassignable = bool(prof.get("unassignable")) and not engineer_id
                meta = dict(_parse_metadata(task.metadata_info))
                if unassignable:
                    # 冷却随每次尝试刷新，不改历史日志，也不增加重复轮次。
                    meta["dispatch_retry_at"] = _dispatch_epoch() + AssignmentWorker.UNASSIGNABLE_RETRY_SECONDS
                    task.metadata_info = meta
                    last = (
                        db.query(TaskDispatchLog)
                        .filter(TaskDispatchLog.task_id == task.id)
                        .order_by(TaskDispatchLog.dispatch_round.desc())
                        .first()
                    )
                    last_prof = last.profile if last and isinstance(last.profile, dict) else {}
                    if last and last_prof.get("unassignable") and not last.assigned_id:
                        logger.info(
                            f"Step7 仍无人可派，tip 已在第{last.dispatch_round}轮，仅刷新冷却时间 "
                            f"task_id={task_id}"
                        )
                        db.commit()
                        return True
                elif engineer_id:
                    meta.pop("dispatch_start_version", None)
                    meta.pop("dispatch_retry_at", None)
                    task.metadata_info = meta

                # ── 派单日志：统一落 task_dispatch_log（append-only，见需求方案 §4.2 §九-M1）。
                #    每轮派单（含首次）写一条；dispatch_round = 该工单已有最大轮次 + 1。
                #    与 tasks 更新、操作日志同一事务，保证强一致。 ──
                db.add(TaskDispatchLog(
                    task_id=task.id,
                    dispatch_round=int(prev_round) + 1,
                    preferred_id=result.preferred_id,
                    assigned_id=engineer_id or "",
                    confidence=result.confidence_score,
                    decision_type=result.decision_type,
                    reasoning=result.reasoning,
                    profile=prof or None,
                    candidates=result.candidates or None,
                    matched_pref=result.matched_pref,
                    name_collision=result.name_collision,
                    pinyin_match=result.pinyin_match,
                ))

                # 派单操作日志：与 backend/app/modules/tasks/api/task.py 的 STATUS_LABEL
                # 中文风格对齐；operator 用 AI 系统标识，与 _log_task_creation 的
                # "system" 兜底风格一致。日志与派单写入同一事务，保证强一致：
                # 要么工单已派单+日志齐全，要么整体回滚由下次扫描重试派单。
                if engineer_id:
                    _AI_OP = "ai_dispatch"
                    _AI_OP_NAME = "AI 派单"
                    engineer_name = result.engineer_name or engineer_id
                    db.add(TaskOperationLog(
                        task_id=task.id,
                        operation_type=OperationType.AI_ASSIGN,
                        operator=_AI_OP,
                        operator_name=_AI_OP_NAME,
                        detail={
                            "new_assignee": engineer_id,
                            "assignee_name": engineer_name,
                            "confidence_score": result.confidence_score,
                            "decision_type": result.decision_type,
                            "reasoning": (result.reasoning or "")[:500],
                        },
                        description=f"工单已派单给 {engineer_name}",
                    ))

                db.commit()
                return True
            finally:
                db.close()
        except Exception as e:
            logger.error(f"派单结果写回数据库失败: task_id={task_id}, error={e}", exc_info=True)
            return False

    def _index_lookback_since(self) -> datetime:
        if self._index_since is None:
            return datetime.now() - timedelta(hours=2)
        return self._index_since

    def _load_recently_finished(self, since: datetime) -> Optional[list]:
        """扫描窗口内新变成 resolved/closed 且已有处理人的工单。"""
        try:
            from app.models.task import Task, TaskStatus
            from app.core.db import SessionLocal
            from sqlalchemy import or_
            from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import (
                build_index_record,
            )

            db = SessionLocal()
            try:
                rows = (
                    db.query(Task)
                    .filter(
                        Task.status.in_([TaskStatus.RESOLVED, TaskStatus.CLOSED]),
                        Task.assigned_to.isnot(None),
                        Task.assigned_to != "",
                        or_(Task.resolved_at >= since, Task.closed_at >= since),
                    )
                    .all()
                )
                records = []
                for t in rows:
                    finished = t.resolved_at or t.closed_at or t.created_at
                    records.append(build_index_record(
                        ticket_id=t.id,
                        engineer_id=t.assigned_to,
                        title=t.title or "",
                        description=t.description or "",
                        task_type=t.task_type,
                        metadata=t.metadata_info,
                        finished_at=finished,
                    ))
                return records
            finally:
                db.close()
        except Exception as e:
            logger.error(f"查询待索引结单失败: {e}", exc_info=True)
            return None

    def _load_recent_misassigns(self, since: datetime) -> list:
        """窗口内可学习纠错：弹窗「派错了」+ 方案A下默认不准确的重新派单（×2/测试不算除外）。"""
        try:
            from sqlalchemy import func, or_
            from app.models.task import Task, TaskOperationLog, OperationType
            from app.core.db import SessionLocal
            from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import (
                build_index_record,
            )
            from ai.agents.AiDiagnosisPlatform.assigner.sync.reassign_stats import (
                correction_pair,
            )

            db = SessionLocal()
            try:
                learn_at_col = func.json_unquote(
                    func.json_extract(TaskOperationLog.detail, "$.learn_at")
                )
                since_iso = since.strftime("%Y-%m-%dT%H:%M:%S")
                rows = (
                    db.query(TaskOperationLog, Task)
                    .join(Task, Task.id == TaskOperationLog.task_id)
                    .filter(
                        TaskOperationLog.operation_type == OperationType.REASSIGN,
                        or_(
                            TaskOperationLog.created_at >= since,
                            learn_at_col >= since_iso,
                        ),
                    )
                    .all()
                )
                records = []
                for log, task in rows:
                    detail = log.detail if isinstance(log.detail, dict) else {}
                    pair = correction_pair(detail, log.description or "")
                    if not pair:
                        continue
                    from_id, to_id, reason = pair
                    if not _in_learn_window(log.created_at, detail.get("learn_at"), since):
                        continue
                    if not to_id:
                        continue
                    rec = build_index_record(
                        ticket_id=task.id,
                        engineer_id=to_id,
                        title=task.title or "",
                        description=task.description or "",
                        task_type=task.task_type,
                        metadata=task.metadata_info,
                        finished_at=log.created_at,
                    )
                    rec.update({
                        "feed_type": "reassign",
                        "from_assignee": from_id,
                        "rejected_id": from_id,
                        "reason": reason,
                        "point_key": f"reassign-{log.id}",
                    })
                    records.append(rec)
                return records
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"查询派错转派失败，本轮跳过纠错索引: {e}")
            return []

    async def _scan_and_index_closed(self):
        """把窗口内新结单 upsert 进 Qdrant；同一 ticket_id 覆盖写。开发者补索引仍作兜底。"""
        since = self._index_lookback_since()
        records = self._load_recently_finished(since)
        if records is None:
            return
        records = list(records) + list(self._load_recent_misassigns(since) or [])

        if records:
            from ai.agents.AiDiagnosisPlatform.assigner.sync.history_indexer import (
                index_history_records,
            )

            stats = await index_history_records(records)
            indexed = int(stats.get("indexed") or 0)
            skipped = int(stats.get("skipped") or 0)
            if indexed:
                logger.info(
                    f"结单增量索引: 成功 {indexed}/{stats.get('total', 0)} 条 "
                    f"(since={since.isoformat(timespec='seconds')})"
                )
            if indexed == 0 and skipped:
                return

        overlap = timedelta(seconds=max(30, self.interval * 2))
        self._index_since = datetime.now() - overlap

    async def stop(self, timeout: float = 10.0):
        """优雅停止 Worker"""
        logger.info("派单 Worker 正在停止...")
        self._stop.set()
        # 断开 Redis 连接，唤醒 pubsub.listen()
        if self._redis:
            try:
                await self._redis.aclose()
            except Exception:
                pass
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=timeout)
            except asyncio.TimeoutError:
                logger.warning(f"派单 Worker 停止超时 ({timeout}s)")

