"""AI ticket ↔ backend Task 适配层

把 AI 诊断 Agent 生成的 ticket dict 与 backend 的 tasks 表（app.models.task.Task）
双向映射。AI 专属字段（diagnosis / fault_code / robot_type 等）平铺进 metadata_info；
AI 来源用 source="ai" + external_id=session_id 幂等标识（借 tasks 表的
(source, external_id) 唯一约束）。

背景：backend 已完成 ticket→task 统一（MIGRATION.md Wave 2.2），AI 侧原本直连
legacy tickets 表，本模块让 AI 改为读写 tasks 表，与 backend 工单体系对齐。

实现纪律：
1. SQLAlchemy JSON 列不感知就地修改 → metadata_info 一律整体替换 dict。
2. (source, external_id) 唯一约束 → 同 session 重复 submit 走 upsert。
"""
import hashlib
import logging

logger = logging.getLogger("AI.task_adapter")

from app.core.db import SessionLocal
from app.models.task_metadata import final_resolution, invalidate_resolution
from app.models.task import Task, TaskStatus, TaskPriority, TaskType, TaskOperationLog, OperationType, TaskStep, TaskParticipant
from app.core.database import db_manager
from app.modules.tasks.participant_defaults import project_default_participants


def _normalize_task_attachments(items: list) -> list:
    """工单附件可能是 object_path 字符串或 {object_path,filename} 残缺 dict。"""
    try:
        from ai.agents.AiTaskPlatform.attachments.utils import normalize_attachment
    except Exception:
        normalize_attachment = None
    out = []
    for it in items or []:
        if normalize_attachment:
            n = normalize_attachment(it)
            if n:
                out.append(n)
            continue
        if isinstance(it, dict):
            out.append(it)
        elif isinstance(it, str) and it.strip():
            s = it.strip()
            out.append({
                "filename": s.rstrip("/").rsplit("/", 1)[-1],
                "path": s,
                "object_path": s,
            })
    return _dedup_attachments(out)


def _dedup_attachments(items: list) -> list:
    """按 object_path + filename 去重，保留首次出现顺序。
    防止 agent_state.attachments 累加时引入重复条目透传到 tasks.attachments。"""
    seen = set()
    result = []
    for it in items:
        if not isinstance(it, dict):
            continue
        key = (it.get("object_path"), it.get("filename"))
        if key in seen:
            continue
        seen.add(key)
        result.append(it)
    return result


def _resolve_operator_name(operator: str) -> str:
    """通过 username 解析显示名（查用户表兜底）。"""
    try:
        user = db_manager.get_user(operator)
        if user and user.get("name"):
            return user["name"]
    except Exception:
        pass
    return operator


AI_SOURCE = "ai"

# 优先级：中文 / 英文 → 枚举
_PRIORITY_TO_ENUM = {
    "紧急": TaskPriority.URGENT, "urgent": TaskPriority.URGENT,
    "高": TaskPriority.HIGH, "high": TaskPriority.HIGH,
    "中": TaskPriority.MEDIUM, "medium": TaskPriority.MEDIUM,
    "低": TaskPriority.LOW, "low": TaskPriority.LOW,
}

# 枚举 → 中文（反向映射，保持前端零改动）
_ENUM_TO_PRIORITY_CN = {
    TaskPriority.URGENT: "紧急",
    TaskPriority.HIGH: "高",
    TaskPriority.MEDIUM: "中",
    TaskPriority.LOW: "低",
}

# 类型：字符串 → 枚举（AI 的 type 值与 TaskType value 恰好 1:1）
_TYPE_TO_ENUM = {
    "problem": TaskType.PROBLEM,
    "bug": TaskType.BUG,
    "fix": TaskType.FIX,                       # USP快速提单"基线缺陷"勾选后使用
    "feature": TaskType.FEATURE,
    "requirement": TaskType.REQUIREMENT,   # USP快速提单"安排入基线"勾选后使用
    "support": TaskType.SUPPORT,
    "other": TaskType.OTHER,
}

# ticket dict → metadata_info 平铺的类型专属字段映射
_TICKET_META_FIELD_MAP = {
    "location": "location", "robot_type": "robot_type",
    "fault_code": "fault_code", "special_notes": "special_notes",
    "occurrence_time": "occurrence_time", "frequency": "frequency",
    "steps_to_reproduce": "steps_to_reproduce",
    "expected_result": "expected_result", "actual_result": "actual_result",
    "severity": "severity", "version": "version",
    "scenario": "scenario", "expected_effect": "expected_effect",
    "support_type": "support_type", "preferred_response": "preferred_response",
    # 派单提示（信息充分性信号，提单 LLM 输出 lacking/severe，信息充分不写键）
    "dispatch_hint": "dispatch_hint",
}


def _external_id_for(session_id: str) -> str:
    """session_id → external_id（≤64 字符）。

    ≤64 直存（便于人工排查）；超长走 sha1 截断 + h_ 前缀避免与直存冲突。
    完整 session_id 永远在 metadata_info.session_id，读取端不从 external_id 反推。
    """
    if not session_id:
        return ""
    if len(session_id) <= 64:
        return session_id
    return "h_" + hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:37]


def _priority_to_enum(value):
    return _PRIORITY_TO_ENUM.get((value or "中").strip(), TaskPriority.MEDIUM)


def _type_to_enum(value):
    return _TYPE_TO_ENUM.get((value or "other").strip(), TaskType.OTHER)


def _parse_naive_utc(value) -> "datetime | None":
    """ISO 字符串 → naive UTC datetime（剥时区）。

    前端 toISOString() 带时区后缀（如 2026-08-13T10:00:00.000Z，UTC）。
    DB 已强制会话 UTC（db.py 的 _ensure_utc_session），naive DateTime 列统一存 UTC，
    故 aware datetime 转 UTC 后剥时区即可（不能 +8，否则前端补 Z 会双重 +8）。
    解析失败返回 None。
    """
    if not value:
        return None
    try:
        from datetime import datetime as _dt, timezone as _tz
        _d = _dt.fromisoformat(str(value).replace("Z", "+00:00"))
        if _d.tzinfo is not None:
            _d = _d.astimezone(_tz.utc).replace(tzinfo=None)
        return _d
    except Exception:
        return None


def _resolve_step_name(step_id) -> "str | None":
    """按 curr_step_id 反查 task_steps 模板的 step_name（防前端传名被篡改）。"""
    if step_id is None:
        return None
    db = SessionLocal()
    try:
        row = db.query(TaskStep).filter(TaskStep.id == step_id).first()
        return row.step_name if row else None
    except Exception:
        return None
    finally:
        db.close()


def _init_task_step_sync(db, rec, fields_deadline_at):
    """为 AI 新建工单初始化协商节点（sync 版本，与 backend ticket_service::create_ticket L486-525 口径一致）。

    - 只取正常业务步骤（sequence >= 0），排除特殊 step（等待外部条件/前置工单）。
    - 优先级：rec 上已有的 curr_step_id（前端传了就尊重）→ 自动取 TaskStep 模板第一个正常节点。
    - TaskStep 表中若该 task_type 无匹配模板（极少数类型可能没有），则跳过，不报错。
    - 节点结束时间：显式传入 > rec.deadline_at > +7 天兜底。
    - DRAFT 状态跳过：草稿工单不初始化 step（与 ticket_dict_to_task_fields L293-298 语义一致），
      由用户点"启动工单"触发 update_ticket_status DRAFT→NEW 时再初始化（见 ticket_service.py::update_ticket_status）。
    """
    from datetime import datetime, timedelta, timezone

    # DRAFT 草稿不初始化 step — 等用户点击"启动工单"时再初始化
    if rec.status == TaskStatus.DRAFT:
        return

    # 如果前端显式传了 curr_step_id，尊重；否则自动取第一个正常节点
    if rec.curr_step_id is None:
        row = (
            db.query(TaskStep)
            .filter(
                TaskStep.task_type == rec.task_type,
                TaskStep.sequence >= 0,
            )
            .order_by(TaskStep.sequence.asc())
            .first()
        )
        if row is None:
            return  # 该 task_type 没有匹配的 step 模板 → 跳过
        rec.curr_step_id = row.id
        rec.curr_step_name = row.step_name or ''

    # 节点结束时间：前端显式传的 fields_deadline_at > rec.deadline_at > +7 天兜底
    if rec.curr_step_endtime is None:
        if fields_deadline_at is not None:
            rec.curr_step_endtime = fields_deadline_at
        elif rec.deadline_at is not None:
            rec.curr_step_endtime = rec.deadline_at
        else:
            rec.curr_step_endtime = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=7)

    # 若前端没传 deadline_at，用节点结束时间反填（下游 deadline_at 镜像 curr_step_endtime）
    if rec.deadline_at is None:
        rec.deadline_at = rec.curr_step_endtime

    db.commit()


def ticket_dict_to_task_fields(ticket: dict, created_by: str = "",
                               status: TaskStatus = TaskStatus.NEW) -> dict:
    """ticket dict → 可 Task(**fields) 的字段字典（不含 id / 时间戳，交给 server_default）。

    ``status`` 默认 NEW；快速提单「保存草稿」传 DRAFT。
    """
    is_draft = status == TaskStatus.DRAFT
    meta = {
        "session_id": ticket.get("session_id", ""),
        "ticket_ai_id": ticket.get("ticket_id", ""),
        "contact": ticket.get("contact", ""),
        "diagnosis": ticket.get("diagnosis") or {},
        "created_at_unix": ticket.get("created_at"),
    }
    # 类型专属字段平铺（仅写入非空值）
    for tk, mk in _TICKET_META_FIELD_MAP.items():
        if ticket.get(tk):
            meta[mk] = ticket[tk]
    # 远程方式（前端弹窗透传）：写入 metadata_info.remote_type，便于详情页展示/后续筛选。
    # 路径：ChatPanel 转工单确认弹窗 / 系统任务新建弹窗 → overrides.attachments+remote_type
    # → ticket_dict_to_task_fields 落库。值约定：todesk / sunflower / other / ''。
    if ticket.get("remote_type"):
        meta["remote_type"] = ticket["remote_type"]
    # USP 产品版本（ORS-1332）：快速提单选定的版本 {id, semver}，供详情页展示/
    # 版本维度筛选。只收结构化对象，格式不对不落库（防止前端传任意值）。
    _usp_ver = ticket.get("usp_version")
    if isinstance(_usp_ver, dict):
        _vid = str(_usp_ver.get("id") or "").strip()
        _vsv = str(_usp_ver.get("semver") or "").strip()
        if _vid and _vsv:
            meta["usp_version"] = {"id": _vid, "semver": _vsv}
    # 版本待定（ORS-1332）：提单时不知道版本，先落标记；后续确认版本后
    # 在工单里关联（metadata_info.usp_version + 清掉 pending）。
    if not meta.get("usp_version") and ticket.get("usp_version_pending"):
        meta["usp_version_pending"] = True
    # USP产品快速提单标记：详情页据此走专属精简界面（无协商节点）
    if ticket.get("quick_intake"):
        meta["quick_intake"] = True
    # 引用历史工单：来源工单关系（工具面板「引用历史工单」提扩展单时写入）
    # 多引用（最多 3 张）：source_ticket_id/title 保留首张兼容旧字段，
    # source_ticket_ids/source_ticket_titles 存完整来源列表。
    _src_ids_raw = ticket.get("source_ticket_ids")
    _src_ids: list = []
    if isinstance(_src_ids_raw, (list, tuple)):
        for _x in _src_ids_raw:
            try:
                _v = int(_x)
            except (TypeError, ValueError):
                continue
            if _v > 0 and _v not in _src_ids:
                _src_ids.append(_v)
    if not _src_ids:
        _src_id = ticket.get("source_ticket_id")
        try:
            _src_int = int(_src_id) if _src_id else 0
        except (TypeError, ValueError):
            _src_int = 0
        if _src_int > 0:
            _src_ids = [_src_int]
    _src_ids = _src_ids[:3]
    if _src_ids:
        meta["source_ticket_id"] = _src_ids[0]
        meta["source_ticket_ids"] = _src_ids
        _src_title = str(ticket.get("source_ticket_title") or "").strip()
        if _src_title:
            meta["source_ticket_title"] = _src_title[:120]
        _titles_raw = ticket.get("source_ticket_titles")
        _titles: list = []
        if isinstance(_titles_raw, (list, tuple)):
            _titles = [str(x or "").strip()[:120] for x in _titles_raw]
        if not _titles and _src_title:
            _titles = [_src_title[:120]]
        if _titles and any(_titles):
            meta["source_ticket_titles"] = [
                (_titles[i] if i < len(_titles) else "") for i in range(len(_src_ids))
            ]
    # feature 类型的 source 存为 feature_source，避开 Task.source 列名
    if ticket.get("type") == "feature" and ticket.get("source"):
        meta["feature_source"] = ticket["source"]

    ext_id = _external_id_for(ticket.get("session_id", ""))
    # 同一会话多次转单时，ticket_seq 确保 external_id 唯一
    if ticket.get("ticket_seq"):
        ext_id = f"{ext_id}#{ticket['ticket_seq']}"
    from app.core.user_identity import to_user_id
    created_by_id = to_user_id(created_by) or created_by or ""
    # 快速提单需求单：弹窗里「指派给谁」选定的用户 → tasks.assigned_to。
    # 已预指派的任务不会被 AI 派单 Worker 重新派（Worker 只扫 assigned_to 为空的 new 单）。
    _assigned_raw = str(ticket.get("assigned_to") or "").strip()
    _assigned_to = (to_user_id(_assigned_raw) or _assigned_raw) if _assigned_raw else None
    if is_draft:
        # 草稿不写 tasks.assigned_to：否则会出现在被指派人的「待我处理」。
        # 目标处理人存 metadata.draft_assigned_to，正式提交时再写回。
        if _assigned_to:
            meta["draft_assigned_to"] = _assigned_to
        _assigned_to = None

    # 协商阶段（当前步骤）：提单弹窗必填，前端传 curr_step_id；step_name 由后端
    # 按 id 反查 task_steps 模板补齐（防前端传名被篡改/与模板不一致）。
    # curr_step_endtime 为阶段完成时间（SLA），前端 ISO 字符串 → naive UTC DateTime。
    curr_step_id = None
    curr_step_name = None
    _sid_raw = ticket.get("curr_step_id")
    if _sid_raw:
        try:
            curr_step_id = int(_sid_raw)
        except (TypeError, ValueError):
            curr_step_id = None
    if curr_step_id is not None:
        curr_step_name = _resolve_step_name(curr_step_id)
    curr_step_endtime = _parse_naive_utc(ticket.get("curr_step_endtime"))
    # deadline_at 对用户不可见，镜像 curr_step_endtime（阶段截止时间）；显式传了 deadline_at 则优先。
    deadline = _parse_naive_utc(ticket.get("deadline_at")) or curr_step_endtime
    if is_draft:
        # 草稿没有正式提单的协商节点/截止时间，避免列表出现「时间节点待确认」
        curr_step_id = None
        curr_step_name = None
        curr_step_endtime = None
        deadline = None

    # 业务专属日期列（从 metadata_info 提升到 tasks 表的强类型列）：
    # 需求单期望交付 / 版本单计划发布 —— 前端传 ISO 或 YYYY-MM-DD，
    # _parse_naive_utc 都能吃（纯日期 Python 3.7+ fromisoformat 直接解析为 00:00:00）
    expected_delivery_date = _parse_naive_utc(ticket.get("expected_delivery_date"))
    planned_release_at = _parse_naive_utc(ticket.get("planned_release_at"))

    return {
        "title": ticket.get("title", "") or "",
        "description": ticket.get("description", "") or "",
        "task_type": _type_to_enum(ticket.get("type")),
        "priority": _priority_to_enum(ticket.get("priority")),
        "status": status,
        "created_by": created_by_id,
        "assigned_to": _assigned_to,
        "source": AI_SOURCE,
        "project_name": ticket.get("project", "") or "",
    "project_id": ticket.get("project_id", "") or "",
        "external_id": ext_id,
        "external_url": None,
        "attachments": _dedup_attachments(ticket.get("attachments") or []),
        "tags": ["ai_generated"],
        "metadata_info": meta,
        "deadline_at": deadline,
        # 业务专属时间列
        "expected_delivery_date": expected_delivery_date,
        "planned_release_at": planned_release_at,
        "curr_step_id": curr_step_id,
        "curr_step_name": curr_step_name,
        "curr_step_endtime": curr_step_endtime,
    }


def task_to_dict(task: Task) -> dict:
    """Task → 兼容老 tickets 表字段名的字典（priority 反向映射回中文）。"""
    meta = task.metadata_info or {}
    # 发起人/处理人 + 显示名（与列表接口 /memory/tickets/all 口径一致）；
    # user_map 查询失败时降级为空，不影响主流程。
    created_by = task.created_by or ""
    assigned_to = task.assigned_to or ""
    created_by_name = created_by
    assigned_to_name = assigned_to
    try:
        from app.services.user_service import UserService
        user_map = UserService.get_user_map()
        created_by_name = user_map.get(created_by, created_by) if created_by else ""
        assigned_to_name = user_map.get(assigned_to, assigned_to) if assigned_to else ""
    except Exception:
        pass
    return {
        "id": task.id,
        # 数字 Task.id 即任务服务（/api/tasks）的工单号，前端催办/上报/评论/撤回都依赖它。
        # 此前缺失该字段，导致从 MySQL 降级的工单进入详情页时 ticket_id 为空、按钮报「工单号缺失」。
        "ticket_id": task.id,
        "session_id": meta.get("session_id", ""),
        "ticket_ai_id": meta.get("ticket_ai_id", ""),
        "title": task.title or "",
        "description": task.description or "",
        "type": task.task_type.value if task.task_type else "other",
        "priority": _ENUM_TO_PRIORITY_CN.get(task.priority, "中"),
        "status": task.status.value if task.status else "pending",
        "contact": meta.get("contact", ""),
        "location": meta.get("location", ""),
        "robot_type": meta.get("robot_type", ""),
        "fault_code": meta.get("fault_code", ""),
        "occurrence_time": meta.get("occurrence_time", ""),
        "frequency": meta.get("frequency", ""),
        "severity": meta.get("severity", ""),
        "scenario": meta.get("scenario", ""),
        "expected_effect": meta.get("expected_effect", ""),
        "support_type": meta.get("support_type", ""),
        "preferred_response": meta.get("preferred_response", ""),
        "special_notes": meta.get("special_notes", ""),
        "steps_to_reproduce": meta.get("steps_to_reproduce", ""),
        "expected_result": meta.get("expected_result", ""),
        "actual_result": meta.get("actual_result", ""),
        "version": meta.get("version", ""),
        "feature_source": meta.get("feature_source", ""),
        "project": task.project_name or "",
    "project_id": task.project_id or "",
        # 截止时间：DateTime → ISO 字符串（前端 formatDeadlineAbsolute 消费）
        "deadline_at": task.deadline_at.isoformat() if task.deadline_at else "",
        "attachments": task.attachments or [],
        "attachment_analysis": task.attachment_analysis or {},
        "diagnosis": meta.get("diagnosis") or {},
        **({"source_ticket_id": meta.get("source_ticket_id"),
            "source_ticket_title": meta.get("source_ticket_title", ""),
            "source_ticket_ids": meta.get("source_ticket_ids")
            or [meta.get("source_ticket_id")],
            "source_ticket_titles": meta.get("source_ticket_titles")
            or [meta.get("source_ticket_title", "")]}
           if meta.get("source_ticket_id") else {}),
        "source": task.source or AI_SOURCE,
        "created_by": created_by,
        "created_by_name": created_by_name,
        "assigned_to": assigned_to,
        "assigned_to_name": assigned_to_name,
        # 创建/更新时间：DateTime → 显式 ISO 字符串（与 deadline_at 同口径），
        # 避免依赖 FastAPI 隐式序列化 naive datetime（无时区后缀、口径不统一）。
        "created_at": task.created_at.isoformat() if task.created_at else "",
        "updated_at": task.updated_at.isoformat() if task.updated_at else "",
        # 当前步骤：关联 task_steps 模板，名称/结束时间冗余存 tasks 行便于直接展示
        "curr_step_id": task.curr_step_id if hasattr(task, "curr_step_id") else None,
        "curr_step_name": task.curr_step_name if hasattr(task, "curr_step_name") else None,
        "curr_step_endtime": (
            task.curr_step_endtime.isoformat()
            if hasattr(task, "curr_step_endtime") and task.curr_step_endtime else None
        ),
    }


def _fill_usp_default_participant_roles(db, task_id: int, task_type, metadata_info: dict) -> None:
    """需求单/基线缺陷单自动填充 USP 版本配置的默认业务角色参与人。

    与 backend ticket_service::create_ticket / submit_ticket_draft 的逻辑完全同构——
    AI 侧 upsert_task 直写 tasks 表，不经过 backend HTTP 接口，所以这里必须自己补。
    失败不阻塞提单（异常被吞掉）。
    """
    try:
        from app.modules.tasks.usp_participant_sync import fetch_default_participants
        from app.models.task import TaskParticipantRole

        _tt_val = getattr(task_type, "value", str(task_type)).lower() if task_type else ""
        if _tt_val not in ("requirement", "fix"):
            return

        _usp = metadata_info or {}
        _usp_ver = _usp.get("usp_version") if isinstance(_usp, dict) else None
        _vid = ""
        if isinstance(_usp_ver, dict):
            _vid = str(_usp_ver.get("id") or "").strip()
        if not _vid:
            return

        defaults = fetch_default_participants(db, _tt_val, _vid)
        if not defaults:
            return

        total_rows = 0
        for role_name, usernames in defaults.items():
            if not usernames:
                continue
            for username in usernames:
                exists = db.query(TaskParticipantRole).filter(
                    TaskParticipantRole.task_id == task_id,
                    TaskParticipantRole.username == username,
                    TaskParticipantRole.role == role_name,
                ).first()
                if exists:
                    continue
                db.add(TaskParticipantRole(
                    task_id=task_id,
                    username=username,
                    role=role_name,
                    set_by="usp_default",
                ))
                total_rows += 1
        if total_rows > 0:
            db.commit()
            logger.info("[task_adapter] 工单 %s (type=%s) 预填 USP 默认参与人 %d 条",
                        task_id, _tt_val, total_rows)
    except Exception:
        # SQLAlchemy 异常后 session 进入 rollback-required 状态，必须 rollback
        # 才能让后续 db.refresh()/db.expunge() 正常执行，否则会抛
        # PendingRollbackError；同时避免已 db.add() 的半截数据被后续 commit 带出。
        try:
            db.rollback()
        except Exception:
            pass  # rollback 本身失败（如 session 已 close），彻底放弃
        logger.warning("[task_adapter] 拉取 USP 默认参与人失败(忽略): task_id=%s",
                       task_id, exc_info=True)


def _sync_task_participants(db, task_id: int, participants, project_id: str = "", project_name: str = "", task_type=None, title: str = "") -> None:
    """需求单「相关参与人」落 task_participants（幂等追加，不清除已有）。

    入参兼容 username 字符串或 {id, username, name} 字典；表里存 username
    （与评论端点写入口径一致）。项目工单额外追加默认相关参与人（不发通知）。
    失败由调用方吞掉，不阻塞提单。
    """
    usernames = []
    for p in (participants or []):
        if isinstance(p, dict):
            u = str(p.get("username") or p.get("id") or "").strip()
        else:
            u = str(p or "").strip()
        if u and u not in usernames:
            usernames.append(u)
    for u in project_default_participants(project_id, project_name, task_type, title):
        if u not in usernames:
            usernames.append(u)
    if not usernames:
        return
    for u in usernames:
        exists = db.query(TaskParticipant).filter(
            TaskParticipant.task_id == task_id,
            TaskParticipant.username == u,
        ).first()
        if not exists:
            db.add(TaskParticipant(task_id=task_id, username=u))
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise


def upsert_task(ticket: dict, created_by: str = "",
                status: TaskStatus | None = None, draft: bool = False) -> Task:
    """按 (source='ai', external_id) 幂等写入 task。

    同一 session_id 重复 submit 只更新同一行（修复重复提单）；不存在则新建。
    metadata_info 整体替换以保证 SQLAlchemy JSON 列感知变更。

    ``draft=True`` 时新建草稿（DRAFT），已有行也只允许草稿更新；
    ``status`` 为 None 时沿用旧行为（新建 NEW、已有行不改状态）。
    """
    target_status = TaskStatus.DRAFT if draft else (
        status if status is not None else TaskStatus.NEW)
    fields = ticket_dict_to_task_fields(ticket, created_by, target_status)
    db = SessionLocal()
    try:
        existing = db.query(Task).filter(
            Task.source == AI_SOURCE,
            Task.external_id == fields["external_id"],
        ).with_for_update().first()
        if existing:
            # 只允许重试更新仍未接手的新单或原草稿，迟到的请求返回已有结果。
            if existing.status != TaskStatus.DRAFT and (
                draft or existing.status != TaskStatus.NEW or existing.assigned_to
                or (existing.metadata_info or {}).get("dispatch_waiting_start")
            ):
                db.expunge(existing)
                return existing
            if existing.status == TaskStatus.NEW and fields.get("curr_step_id") is None:
                # 未传节点的重复请求不能抹掉首次提单自动初始化的节点。
                fields["curr_step_id"] = existing.curr_step_id
                fields["curr_step_name"] = existing.curr_step_name
            # 重复提单只替换提单模块维护的键，保留讨论、派单及其他模块的运行状态。
            previous = dict(existing.metadata_info or {})
            incoming = fields["metadata_info"]
            if (existing.title != fields["title"] or existing.description != fields["description"]
                    or previous.get("diagnosis") != incoming.get("diagnosis")):
                invalidate_resolution(previous)
            for key in (*_TICKET_META_FIELD_MAP.values(), "remote_type", "draft_assigned_to", "feature_source",
                        "source_ticket_id", "source_ticket_ids", "source_ticket_title", "source_ticket_titles"):
                previous.pop(key, None)
            if incoming.get("usp_version"):
                previous.pop("usp_version_pending", None)
            elif incoming.get("usp_version_pending"):
                previous.pop("usp_version", None)
            existing.title = fields["title"]
            existing.description = fields["description"]
            existing.task_type = fields["task_type"]
            existing.priority = fields["priority"]
            existing.attachments = fields["attachments"]
            existing.metadata_info = {**previous, **incoming}
            # 弹窗编辑的截止时间：None 表示用户没选（保持原值），非 None 才更新
            if fields.get("deadline_at") is not None:
                existing.deadline_at = fields["deadline_at"]
            # 协商阶段：curt_step_* 直接覆盖（提单时确定，重复 submit 幂等更新为最新选择）
            existing.curr_step_id = fields.get("curr_step_id")
            existing.curr_step_name = fields.get("curr_step_name")
            if fields.get("curr_step_endtime") is not None:
                existing.curr_step_endtime = fields["curr_step_endtime"]
            # 需求单指派：已指定处理人时写回（空值不清除，避免补充轮误清）
            if fields.get("assigned_to"):
                existing.assigned_to = fields["assigned_to"]
            # 业务专属日期列：显式传了才更新（None 表示用户没改，保持原值）
            if fields.get("expected_delivery_date") is not None:
                existing.expected_delivery_date = fields["expected_delivery_date"]
            if fields.get("planned_release_at") is not None:
                existing.planned_release_at = fields["planned_release_at"]
            # 如果传入的 created_by 非空且比已有值更准确（非 system/unknown），则更新
            if created_by and existing.created_by in ("system", "unknown", ""):
                from app.core.user_identity import to_user_id
                existing.created_by = to_user_id(created_by) or created_by
            db.commit()
            db.refresh(existing)
            # 问题文档：不存在则创建（已存在不覆盖，保护接单人的补充）
            _create_spec_doc_if_absent(db, existing.id, ticket.get("spec_doc"), created_by)
            try:
                _sync_task_participants(db, existing.id, ticket.get("participants"), fields.get("project_id", "") if fields.get("status") != TaskStatus.DRAFT else "", fields.get("project_name", ""), fields.get("task_type"), fields.get("title", ""))
            except Exception:
                logger.warning("[task_adapter] 参与人写入失败(忽略): task_id=%s",
                               existing.id, exc_info=True)
            # AI 侧直写 DB，绕过 backend HTTP 接口，需自己补 USP 默认业务角色参与人。
            # 不再跳过 DRAFT：快速提单默认走草稿保存，跳过会导致 requirement/fix
            # 永远没默认参与人；函数内部已有幂等判重 + task_type 白名单（仅 requirement/fix），
            # 草稿阶段填好，启动/转正时不会覆盖用户可能做的手动编辑。
            _fill_usp_default_participant_roles(db, existing.id, fields.get("task_type"), fields.get("metadata_info"))
            # _sync_task_participants / _fill_usp_default_participant_roles 内部 commit 会过期
            # existing 的属性，先 refresh 再 expunge，否则调用方访问 record.id 触发 DetachedInstanceError
            db.refresh(existing)
            db.expunge(existing)  # 脱离 session，避免返回后 DetachedInstanceError
            return existing
        rec = Task(**fields)
        db.add(rec)
        db.commit()
        # 初始化协商节点（与 backend ticket_service.py::create_ticket 口径一致）：
        # AI 服务直写 tasks 表，不经过 create_ticket，原逻辑在 AI 链路里是缺的，
        # 导致 AI 创建的 BUG/FIX/FEATURE 等工单 curr_step_id=null → 前端「工单阶段性处理」卡片整卡隐藏。
        try:
            _init_task_step_sync(db, rec, fields.get("deadline_at"))
        except Exception:
            logger.warning("[task_adapter] 步骤初始化失败(忽略): task_id=%s", rec.id, exc_info=True)
        db.refresh(rec)
        # 写入操作日志：创建工单 + 初始状态变更（source='ai' 的工单也补日志）
        _log_task_creation(db, rec, created_by)
        # 问题文档落库（提单时上传/在线编写的完整问题文档）
        _create_spec_doc_if_absent(db, rec.id, ticket.get("spec_doc"), created_by)
        try:
            _sync_task_participants(db, rec.id, ticket.get("participants"), fields.get("project_id", "") if fields.get("status") != TaskStatus.DRAFT else "", fields.get("project_name", ""), fields.get("task_type"), fields.get("title", ""))
        except Exception:
            logger.warning("[task_adapter] 参与人写入失败(忽略): task_id=%s",
                           rec.id, exc_info=True)
        # AI 侧直写 DB，绕过 backend HTTP 接口，需自己补 USP 默认业务角色参与人。
        # 不再跳过 DRAFT（同更新路径：函数内部幂等 + task_type 白名单）。
        _fill_usp_default_participant_roles(db, rec.id, fields.get("task_type"), fields.get("metadata_info"))
        # _log_task_creation / _sync_task_participants / _fill_usp_default_participant_roles 内部的 commit
        # 会过期 rec 的属性，需先 refresh 再 expunge，否则返回后调用方访问 record.id 会触发
        # DetachedInstanceError（首次提单报错、二次成功）
        db.refresh(rec)
        db.expunge(rec)  # 脱离 session，避免返回后 DetachedInstanceError
        return rec
    finally:
        db.close()


def bind_proxy_relation(task_id: int, on_behalf_of: str, created_by: str = "") -> dict:
    """AI 转工单入口的代提关系落地（pending）—— 补齐 on_behalf_of 断链。

    背景：AI 转工单走 `upsert_task` 直写 tasks 表，不经过
    `backend/app/modules/tasks/services/ticket_service.py` 的 `create_ticket`，
    此前 ``overrides.on_behalf_of`` 在这里被静默丢弃 → `task_proxy_relation`
    无记录 → 列表/详情看不到「代 XX」标记、被代理人收不到提醒。
    本函数与 `create_ticket` 的 `_resolve_principal` + `create_relation` 同口径。

    校验（不通过抛 ValueError，由调用方记录并回传前端，**不静默**）：
      - 被代理人必须是注册在职用户（微信模板消息依赖 openid，停用用户收不到）
      - 不能为本人代提（无意义，直接提交即可）

    幂等：同工单已有关系时复用既有记录（关系一对一、创建时确定、全程不变）。

    Returns:
        ``{"relation_id", "agent_id", "agent_name", "principal_id",
        "principal_name", "created"}``；``on_behalf_of`` 为空时返回 ``{}``。
    """
    raw = (on_behalf_of or "").strip()
    if not raw:
        return {}

    from app.core.user_identity import same_identity, to_user_id, to_username
    from app.models.identity import UserDB
    from app.models.task_proxy_relation import (
        ProxyRelationSource,
        ProxyRelationStatus,
        TaskProxyRelation,
    )
    from app.services.user_service import UserService

    agent_id = to_user_id(created_by) or created_by or ""
    db = SessionLocal()
    try:
        user = (
            db.query(UserDB)
            .filter((UserDB.id == raw) | (UserDB.username == raw))
            .first()
        )
        if not user:
            raise ValueError("被代理人不存在，代提未生效")
        if (getattr(user, "status", "") or "").lower() != "active":
            raise ValueError("被代理人已停用，无法代提（将收不到提醒）")
        principal_id = (user.id or "").strip()
        if not principal_id:
            raise ValueError("被代理人身份异常，代提未生效")
        if agent_id and same_identity(agent_id, principal_id):
            raise ValueError("请勿为本人代提，直接提交即可")

        existing = (
            db.query(TaskProxyRelation)
            .filter(TaskProxyRelation.task_id == task_id)
            .first()
        )
        if existing:
            rel, created = existing, False
        else:
            rel = TaskProxyRelation(
                task_id=task_id,
                agent_id=agent_id,
                agent_username=to_username(agent_id),
                principal_id=principal_id,
                principal_username=to_username(principal_id),
                relation_status=ProxyRelationStatus.PENDING,
                source=ProxyRelationSource.MANUAL,
            )
            db.add(rel)
            db.commit()
            db.refresh(rel)
            created = True

        user_map = UserService.get_user_map() or {}
        return {
            "relation_id": rel.id,
            "agent_id": rel.agent_id,
            "agent_name": user_map.get(rel.agent_id) or rel.agent_username or rel.agent_id,
            "principal_id": rel.principal_id,
            "principal_name": (
                user_map.get(rel.principal_id) or rel.principal_username or rel.principal_id
            ),
            "created": created,
        }
    finally:
        db.close()


def rename_chat_record_attachments(task_id: int) -> bool:
    """入库后把对话记录附件 filename 改为「工单{task_id}对话记录.{ext}」。
    附件生成于入库前（拿不到工单 id），filename 先用日期占位（对话记录_YYYYMMDD.md）
    ——同一天多张工单的附件同名，下载时无法区分（0907 派单同事反馈）。入库拿到
    task_id 后回改显示名；MinIO object_path 不动。失败仅记日志，不影响工单。"""
    try:
        from pathlib import Path as _P
        db = SessionLocal()
        try:
            task = db.query(Task).filter(Task.id == task_id).first()
            if not task or not task.attachments:
                return False
            atts = [dict(a) if isinstance(a, dict) else a for a in task.attachments]
            hit = False
            for a in atts:
                if isinstance(a, dict) and (a.get("filename") or "").startswith("对话记录_"):
                    ext = _P(a["filename"]).suffix or ".md"
                    a["filename"] = f"工单{task_id}对话记录{ext}"
                    hit = True
            if not hit:
                return False
            task.attachments = atts  # JSON 列纪律：整体替换
            db.commit()
            return True
        finally:
            db.close()
    except Exception:
        return False


def _create_spec_doc_if_absent(db, task_id, spec_doc, created_by: str = "") -> None:
    """提单时若带「问题文档」，落 task_spec_doc（仅当不存在）。

    已存在则跳过：重复提单/接单人已编辑时绝不覆盖协作内容（详见设计评审结论）。
    失败不阻塞主流程（任务已入库），仅记日志。
    """
    if not spec_doc or not isinstance(spec_doc, dict):
        return
    content = (spec_doc.get("content") or "").strip()
    if not content:
        return
    try:
        from app.models.task import TaskSpecDoc
        existing = db.query(TaskSpecDoc).filter(TaskSpecDoc.task_id == task_id).first()
        if existing:
            return
        db.add(TaskSpecDoc(
            task_id=task_id,
            content=content,
            content_type="markdown",
            source=spec_doc.get("source") or "inline",
            source_files=spec_doc.get("source_files") or [],
            revision=1,
            created_by=created_by or "",
            updated_by=created_by or "",
        ))
        db.commit()
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            f"[task_adapter] 写入问题文档失败 task={task_id}: {e}"
        )
        try:
            db.rollback()
        except Exception:
            pass


def _log_task_creation(db, task: Task, created_by: str) -> None:
    """AI 创建工单后补写操作日志（create + status_change 初始主节点）。

    失败不阻塞主流程（工单已入库），仅记日志。
    """
    try:
        operator = created_by or "system"
        resolved_name = _resolve_operator_name(operator)
        status_val = task.status.value if hasattr(task.status, 'value') else str(task.status)
        # create 操作日志
        db.add(TaskOperationLog(
            task_id=task.id,
            operation_type=OperationType.CREATE,
            operator=operator,
            operator_name=resolved_name,
            to_status=status_val,
            description=f"{resolved_name} 创建了工单（AI 诊断）",
        ))
        # status_change 主节点：状态从无 → new
        db.add(TaskOperationLog(
            task_id=task.id,
            operation_type=OperationType.STATUS_CHANGE,
            operator=operator,
            operator_name=resolved_name,
            to_status=status_val,
            detail={"from": None, "to": status_val},
            description=f"工单状态变更为「{status_val}」",
        ))
        db.commit()
    except Exception as e:
        # 日志失败不回滚工单（已 commit），仅记错误
        import logging
        logging.getLogger(__name__).warning(
            f"Failed to log task creation for task {task.id}: {e}"
        )
        try:
            db.rollback()
        except Exception:
            pass


def public_summary_meta(db, task_id, metadata):
    """旧摘要可能混有内部评论。有内部评论时只信任按公开范围重新生成的摘要。"""
    meta = dict(metadata or {})
    if meta.get("ai_summary") and not meta.get("ai_summary_public_only"):
        from app.models.task import TaskComment
        if db.query(TaskComment.id).filter(
            TaskComment.task_id == task_id, TaskComment.is_public.is_(False)
        ).first():
            for key in ("ai_summary", "ai_summary_at", "ai_summary_last_comment_id"):
                meta.pop(key, None)
    return meta


def load_task_context_dict(task_id) -> dict:
    """任务 Agent _load_task_context：读 task + 解构 diagnosis。

    额外合并最近评论（task_comments）里上传的附件（讨论区补发的截图/日志），
    使 AI 能解析到用户评论时上传的图片/日志，避免"没收到附件"的误判。
    """
    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == int(task_id)).first()
        if not task:
            return {}
        base = task_to_dict(task)
        base["attachments"] = _normalize_task_attachments(base.get("attachments") or [])
        diag = base.get("diagnosis") or {}
        base["problem_summary"] = diag.get("problem_summary", "")
        base["hypotheses"] = diag.get("hypotheses") or []
        base["ruled_out"] = diag.get("ruled_out") or []
        base["collected_info"] = diag.get("collected_info") or {}
        base["diagnosis_rounds"] = diag.get("rounds", 0)

        # 工程师填写的解决方式与 AI 讨论摘要（存于 metadata_info 顶层，非 diagnosis 内）：
        # resolution_summary 是「结束工单」时工程师填写的真实解决方式（唯一实际写入来源），
        # ai_summary 是 AI 讨论摘要。@# 引用读取解决方式必须从这里取，而非 diagnosis.solution。
        meta = task.metadata_info or {}
        base["resolution_summary"] = final_resolution(meta)
        base["discussion_revision"] = meta.get("ai_summary_revision")
        base["ai_summary"] = public_summary_meta(db, task.id, meta).get("ai_summary", "")
        # 诊断报告结构化摘要（diagnose_flow 写入，discuss 引用）
        base["diag_summary"] = meta.get("diag_summary") or None

        # 合并最近评论（task_comments）上传的附件，复用 _dedup_attachments 去重
        comment_atts = _collect_comment_attachments(db, int(task_id))
        if comment_atts:
            base["attachments"] = _dedup_attachments(
                (base.get("attachments") or []) + comment_atts
            )
        return base
    finally:
        db.close()


_COMMENT_ATTACHMENT_LIMIT = 50
# 讨论轮次很多时，最近几十条往往是空附件的 @U老师 / AI 回复。
# 空列表 [] 在 SQL 里不是 NULL，会占满旧的 30 条窗口，把更早的日志评论挤掉。
_COMMENT_SCAN_ROWS = 300


def _raw_comment_attachment_items(attachments) -> list:
    """抽出一条评论里真正有内容的附件，跳过 [] / None / 空白。"""
    items = []
    for att in attachments or []:
        if isinstance(att, str) and att.strip():
            s = att.strip()
            # 发评论失败时可能把 temp_id UUID 写进 attachments，那不是对象路径
            if "/" not in s:
                continue
            items.append(s)
        elif isinstance(att, dict) and (
            att.get("object_path") or att.get("path") or att.get("url") or att.get("filename")
        ):
            items.append(att)
    return items


def _normalize_comment_attachment_items(items: list, presign=True) -> list:
    """把评论附件条目收成 AI 可用的 {filename, path, object_path}。"""
    import logging
    _log = logging.getLogger(__name__)
    result: list = []
    minio_client = None
    if presign:
        try:
            from ai.core.minio_client import minio_client as _mc
            minio_client = _mc
        except Exception as e:
            _log.warning(f"[task_adapter] 评论附件 MinIO 不可用: {e}")
    try:
        from ai.agents.AiTaskPlatform.attachments.utils import normalize_attachment
    except Exception:
        normalize_attachment = None
    for item in items:
        if normalize_attachment:
            try:
                norm = normalize_attachment(item)
            except Exception:
                norm = None
        elif isinstance(item, dict):
            norm = item
        elif isinstance(item, str) and item.strip():
            s = item.strip()
            fname = s.rstrip("/").rsplit("/", 1)[-1]
            norm = {"filename": fname, "path": s, "object_path": s}
        else:
            norm = None
        if not norm:
            continue
        obj = norm.get("object_path") or ""
        if presign and minio_client and obj and not str(norm.get("path") or "").startswith("http"):
            try:
                url = minio_client.get_presigned_url(obj, expires_minutes=10)
                if url:
                    norm["path"] = url
            except Exception as e:
                _log.debug(f"[task_adapter] 评论附件 presign 失败 {obj}: {e}")
        result.append(norm)
        if len(result) >= _COMMENT_ATTACHMENT_LIMIT:
            break
    return result


def normalize_comment_attachments(items: list) -> list:
    """评论附件原始 JSON 条目 → AI 可用的 {filename, path, object_path}（含 presign）。

    供 discuss 合并“被引用评论”的图片/文件附件使用，与最近评论附件收集同一套归一逻辑。
    """
    return _normalize_comment_attachment_items(items)


def _collect_comment_attachments(db, task_id: int) -> list:
    """收集该工单最近评论里上传的附件，转成 AI 可解析的附件 dict 列表。

    task_comments.attachments 为 {bucket}/{object} 字符串（讨论区上传的截图/日志），
    这里转成 {filename, path=MinIO 预签名 URL, object_path} 字典，
    供 parse_attachments / analyze_images / extract_log_paths 统一读取。
    presign 失败时降级保留 bucket/object 原值（MinIO 直读仍可落地）。
    """
    import logging
    _log = logging.getLogger(__name__)
    result: list = []
    try:
        from app.models.task import TaskComment
        rows = (
            db.query(TaskComment)
            .filter(TaskComment.task_id == task_id, TaskComment.is_public.is_(True))
            .order_by(TaskComment.created_at.desc())
            .limit(_COMMENT_SCAN_ROWS)
            .all()
        )
        raw_items: list = []
        comments_with_files = 0
        for c in rows:
            items = _raw_comment_attachment_items(getattr(c, "attachments", None))
            if not items:
                continue
            comments_with_files += 1
            raw_items.extend(items)
            if len(raw_items) >= _COMMENT_ATTACHMENT_LIMIT:
                break
        result = _normalize_comment_attachment_items(raw_items[:_COMMENT_ATTACHMENT_LIMIT])
        names = [
            (n.get("filename") or n.get("object_path") or "") for n in result
        ]
        _log.info(
            f"[task_adapter] 评论附件 task={task_id} scanned={len(rows)} "
            f"with_files={comments_with_files} collected={len(result)} names={names[:8]}"
        )
    except Exception as e:
        _log.warning(f"[task_adapter] 收集评论附件失败 task={task_id}: {e}")
    return result


def update_attachment_analysis(task_id, updates: dict) -> bool:
    """把本次分析过的附件结论写回 tasks.attachment_analysis 记忆。

    updates: {object_path: {kind, summary, analyzed_at?}} — 逐个合并（保留历史其它条目）。
    attachment_analysis 为 JSON 列，就地修改不触发 UPDATE（SQLAlchemy 不感知），
    故整体构建新 dict 后整体赋值。
    """
    from datetime import datetime

    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == int(task_id)).first()
        if not task:
            return False
        memo = dict(task.attachment_analysis or {})
        now = datetime.now().isoformat(timespec="seconds")
        for obj_path, rec in (updates or {}).items():
            if not obj_path:
                continue
            prev = dict(memo.get(obj_path) or {})
            prev.update({k: v for k, v in (rec or {}).items() if v is not None})
            prev["analyzed"] = True
            prev["analyzed_at"] = prev.get("analyzed_at") or now
            memo[obj_path] = prev
        task.attachment_analysis = memo
        db.commit()
        return True
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            f"[task_adapter] 更新附件记忆失败 task={task_id}: {e}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return False
    finally:
        db.close()


def save_diag_summary(task_id, summary: dict) -> bool:
    """把诊断报告的结构化摘要写入 metadata_info.diag_summary。

    与 report_cache（进程内快照）互补：report_cache 存完整报告供同进程 @# 引用，
    diag_summary 落库供跨进程 / 重启后 discuss 引用"上次诊断说了啥"。

    summary 结构：{root_cause, confidence, missing_info, created_at}
    - root_cause: 一句话根因（≤200字，从报告正文首条实质行截取）
    - confidence: 0~1 置信度
    - missing_info: 缺失信息列表（可能为空）
    - created_at: ISO 时间戳

    不存完整报告：报告是那一轮的结论，完整入库会过期误导。
    """
    db = SessionLocal()
    try:
        task = db.query(Task).filter(Task.id == int(task_id)).with_for_update().first()
        if not task:
            return False
        meta = dict(task.metadata_info or {})
        meta["diag_summary"] = summary
        task.metadata_info = meta  # 整体替换，确保 SQLAlchemy JSON 列感知变更
        db.commit()
        return True
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning(
            f"[task_adapter] 写入 diag_summary 失败 task={task_id}: {e}"
        )
        try:
            db.rollback()
        except Exception:
            pass
        return False
    finally:
        db.close()

