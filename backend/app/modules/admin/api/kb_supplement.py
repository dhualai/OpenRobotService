"""知识补充（ORS-1159）：待补充知识点协作 + 审核 + 入库。

- 工作台「知识补充」审核台 → POST /push 推送（admin 登录）
- 服务号「知识库 → 待补充」：列表/详情/多人草稿/AI 汇总/提交审核
- 审核人通过后写 kb/team/kb_supplement/{标题}.md（H1 + 正文），下次周入库生效

权限：
  补充（草稿/汇总/提交审核）= 智能规划研究院部门成员（KB_SUPPLEMENT_DEPT_ID 可覆盖）
  审核（通过/驳回）          = KB_SUPPLEMENT_REVIEWERS 名单（缺省 8 人）+ admin
"""  # noqa: D205
import hashlib
import ipaddress
import logging
import os
import re
import socket
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, func, text
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.auth_routes import get_current_active_user_from_token
from app.core.config import settings
from app.core.database import get_async_db as get_db, AsyncSessionLocal
from app.core.user_identity import same_identity, to_user_id, user_matches
from app.modules.admin.api.kb_scope import KB_DEPT_ID, is_kb_department, is_kb_superuser, is_kb_viewer
from app.models.kb_supplement import KbSupplementDraft, KbSupplementQuestion
from app.models.wxpay import RewardRecord
from app.models.task import OperationType, TaskOperationLog, TaskParticipant
from app.modules.tasks.models.ticket import Ticket, TicketStatus, TicketPriority, TicketType
from app.modules.tasks.schemas.ticket import TicketCreate
from app.modules.tasks.services.ticket_service import TicketService

logger = logging.getLogger(__name__)

kb_supplement_router = APIRouter(prefix="/kb/supplement-questions",
                                 tags=["admin-kb-supplement"])

KB_ROOT = Path(os.getenv("KB_DIR") or "/data/apps/OpenRobotService-Data/kb").resolve()

# 智能规划研究院（兼容新旧两个部门 ID，见 kb_scope.py）
DEPT_ID = KB_DEPT_ID
REVIEWERS = {
    x.strip() for x in os.getenv(
        "KB_SUPPLEMENT_REVIEWERS",
        "董华来,罗昊,胡健楠,贾爽,张文星,耿洪秀,张俊磊,白永奇",
    ).split(",") if x.strip()
}

QTYPES = ("故障处置", "操作指引", "功能咨询", "状态查询", "资料查询", "其他")

# 知识补充单默认截止时间（天）：提单时未指定 deadline 则按当前时间 + 30 天
KB_SUPPLEMENT_TICKET_DEADLINE_DAYS = 30


def _default_supplement_deadline(now_dt: datetime) -> datetime:
    """知识补充单未传截止时间时的默认截止时间：当前 + 30 天。"""
    return now_dt + timedelta(days=KB_SUPPLEMENT_TICKET_DEADLINE_DAYS)

# 可发起补充工单的人（姓名/用户名，逗号分隔）。当前只有胡健楠，加人改环境变量即可
OPERATORS = {x.strip() for x in os.getenv(
    "KB_SUPPLEMENT_OPERATORS", "胡健楠").split(",") if x.strip()}

DRAFT_AI = "__ai__"  # AI 汇总稿的 author_id


def _uid(user: Dict[str, Any]) -> str:
    return str(user.get("id") or user.get("user_id") or "")


def _uname(user: Dict[str, Any]) -> str:
    return str(user.get("username") or "")


# ---------------- 权限（auth 依赖返回的 dict 已带 department_id/name/permissions） ----------------


def _is_admin(user: Dict[str, Any]) -> bool:
    return "admin" in (user.get("permissions") or [])


def _is_dept_member(user: Dict[str, Any]) -> bool:
    return is_kb_department(user.get("department_id"))


def _is_reviewer(user: Dict[str, Any]) -> bool:
    names = {str(user.get("name") or ""), _uname(user)}
    return is_kb_superuser(user) or bool(names & REVIEWERS)


def _require_member(user: Dict[str, Any]) -> Dict[str, Any]:
    if not (_is_dept_member(user) or _is_admin(user)):
        raise HTTPException(403, "仅智能规划研究院成员可补充知识")
    return user


def _require_reviewer(user: Dict[str, Any]) -> Dict[str, Any]:
    if not (_is_reviewer(user) or _is_admin(user)):
        raise HTTPException(403, "仅知识审核人可审核")
    return user


def _is_operator(user: Dict[str, Any]) -> bool:
    names = {str(user.get("name") or ""), _uname(user)}
    return is_kb_superuser(user) or bool(names & OPERATORS)


def _require_operator(user: Dict[str, Any]) -> Dict[str, Any]:
    """发起补充工单：仅知识库管理员（配置项），admin 直通。"""
    if not (_is_operator(user) or _is_admin(user)):
        raise HTTPException(403, "仅知识库管理员可发起补充工单")
    return user


async def _live_assignee(db: AsyncSession, q: KbSupplementQuestion) -> str | None:
    """当前处理人：有在途工单时以工单 assigned_to 为准——自动派单/转派后知识点里的快照可能没刷新。"""
    assignee = q.assignee_id
    if q.ticket_id:
        t = await db.get(Ticket, int(q.ticket_id))
        if t is not None and t.assigned_to:
            assignee = t.assigned_to
    return assignee


_REASSIGN_KIND_ZH = {"misassign": "派错了", "stage": "阶段转派", "other": "其它"}


async def _latest_reassign_reason(db: AsyncSession, ticket_id: int) -> str:
    """最近一次人工转派原因（task_operation_logs.REASSIGN.detail.reason，缺省用转派类型兜底）。"""
    try:
        log = (await db.execute(
            select(TaskOperationLog).where(
                TaskOperationLog.task_id == int(ticket_id),
                TaskOperationLog.operation_type == OperationType.REASSIGN,
            ).order_by(TaskOperationLog.id.desc()).limit(1)
        )).scalars().first()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-supplement] 读取转派原因失败 ticket={ticket_id}: {e}")
        return ""
    detail = getattr(log, "detail", None) if log is not None else None
    if not isinstance(detail, dict):
        return ""
    return (str(detail.get("reason") or "").strip()
            or _REASSIGN_KIND_ZH.get(str(detail.get("kind") or ""), "") or "")


def _is_assignee(uid: str, assignee: str | None) -> bool:
    return bool(assignee and uid == str(to_user_id(assignee) or assignee))


def _is_supplement_submitter(q: KbSupplementQuestion,
                             user: Dict[str, Any],
                             ticket: Optional[Ticket] = None) -> bool:
    """工单制补充：q.assignee_id 是提交答案的原接单人快照。

    接单人提交后可通过小程序完成填写，禁止他再以审核人身份通过/驳回自己提交的内容。
    例外：工单提单人/审核人与原接单人是同一人（自己给自己派补充单，常见于知识库管理员
    自己补充知识）时没有独立审核人，允许其审核通过，避免提交后死局。
    """
    if not q.ticket_id:
        return False
    if not _is_assignee(_uid(user), q.assignee_id):
        return False
    creator = getattr(ticket, "created_by", None) if ticket is not None else None
    if creator and user_matches(user, creator):
        return False
    return True


async def _fill_live_assignee_snapshots(db: AsyncSession, rows, token: str = "") -> None:
    """自动派单的补充单：派完后 tasks.assigned_to 已写回，但知识点上的接单人快照可能为空。

    列表/详情读取时批量回填快照（一次性），避免界面一直显示「自动派单」。
    失败只记日志，不影响查询。
    """
    missing = [r for r in rows if getattr(r, "ticket_id", None) and not r.assignee_name]
    if not missing:
        return
    try:
        ids = [int(r.ticket_id) for r in missing]
        t_rows = (await db.execute(
            select(Ticket.id, Ticket.assigned_to).where(Ticket.id.in_(ids))
        )).all()
        t_map = {int(tid): assigned for tid, assigned in t_rows if assigned}
        if not t_map:
            return
        name_map = {}
        try:
            user_map = await TicketService._get_user_map(token)  # noqa: SLF001
            name_map = {a: user_map.get(a, a) for a in set(t_map.values())}
        except Exception:  # noqa: BLE001
            pass
        changed = False
        for r in missing:
            a = t_map.get(int(r.ticket_id))
            if not a:
                continue
            r.assignee_id = a
            r.assignee_name = name_map.get(a, a)
            changed = True
        if changed:
            await db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-supplement] 回填接单人快照失败: {e}")


async def _require_handler(db: AsyncSession, q: KbSupplementQuestion,
                           user: Dict[str, Any]) -> Dict[str, Any]:
    """填写/提交答案：这张单当前的处理人本人或管理员；没有在途工单时回退部门成员。"""
    if _is_admin(user) or is_kb_superuser(user):
        return user
    if _is_assignee(_uid(user), await _live_assignee(db, q)):
        return user
    if not q.ticket_id:
        return _require_member(user)
    raise HTTPException(403, "仅该补充任务的接单人可填写")


# ---------------- 序列化 ----------------

CHINA_TZ = timezone(timedelta(hours=8))


def _week_start_utc() -> datetime:
    """本周一 00:00（北京时间）对应的 UTC naive 时间——奖励周上限按自然周算。"""
    local = datetime.now(timezone.utc).astimezone(CHINA_TZ)
    monday = (local - timedelta(days=local.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return monday.astimezone(timezone.utc).replace(tzinfo=None)


def _q_out(q: KbSupplementQuestion) -> Dict[str, Any]:
    return {
        "id": q.id, "week_date": q.week_date, "env": q.env,
        "title": q.title, "description": q.description or "",
        "qtype": q.qtype, "hit_count": q.hit_count, "status": q.status,
        # 用户自助投稿（ORS-1332）：来源/投稿人/关联版本/相似检索/确认标记
        "source": getattr(q, "source", None) or "gap",
        "submitter_id": getattr(q, "submitter_id", None) or "",
        "submitter_name": getattr(q, "submitter_name", None) or "",
        "feedback_id": getattr(q, "feedback_id", None) or "",
        "usp_version": getattr(q, "usp_version", None) or "",
        "similar_hits": getattr(q, "similar_hits", None) or "",
        "duplicate_ack": bool(getattr(q, "duplicate_ack", False)),
        "created_at": q.created_at.isoformat() if getattr(q, "created_at", None) else None,
        # 提单制：关联工单与接单人（列表直接展示「知识补充 #n」）
        "ticket_id": q.ticket_id, "ticket_no": q.ticket_no,
        "assignee_id": q.assignee_id or "", "assignee_name": q.assignee_name or "",
        # 最近一次审核意见（驳回原因）——接单人在补充工单里看
        "review_comment": q.review_comment or "",
        # 最近一次接单人退回原因/退回人/时间（管理员在待补充详情看）
        "return_reason": getattr(q, "return_reason", None) or "",
        "returned_by": getattr(q, "returned_by", None) or "",
        "returned_at": q.returned_at.isoformat() if getattr(q, "returned_at", None) else None,
        # 奖励（分）：提单时选定，审核通过后发给接单人
        "reward_cents": int(q.reward_cents or 0),
        "pushed_at": q.pushed_at.isoformat() if q.pushed_at else None,
        "updated_at": q.updated_at.isoformat() if q.updated_at else None,
    }


def _d_out(d: KbSupplementDraft) -> Dict[str, Any]:
    return {
        "id": d.id, "question_id": d.question_id,
        "author_id": d.author_id, "author_name": d.author_name or "",
        "content_md": d.content_md or "", "media": d.media or "",
        "is_merged": bool(d.is_merged),
        "updated_at": d.updated_at.isoformat() if d.updated_at else None,
    }


# ---------------- 推送（工作台 → 服务号） ----------------


class PushItem(BaseModel):
    id: str
    title: str
    description: str = ""
    qtype: str = "其他"
    count: int = 0


class PushReq(BaseModel):
    week_date: str = ""
    env: str = "prod"
    items: List[PushItem] = []


@kb_supplement_router.post("/push")
async def push_questions(
    req: PushReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """工作台推送知识点（admin 登录）。

    幂等：同 (week_date, id) 不重复累加热度；已有记录只更新描述/类型与最近周次，
    状态保留（已入库的不因重推回退）。
    """
    if not _is_admin(user):
        raise HTTPException(403, "仅管理员可推送知识点")
    if not req.items:
        raise HTTPException(400, "items 为空")

    created = updated = 0
    for it in req.items:
        q = await db.get(KbSupplementQuestion, it.id)
        qtype = it.qtype if it.qtype in QTYPES else "其他"
        if q is None:
            db.add(KbSupplementQuestion(
                id=it.id, week_date=req.week_date or datetime.now().strftime("%Y%m%d"),
                env=req.env, title=it.title[:255], description=it.description[:2000],
                qtype=qtype, hit_count=max(0, it.count), status="open",
                pushed_at=datetime.now(),
            ))
            created += 1
        else:
            q.week_date = req.week_date or q.week_date
            q.hit_count = max(q.hit_count, max(0, it.count))
            if q.status in ("open", "drafting", "merged", "rejected"):
                q.title = it.title[:255]
                q.description = it.description[:2000]
                q.qtype = qtype
            updated += 1
    await db.commit()
    return {"code": 0, "created": created, "updated": updated}


# ---------------- 列表 / 详情 ----------------


@kb_supplement_router.get("")
async def list_questions(
    status: str = "",
    qtype: str = "",
    q: str = "",
    source: str = "",
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    # 知识补充列表：生产仅部门/操作员/审核人/admin；测试环境登录即可（只有研发可见）
    if not (is_kb_viewer(user) or _is_operator(user) or _is_reviewer(user)):
        raise HTTPException(403, "仅智能规划研究院成员可查看知识补充")
    stmt = select(KbSupplementQuestion)
    if status == "pending_review":
        # 用户投稿「待审核」= 新提交 + 审核人已打开（审核中），避免点开后从列表消失
        stmt = stmt.where(KbSupplementQuestion.status.in_(("submitted", "reviewing")))
    elif status:
        stmt = stmt.where(KbSupplementQuestion.status == status)
    if source:
        stmt = stmt.where(KbSupplementQuestion.source == source)
    if qtype:
        stmt = stmt.where(KbSupplementQuestion.qtype == qtype)
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            (KbSupplementQuestion.title.like(like))
            | (KbSupplementQuestion.description.like(like)))
    stmt = stmt.order_by(KbSupplementQuestion.hit_count.desc(),
                         KbSupplementQuestion.updated_at.desc()).limit(500)
    rows = (await db.execute(stmt)).scalars().all()

    # 自动派单已派到人的补充单：把接单人快照从 tasks.assigned_to 回填（否则界面一直显示自动派单）
    await _fill_live_assignee_snapshots(db, rows, user.get("token") or "")

    counts = dict((await db.execute(
        select(KbSupplementDraft.question_id, func.count(KbSupplementDraft.id))
        .where(KbSupplementDraft.is_merged.is_(False))  # 只数人工草稿，AI 汇总稿单列
        .group_by(KbSupplementDraft.question_id))).all())
    out = []
    for r in rows:
        d = _q_out(r)
        d["draft_count"] = int(counts.get(r.id, 0))
        out.append(d)
    # 状态计数用全量（不随当前 status 筛选变化）——否则切到「待补充」时
    # 其他状态全显示 0，误导用户以为没有数据
    summ_stmt = select(KbSupplementQuestion.status, func.count(KbSupplementQuestion.id))
    if source:
        summ_stmt = summ_stmt.where(KbSupplementQuestion.source == source)
    summ_rows = (await db.execute(summ_stmt.group_by(KbSupplementQuestion.status))).all()
    summary = {s: 0 for s in ("open", "submitted", "ticketed", "drafting", "merged",
                              "reviewing", "approved", "rejected")}
    for st, cnt in summ_rows:
        summary[str(st)] = int(cnt)
    return {"code": 0, "data": out, "summary": summary,
            "me": {"can_ticket": bool(_is_operator(user) or _is_admin(user))}}


@kb_supplement_router.get("/{qid}")
async def question_detail(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    # 用户投稿：审核人点开详情即视为开始审核，状态 submitted → reviewing；
    # 用户侧「我的投稿」随之显示「审核中」，期间不可再修改。
    if (getattr(q, "source", "gap") or "gap") == "user" and q.status == "submitted" \
            and (_is_reviewer(user) or _is_admin(user)):
        q.status = "reviewing"
        await db.commit()
    drafts = (await db.execute(
        select(KbSupplementDraft).where(KbSupplementDraft.question_id == qid)
        .order_by(KbSupplementDraft.is_merged.desc(), KbSupplementDraft.updated_at.desc())
    )).scalars().all()
    # 在途工单以工单当前处理人为准（转派/自动派单后快照可能还没刷新）
    live_assignee = await _live_assignee(db, q)
    me_uid = _uid(user)
    # 转派后遗留的 rejected 状态修复：被驳回的接单人是提交过草稿的人；
    # 当前处理人没有自己的草稿（例如原接单人被驳回后又转派给新人）→ 旧驳回意见
    # 属于原接单人，不能展示给新接单人，状态也回到「待填写」。
    if q.status == "rejected" and q.ticket_id and live_assignee:
        _own_draft = any(
            (not getattr(d, "is_merged", False))
            and getattr(d, "author_id", None)
            and same_identity(str(d.author_id), str(live_assignee))
            for d in drafts
        )
        if not _own_draft:
            q.status = "ticketed"
            q.review_comment = None
            await db.commit()
            logger.info(f"[kb-supplement] 转派后清理遗留驳回状态 qid={qid} assignee={live_assignee}")
    can_write = bool(
        _is_admin(user)
        or _is_assignee(me_uid, live_assignee)
        or (not q.ticket_id and _is_dept_member(user))
    )
    # 在途工单截止时间 / 实时接单人（知识库管理员在详情页展示；自动派单派完即可见）
    ticket_deadline_at = None
    ticket_assignee_id = None
    ticket_assignee_name = None
    ticket_obj = None
    if q.ticket_id:
        t = await db.get(Ticket, int(q.ticket_id))
        if t is not None:
            ticket_obj = t
            if t.deadline_at:
                ticket_deadline_at = t.deadline_at.isoformat()
            if t.assigned_to:
                ticket_assignee_id = t.assigned_to
                try:
                    user_map = await TicketService._get_user_map(user.get("token"))  # noqa: SLF001
                    ticket_assignee_name = user_map.get(t.assigned_to, t.assigned_to)
                except Exception:  # noqa: BLE001
                    ticket_assignee_name = q.assignee_name or t.assigned_to
                # 快照为空时回填（一次性，列表随即可见）
                if not q.assignee_name:
                    q.assignee_id = t.assigned_to
                    q.assignee_name = ticket_assignee_name
                    await db.commit()
    # 最近一次人工转派原因：与工单详情同一口径（接单人 / 提单人 / 知识库管理员或审核人可见）
    ticket_reassign_reason = ""
    if ticket_obj is not None:
        _can_see_reassign = bool(
            _is_reviewer(user) or _is_admin(user) or _is_operator(user)
            or _is_assignee(me_uid, live_assignee)
            or user_matches(user, getattr(ticket_obj, "created_by", None))
        )
        if _can_see_reassign:
            ticket_reassign_reason = await _latest_reassign_reason(db, ticket_obj.id)
    can_review_role = bool(_is_reviewer(user) or _is_admin(user))
    # 审核权限按单收敛：接单人不能审核自己提交的内容；审核列表权限仅代表可进入工作台
    # （自己给自已派的补充单由 _is_supplement_submitter 放行，避免无独立审核人死局）
    can_review = bool(can_review_role and not _is_supplement_submitter(q, user, ticket_obj))
    # 工单详情页的审核按钮只给「提交审核后工单转到的审核人（提单人）」，与工作台审核区分
    ticket_reviewer = bool(
        ticket_obj is not None and ticket_obj.assigned_to
        and _is_assignee(me_uid, ticket_obj.assigned_to)
    )
    can_review_ticket = bool(can_review and (not q.ticket_id or ticket_reviewer))
    return {
        "code": 0,
        "data": {
            **_q_out(q),
            "ticket_deadline_at": ticket_deadline_at,
            "ticket_assignee_id": ticket_assignee_id,
            "ticket_assignee_name": ticket_assignee_name,
            "ticket_reassign_reason": ticket_reassign_reason,
        },
        "drafts": [_d_out(d) for d in drafts],
        "me": {
            # 提单制：填写权归这张单的接单人；没在途单时回退部门成员（管理员直通）
            "can_write": can_write,
            "can_review": can_review,
            "can_review_ticket": can_review_ticket,
            "can_ticket": bool(_is_operator(user) or _is_admin(user)),
            "user_id": me_uid, "name": str(user.get("name") or "") or _uname(user),
        },
    }


# ---------------- 草稿 ----------------


class DraftReq(BaseModel):
    content_md: str = ""
    media: str = ""


@kb_supplement_router.post("/{qid}/drafts")
async def save_draft(
    qid: str,
    req: DraftReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """保存答案草稿（提单制下即该单接单人；每人一条，重复保存覆盖）。"""
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    user = await _require_handler(db, q, user)
    if q.status in ("approved",):
        raise HTTPException(400, "该知识点已入库，不能再改草稿")
    if q.status == "reviewing":
        raise HTTPException(400, "审核中，内容已冻结；由审核人驳回后再修改")
    if not req.content_md.strip():
        raise HTTPException(400, "答案内容为空")
    uid, uname = _uid(user), str(user.get("name") or "") or _uname(user)

    d = (await db.execute(select(KbSupplementDraft).where(
        KbSupplementDraft.question_id == qid,
        KbSupplementDraft.author_id == uid))).scalar_one_or_none()
    if d is None:
        db.add(KbSupplementDraft(question_id=qid, author_id=uid,
                                 author_name=uname,
                                 content_md=req.content_md, media=req.media,
                                 is_merged=False))
    else:
        d.content_md = req.content_md
        d.media = req.media
        d.author_name = uname
    if q.status in ("open", "rejected"):
        q.status = "drafting"
    await db.commit()
    return {"code": 0}


# ---------------- AI 汇总 ----------------


@kb_supplement_router.post("/{qid}/merge")
async def merge_drafts(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """把本知识点的全部人工草稿交给 AI 汇总成一份标准答案（覆盖旧汇总稿）。"""
    _require_member(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    if q.status in ("approved", "reviewing"):
        raise HTTPException(400, "审核中/已入库，不能重新汇总")
    drafts = (await db.execute(
        select(KbSupplementDraft).where(
            KbSupplementDraft.question_id == qid,
            KbSupplementDraft.is_merged.is_(False))
        .order_by(KbSupplementDraft.updated_at.asc()))).scalars().all()
    if not drafts:
        raise HTTPException(400, "还没有任何草稿，先让成员补充答案")

    body = {
        "title": q.title,
        "description": q.description or "",
        "drafts": [{"author": d.author_name or "", "content": d.content_md or ""}
                   for d in drafts],
    }
    try:
        async with httpx.AsyncClient(timeout=180) as c:
            r = await c.post(f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/kb/supplement/merge",
                             json=body)
            r.raise_for_status()
            merged = (r.json() or {}).get("content_md") or ""
    except Exception as e:
        raise HTTPException(502, f"AI 汇总失败: {type(e).__name__}: {e}")
    if not merged.strip():
        raise HTTPException(502, "AI 汇总返回为空")

    d = (await db.execute(select(KbSupplementDraft).where(
        KbSupplementDraft.question_id == qid,
        KbSupplementDraft.author_id == DRAFT_AI))).scalar_one_or_none()
    if d is None:
        db.add(KbSupplementDraft(question_id=qid, author_id=DRAFT_AI,
                                 author_name="AI 汇总", content_md=merged,
                                 is_merged=True))
    else:
        d.content_md = merged
        d.is_merged = True
    q.status = "merged"
    await db.commit()
    return {"code": 0, "content_md": merged}


# ---------------- 提交审核 / 通过 / 驳回 ----------------


@kb_supplement_router.post("/{qid}/submit-review")
async def submit_review(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    user = await _require_handler(db, q, user)
    if q.status == "approved":
        raise HTTPException(400, "已入库")
    has = (await db.execute(select(KbSupplementDraft.id).where(
        KbSupplementDraft.question_id == qid))).first()
    if not has:
        raise HTTPException(400, "没有任何草稿，不能提交审核")
    q.status = "reviewing"
    # 提交审核后工单转给提单人（知识库管理员）待办：接单人写完 → 审核落回提单人，
    # 不再继续占着接单人的「待我处理」。审核通过/驳回时再各自处置。
    if q.ticket_id:
        ticket = await db.get(Ticket, int(q.ticket_id))
        if ticket is not None:
            # 提交后工单转给审核人，assigned_to 不再是他；同事务写一条参与人，
            # 保证接单人在「与我相关」里始终能回看这张单（审核通过关单后仍可见）。
            submitter = _uname(user)
            if submitter:
                await db.execute(
                    mysql_insert(TaskParticipant).values(
                        task_id=ticket.id, username=submitter,
                    ).on_duplicate_key_update(last_active_at=func.now())
                )
            # 自动派单的单子建单时没有接单人快照，先把实际处理人补进快照：
            # 奖励按 q.assignee_id 发放，转交后不能再让 _fill_live_assignee_snapshots
            # 把审核人回填成接单人。
            if not q.assignee_id and ticket.assigned_to:
                q.assignee_id = str(ticket.assigned_to)
                try:
                    user_map = await TicketService._get_user_map()
                    q.assignee_name = user_map.get(q.assignee_id) or q.assignee_id
                except Exception:  # noqa: BLE001
                    q.assignee_name = q.assignee_name or q.assignee_id
            target = str(ticket.created_by or "").strip()
            if target and str(ticket.assigned_to or "") != target:
                await TicketService.assign_ticket(db, ticket.id, target)
    await db.commit()
    return {"code": 0}


def _kb_file_path(title: str, source: str = "gap") -> Path:
    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", title).strip(" ._")[:80] or "未命名知识点"
    # 补充知识单独一个目录：team 域下与 ORS/USP 并列，入库后 sub_domain=kb_supplement，
    # 一个知识点一个 md；不再混进 chat_qa（那边是历史对话问答通道）。
    # 用户自助投稿再按 user/ 分目录，避免与缺口知识同名覆盖，也便于追溯来源。
    folder = KB_ROOT / "team" / "kb_supplement"
    if source == "user":
        folder = folder / "user"
    return folder / f"{safe}.md"


# 草稿正文里的评论附件图片（环境前缀可有可无：/api、/t/api、/p/api）
_ATTACH_URL_RE = re.compile(r"/[a-z]?/?api/tasks/attachments/download\?path=([^)\s]+)")
# 外链图片下载上限（腾讯文档/微信 CDN 等，防止超大文件卡住审核）
_EXT_IMG_MAX_BYTES = 20 * 1024 * 1024
# 外链图片域名白名单（后缀匹配）——只允许已知图床，避免 SSRF 到内网/元数据地址
_EXT_IMG_HOSTS = tuple(
    h.strip().lower() for h in os.getenv("KB_EXT_IMG_HOSTS", "qpic.cn,qlogo.cn").split(",")
    if h.strip()
)


def _is_public_ip(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip).is_global
    except ValueError:
        return False


def _external_img_url_allowed(url: str) -> bool:
    """外链图片 URL 准入：http/https + 域名后缀在白名单内。"""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(host == s or host.endswith("." + s) for s in _EXT_IMG_HOSTS)


def _host_resolves_public(host: str) -> bool:
    """域名解析出的所有 IP 都必须是公网地址（拒绝私网/环回/链路本地 169.254.0.0/16 等）。"""
    try:
        infos = socket.getaddrinfo(host, None)
    except Exception:  # noqa: BLE001
        return False
    ips = {info[4][0] for info in infos if info[4]}
    return bool(ips) and all(_is_public_ip(ip) for ip in ips)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止跟随跳转：redirect_request 返回 None 时 urllib 直接抛 HTTPError。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def _fetch_external_image(url: str) -> tuple[bytes, str]:
    """下载外链图片（SSRF 收口：白名单 + 公网 IP + 禁跳转 + 仅图片 + 大小上限）。

    返回 (bytes, 扩展名)；不满足条件抛 ValueError，调用方保留原链接。
    """
    if not _external_img_url_allowed(url):
        raise ValueError("域名不在外链图片白名单")
    host = urllib.parse.urlparse(url).hostname or ""
    if not _host_resolves_public(host):
        raise ValueError("域名解析到非公网地址")
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 Chrome/120 Safari/537.36",
    })
    opener = urllib.request.build_opener(_NoRedirect())
    with opener.open(req, timeout=15) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if not ctype.startswith("image/"):
            raise ValueError(f"非图片内容: {ctype[:40]}")
        data = r.read(_EXT_IMG_MAX_BYTES + 1)
    if len(data) > _EXT_IMG_MAX_BYTES:
        raise ValueError("图片超过 20MB")
    ext = "png"
    for key, val in (("png", "png"), ("jpeg", "jpg"), ("jpg", "jpg"),
                     ("gif", "gif"), ("webp", "webp")):
        if key in ctype:
            ext = val
            break
    return data, ext


def _unwrap_markdown_fence(content: str) -> str:
    """去掉「整篇 Markdown 被一个 ```markdown 代码围栏包住」的外层围栏。

    接单人常从聊天/AI 工具里整篇复制文档，会把开头的 ```markdown 和结尾的 ``` 一起带进来；
    知识浏览页会把整篇渲染成一个大代码块（黑底），检索也会变成一个大 chunk。
    只处理「正文首个非空行是 markdown/md 围栏、最后一个非空行是 ```」的情况，其余原样返回。
    """
    lines = content.splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    last = next((i for i in range(len(lines) - 1, -1, -1) if lines[i].strip()), None)
    if first is None or last is None or first == last:
        return content
    if not re.fullmatch(r"```(?:markdown|md)", lines[first].strip(), re.IGNORECASE):
        return content
    if lines[last].strip() != "```":
        return content
    return "\n".join(lines[first + 1:last]).strip()


def _localize_images(content: str, media_dir: Path) -> str:
    """把草稿里的评论附件图片落到 md 同级 media/，正文改成相对路径 media/xxx。

    知识库浏览页会把相对图改写成带鉴权的 /api/admin/kb/media 代理；而裸
    /t/api/tasks/attachments/download 直链在浏览页没有 Bearer，会 401（裂图）。
    下载失败保留原链接，不阻断入库。
    """
    from app.utils.minio_client import minio_client
    from app.utils.private_objects import ensure_generic_object

    def _repl(m: "re.Match[str]") -> str:
        raw = m.group(1)
        try:
            obj = urllib.parse.unquote(raw)
        except Exception:
            obj = raw
        # 评论附件的 path 形如 "<bucket>/<object>"（见 tasks download_attachment 的拆分口径）
        bucket, _, key = obj.partition("/")
        if not key:
            bucket, key = settings.COMMENT_BUCKET, obj
        name = Path(key).name or "image.png"
        # markdown 链接/图片语法在空格和括号处会截断：文件名里的这些字符统一换掉
        # （知识补充已支持上传 docx/pdf 等原件，用户文件名常带空格与括号）。
        name = re.sub(r"[()\s%#?]+", "_", name) or "attachment"
        fname = f"{hashlib.sha1(obj.encode('utf-8')).hexdigest()[:8]}_{name}"
        dest = media_dir / fname
        try:
            ensure_generic_object(key)
            if not dest.exists():
                resp = minio_client.client.get_object(bucket, key)
                try:
                    data = resp.read()
                finally:
                    resp.close()
                    resp.release_conn()
                media_dir.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            return f"media/{fname}"
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-supplement] 图片落盘失败，保留原链接 {obj}: {e}")
            return m.group(0)

    content = _ATTACH_URL_RE.sub(_repl, content)

    # 外链图片（腾讯文档 / 微信 CDN 等）：下载到 media/ 落成相对路径。
    # 这些链接常带签名/有效期，且知识浏览页会把外链当库内相对路径走代理 → 裂图；
    # 本地化后浏览页与 AI 回答都不再依赖第三方 CDN。失败保留原链接，不阻断入库。
    _ext_img_re = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")

    def _repl_ext(m: "re.Match[str]") -> str:
        alt, url = m.group(1), m.group(2)
        try:
            prefix = f"ext_{hashlib.sha1(url.encode('utf-8')).hexdigest()[:8]}"
            existing = next(iter(media_dir.glob(f"{prefix}.*")), None) if media_dir.is_dir() else None
            if existing is not None:
                return f"![{alt}](media/{existing.name})"
            data, ext = _fetch_external_image(url)
            fname = f"{prefix}.{ext}"
            media_dir.mkdir(parents=True, exist_ok=True)
            (media_dir / fname).write_bytes(data)
            return f"![{alt}](media/{fname})"
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-supplement] 外链图片本地化失败，保留原链接 {url}: {e}")
            return m.group(0)

    return _ext_img_re.sub(_repl_ext, content)


class ApproveReq(BaseModel):
    """用户自助投稿审核通过时的奖励定档（分）；缺口补充不传，沿用提单时金额。"""
    reward_cents: Optional[int] = Field(None, ge=0, le=50000)


@kb_supplement_router.post("/{qid}/approve")
async def approve_question(
    qid: str,
    body: Optional[ApproveReq] = None,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """审核通过 → 写 kb/team/kb_supplement/{标题}.md（H1=标题 + 汇总稿正文）。"""
    user = _require_reviewer(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    ticket_obj = await db.get(Ticket, int(q.ticket_id)) if q.ticket_id else None
    if _is_supplement_submitter(q, user, ticket_obj):
        raise HTTPException(403, "不能审核自己提交的补充答案")
    if q.status == "approved":
        raise HTTPException(400, "已入库")
    is_user = (getattr(q, "source", "gap") or "gap") == "user"
    if is_user:
        if body is not None and body.reward_cents is not None:
            q.reward_cents = int(body.reward_cents)
        if not getattr(q, "submitter_id", None):
            raise HTTPException(400, "投稿人缺失，无法发放奖励")
        # 奖励周上限：用户自助投稿与缺口补充合并计算，避免刷奖励
        cap = int(os.getenv("KB_SELF_SUPPLEMENT_WEEKLY_CAP_FEN", "5000"))
        week_start = _week_start_utc()
        used = int((await db.execute(
            select(func.coalesce(func.sum(RewardRecord.amount), 0)).where(
                RewardRecord.user_id == str(getattr(q, "submitter_id", "")),
                RewardRecord.created_at >= week_start,
                RewardRecord.source_type.in_(("kb_supplement", "kb_supplement_user")),
            )
        )).scalar() or 0)
        if q.reward_cents and used + int(q.reward_cents) > cap:
            raise HTTPException(400, f"本周知识补充奖励已达上限（{cap / 100:.0f} 元），不能再发")
    drafts = (await db.execute(
        select(KbSupplementDraft).where(KbSupplementDraft.question_id == qid)
        .order_by(KbSupplementDraft.is_merged.desc(),
                  KbSupplementDraft.updated_at.desc()))).scalars().all()
    if not drafts:
        raise HTTPException(400, "没有任何草稿，不能通过")
    content = drafts[0].content_md  # 优先汇总稿，其次最新草稿

    path = _kb_file_path(q.title, getattr(q, "source", "gap") or "gap")
    path.parent.mkdir(parents=True, exist_ok=True)
    # 整篇被 ```markdown 围栏包住时先剥掉外层（否则浏览页整篇渲染成一个大代码块）
    content = _unwrap_markdown_fence(content.strip())
    # 插图落 media/ 并改写相对路径（浏览页走鉴权代理；直链会 401 裂图）
    # 外链图片下载是阻塞网络 IO，放线程池避免卡住审核请求
    content = await run_in_threadpool(_localize_images, content, path.parent / "media")
    header = f"# {q.title}\n\n"
    if is_user and getattr(q, "usp_version", None):
        header += f"> 关联产品：USP · 适用版本：v{str(q.usp_version).lstrip('vV')}\n\n"
    path.write_text(header + content + "\n", encoding="utf-8")


    # 立即增量入库（只嵌这一篇、不重建集合，秒级）：审核通过后当场就能在「我要摇人」检索到。
    # 失败不阻断审核（文件已落盘，下次 AI 重启/全量入库仍会生效），响应里带 ingested 让前端提示。
    ingest_ok = False
    try:
        rel_path = path.relative_to(KB_ROOT).as_posix()
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"{settings.AI_SERVICE_URL.rstrip('/')}/api/ai/kb/ingest/file",
                             json={"path": rel_path})
            r.raise_for_status()
            ingest_ok = True
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-supplement] 增量入库失败（下次入库生效） {path.name}: "
                       f"{type(e).__name__}: {e}")
    q.status = "approved"
    q.review_comment = None
    # 奖励：审核通过后发放。缺口补充发接单人；用户自助投稿发投稿人（后台审核时定档）。
    # 记账幂等靠 source_type+source_id 查重；发放失败只记日志，不影响入库（可人工补发）。
    reward_user = str(getattr(q, "submitter_id", "") or "") if is_user else str(q.assignee_id or "")
    reward_source = "kb_supplement_user" if is_user else "kb_supplement"
    if q.reward_cents and reward_user:
        try:
            from app.modules.wxpay.schemas import GrantRewardIn
            from app.modules.wxpay.service import RewardService

            await RewardService.grant(db, GrantRewardIn(
                user_id=reward_user,
                amount=int(q.reward_cents),
                scene_name="知识补充",
                reward_desc=f"补充知识点「{(q.title or '')[:20]}」",
                source_type=reward_source,
                source_id=qid,
                remark="知识补充奖励",
            ))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[kb-supplement] 发放奖励失败 qid={qid} "
                           f"user={reward_user} amount={q.reward_cents}: {e}")
    # 提单制：通过即自动关单（这类单没有提单人，不需要人工确认）
    await _close_supplement_ticket(q.ticket_id)
    await db.commit()
    return {"code": 0, "file": str(path), "ingested": ingest_ok,
            "reviewer": str(user.get("name") or "") or _uname(user)}


class RejectReq(BaseModel):
    reason: str = ""


@kb_supplement_router.post("/{qid}/reject")
async def reject_question(
    qid: str,
    req: RejectReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    user = _require_reviewer(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    ticket_obj = await db.get(Ticket, int(q.ticket_id)) if q.ticket_id else None
    if _is_supplement_submitter(q, user, ticket_obj):
        raise HTTPException(403, "不能审核自己提交的补充答案")
    if q.status == "approved":
        raise HTTPException(400, "已入库，不能驳回")
    q.status = "rejected"
    # 存下来给接单人在工单里看（审核页不持久化就没处显示）
    q.review_comment = (req.reason or "").strip()[:500] or None
    # 驳回后工单回到原接单人，保证他能继续修改并重新提交审核
    # （_require_handler 以工单当前处理人为准）。
    if q.ticket_id and q.assignee_id:
        ticket = ticket_obj or await db.get(Ticket, int(q.ticket_id))
        if ticket is not None and ticket.status not in (TicketStatus.CLOSED, TicketStatus.CANCELED):
            await TicketService.assign_ticket(db, ticket.id, str(q.assignee_id))
    await db.commit()
    return {"code": 0, "reason": req.reason,
            "reviewer": str(user.get("name") or "") or _uname(user)}


# ---------------- 提单制：补充工单 ----------------

async def _close_supplement_ticket(ticket_id) -> None:
    """关闭关联的补充工单（独立会话；失败只记日志，不拖累审核）。"""
    if not ticket_id:
        return
    try:
        async with AsyncSessionLocal() as task_db:
            t = await task_db.get(Ticket, int(ticket_id))
            if t is None:
                return
            if t.status not in (TicketStatus.CLOSED, TicketStatus.CANCELED):
                t.status = TicketStatus.CLOSED
                t.closed_at = datetime.now(timezone.utc)
                await task_db.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[kb-supplement] 关闭补充工单失败 ticket={ticket_id}: {e}")


class TicketReq(BaseModel):
    assignee: str = ""      # 接单人 users.id 或用户名；留空 = 走自动派单
    # 奖励机制：审核通过后给接单人的奖励（分）。0=无奖励；提单时选 200/500/1000 或自定义
    reward_cents: int = 0
    # 截止时间：可按接单人时间调整（ISO）；为空 = 默认 30 天后
    deadline_at: Optional[datetime] = None


@kb_supplement_router.post("/{qid}/ticket")
async def create_supplement_ticket(
    qid: str,
    req: TicketReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """把待补充知识点转成补充工单。

    两种接单方式（req.assignee 决定）：
      - 给 assignee → 指定人接单，建单即「进行中」
      - 留空      → 走自动派单，建单为「待处理」，由派单 Worker 按规则选人

    - 复用通用建单服务，不走前端提单表单；无项目、优先级默认「中」
    - 专属号从 1 起：metadata.kb_no = 现有最大号 + 1，界面显示「知识补充 #n」
    - 截止时间默认 +30 天（未传 deadline_at 时）
    - 幂等：已有在途工单直接返回原单
    """
    user = _require_operator(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    if q.status == "approved":
        raise HTTPException(400, "该知识点已入库，不用再补")
    if q.status == "reviewing":
        raise HTTPException(400, "该知识点审核中，处理完再提新单")

    assignee = (req.assignee or "").strip()
    auto_dispatch = not assignee

    reward = int(req.reward_cents or 0)
    if reward < 0 or reward > 50000:
        raise HTTPException(400, "奖励金额不合法（0~500 元）")

    # 幂等：在途单没结束就直接返回原单
    if q.ticket_id:
        t = await db.get(Ticket, int(q.ticket_id))
        if t is not None and t.status not in (TicketStatus.CLOSED, TicketStatus.CANCELED):
            return {"code": 0, "created": False, "ticket_id": t.id,
                    "ticket_no": q.ticket_no, "assignee_name": q.assignee_name or "",
                    "reward_cents": int(q.reward_cents or 0)}

    # 专属号：现有补充单最大号 + 1
    kb_no = int((await db.execute(text(
        "SELECT COALESCE(MAX(CAST(JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.kb_no')) "
        "AS UNSIGNED)), 0) FROM tasks "
        "WHERE JSON_UNQUOTE(JSON_EXTRACT(metadata_info, '$.ticket_kind')) = 'kb_supplement'"
    ))).scalar() or 0) + 1

    assignee_id = ""
    assignee_name = ""
    if not auto_dispatch:
        assignee_id = str(to_user_id(assignee) or assignee)
        try:
            user_map = await TicketService._get_user_map(user.get("token"))  # noqa: SLF001
        except Exception:  # noqa: BLE001
            user_map = {}
        assignee_name = user_map.get(assignee_id) or assignee

    # 截止时间：可按接单人时间调整；不传默认 30 天后。只接受未来 180 天内。
    now_dt = datetime.now(timezone.utc)
    deadline = req.deadline_at
    if deadline is not None:
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=timezone.utc)
        if deadline <= now_dt:
            raise HTTPException(400, "截止时间必须晚于当前时间")
        if deadline > now_dt + timedelta(days=180):
            raise HTTPException(400, "截止时间不能超过 180 天")
    else:
        deadline = _default_supplement_deadline(now_dt)

    reward_line = (f"完成奖励：¥{reward / 100:.2f}（审核通过后发放给接单人）\n"
                   if reward > 0 else "")
    desc = (f"【知识补充】{q.title}\n\n"
            f"要补充什么：\n{(q.description or '（暂无描述，按标题补充通用答案）').strip()}\n\n"
            f"累计出现 {q.hit_count} 次 · 类型：{q.qtype}\n{reward_line}").strip()
    payload = TicketCreate(
        title=f"补充知识：{q.title}"[:200],
        description=desc[:2000],
        ticket_type=TicketType.SUPPORT,
        priority=TicketPriority.MEDIUM,
        # 留空 → 建单为「待处理」并触发既有 AI 派单链路
        assigned_to=assignee or None,
        deadline_at=deadline,
        metadata_info={"ticket_kind": "kb_supplement",
                       "supplement_question_id": qid, "kb_no": kb_no,
                       "reward_cents": reward,
                       "assign_mode": "auto" if auto_dispatch else "manual"},
    )
    # create_ticket 内部 db.begin()：用独立会话，避免和请求会话的事务冲突
    async with AsyncSessionLocal() as task_db:
        ticket = await TicketService.create_ticket(
            task_db, payload,
            created_by=to_user_id(_uid(user)) or _uid(user),
            comment_attachment_map={}, token=user.get("token"),
            # 新建工单提醒：编号位显示专属号 kb-n（字符型字段只能字母数字符号），
            # 所属项目位标「知识补充」，与常规工单区分；链接仍用真实 task id
            notify_project_label="知识补充",
            notify_number_label=f"kb-{kb_no}")
        # 补充单不参与「阶段性处理 / 协商节点」：建单时服务按 ticket_type 自动挂了模板第一个节点，
        # 不清掉的话系统任务卡片会显示「时间节点 · 待确认」这类协商角标。
        ticket.curr_step_id = None
        ticket.curr_step_name = None
        ticket.curr_step_endtime = None
        ticket.step_last_updated_by = None
        ticket.step_phase_round = 0
        ticket.step_negotiation_round = 0
        ticket.curr_step_agreed = False
        await task_db.commit()

    q.ticket_id = ticket.id
    q.ticket_no = kb_no
    q.status = "ticketed"
    q.assignee_id = assignee_id or None
    q.assignee_name = assignee_name or None
    q.reward_cents = reward
    await db.commit()
    logger.info(f"[kb-supplement] {qid} 提补充工单 #{kb_no} (task={ticket.id}) → "
                f"{assignee_name or '自动派单'}，奖励 {reward} 分")
    return {"code": 0, "created": True, "ticket_id": ticket.id, "ticket_no": kb_no,
            "assignee_name": assignee_name, "reward_cents": reward,
            "assign_mode": "auto" if auto_dispatch else "manual"}


class ReturnReq(BaseModel):
    reason: str = ""


@kb_supplement_router.post("/{qid}/return")
async def return_supplement_ticket(
    qid: str,
    req: ReturnReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """接单人退回：原因必填 → 工单关闭、知识点回「待补充」、回到管理员池。"""
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    uid = _uid(user)
    if not (_is_admin(user) or _is_assignee(uid, await _live_assignee(db, q))):
        raise HTTPException(403, "仅该补充任务的接单人可退回")
    if q.status not in ("ticketed", "rejected"):
        raise HTTPException(400, "只有「待填写 / 已驳回」状态可以退回")
    reason = (req.reason or "").strip()
    if not reason:
        raise HTTPException(400, "请填写退回原因")

    await _close_supplement_ticket(q.ticket_id)
    q.status = "open"
    q.ticket_id = None
    q.ticket_no = None        # 号随单，退回后作废；重新提会拿新号
    q.assignee_id = None
    q.assignee_name = None
    q.review_comment = None   # 退回即作废上一轮审核意见
    q.reward_cents = 0        # 奖励随单作废，重新提时再选
    # 退回原因落库：此前只 logger.info，管理员在待补充详情页看不到（1215 实锤）
    q.return_reason = reason[:500]
    q.returned_by = str(user.get("name") or "") or _uname(user) or uid
    q.returned_at = datetime.now()
    await db.commit()
    logger.info(f"[kb-supplement] {qid} 被 {user.get('name') or uid} 退回：{reason}")
    return {"code": 0, "reason": reason}


class DeadlineReq(BaseModel):
    deadline_at: datetime


@kb_supplement_router.post("/{qid}/deadline")
async def update_supplement_deadline(
    qid: str,
    req: DeadlineReq,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """知识库管理员改期：更新在途补充工单的截止时间。"""
    user = _require_operator(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    if not q.ticket_id:
        raise HTTPException(400, "该知识点没有在途工单，不能改期")
    dl = req.deadline_at
    if dl.tzinfo is None:
        dl = dl.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if dl <= now:
        raise HTTPException(400, "截止时间必须晚于当前时间")
    if dl > now + timedelta(days=180):
        raise HTTPException(400, "截止时间不能超过 180 天")
    t = await db.get(Ticket, int(q.ticket_id))
    if t is None or t.status in (TicketStatus.CLOSED, TicketStatus.CANCELED):
        raise HTTPException(400, "工单已结束，不能改期")
    t.deadline_at = dl
    await db.commit()
    logger.info(f"[kb-supplement] {qid} 截止时间改为 {dl.isoformat()}"
                f" by {user.get('name') or _uname(user)}")
    return {"code": 0, "deadline_at": dl.isoformat()}


@kb_supplement_router.post("/{qid}/revoke")
async def revoke_supplement_ticket(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """知识库管理员撤回在途补充工单：工单关闭、知识点回「待补充」，可重新提。"""
    user = _require_operator(user)
    q = await db.get(KbSupplementQuestion, qid)
    if not q:
        raise HTTPException(404, "知识点不存在")
    if not q.ticket_id:
        raise HTTPException(400, "该知识点没有在途工单")
    if q.status not in ("ticketed", "rejected"):
        raise HTTPException(400, "只有「待填写 / 已驳回」状态可以撤回；审核中请先驳回")
    await _close_supplement_ticket(q.ticket_id)
    q.status = "open"
    q.ticket_id = None
    q.ticket_no = None        # 号随单，撤回后作废；重新提会拿新号
    q.assignee_id = None
    q.assignee_name = None
    q.review_comment = None
    q.reward_cents = 0        # 奖励随单作废，重新提时再选
    await db.commit()
    logger.info(f"[kb-supplement] {qid} 被 {user.get('name') or _uname(user)} 撤回")
    return {"code": 0}


@kb_supplement_router.post("/{qid}/withdraw")
async def withdraw_question(
    qid: str,
    db: AsyncSession = Depends(get_db),
    user=Depends(get_current_active_user_from_token),
):
    """撤回推送（工作台审核台调用，admin 登录）：删除还没被处理过的知识点。

    只允许撤回「未开始处理」的缺口知识点（status=open、非用户投稿、无补充草稿、
    无补充工单）；已提工单 / 有草稿 / 审核中的保留，避免抹掉部门的工作成果。
    幂等：记录已不存在时返回 deleted=False（重复撤回 / 已被删）视为成功。
    """
    if not _is_admin(user):
        raise HTTPException(403, "仅管理员可撤回知识点")
    q = await db.get(KbSupplementQuestion, qid)
    if q is None:
        return {"code": 0, "deleted": False}
    if (getattr(q, "source", "gap") or "gap") == "user":
        raise HTTPException(400, "用户自助投稿不能在此撤回")
    if q.status != "open" or q.ticket_id:
        raise HTTPException(400, f"该知识点已进入处理流程（{q.status}），不能撤回")
    nd = (await db.execute(
        select(func.count(KbSupplementDraft.id))
        .where(KbSupplementDraft.question_id == qid))).scalar() or 0
    if nd:
        raise HTTPException(400, "该知识点已有补充草稿，不能撤回")
    await db.delete(q)
    await db.commit()
    logger.info(f"[kb-supplement] {qid} 推送已撤回（操作人 {user.get('name') or _uname(user)}）")
    return {"code": 0, "deleted": True}
