"""工单排查状态。人工纠正独立于模型摘要，共用现有 task_agent_state 行。"""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.core.ticket_roles import get_ticket_roles
from app.core.user_identity import actor_username
from app.models.task import Task, TaskAgentState, TaskComment
from app.modules.admin.api.auth import has_permission_code
from app.modules.tasks.services.knowledge_review import raw_access_guard

router = APIRouter(tags=["task-investigation"], dependencies=[Depends(raw_access_guard)])
CORRECTION = "_engineer_correction_v1"


class Correction(BaseModel):
    revision: int = Field(ge=0)
    note: str = Field(max_length=600)


async def _load(db, task_id, actor, *, lock=False):
    stmt = select(Task).where(Task.id == task_id)
    # 与后台摘要和排查记录使用相同的父行锁，覆盖首次建行。
    task = (await db.execute(stmt.with_for_update() if lock else stmt)).scalar_one_or_none()
    if task is None:
        raise HTTPException(404, "工单不存在")
    if not has_permission_code(actor, "backend:tasks:operate"):
        roles = await get_ticket_roles(db, task, actor)
        if not roles or not roles.is_assignee:
            raise HTTPException(403, "仅工单处理人或具有工单操作权限的人员可使用排查状态")
    return (await db.execute(select(TaskAgentState).where(TaskAgentState.task_id == task_id))).scalar_one_or_none()


def _correction(state):
    item = state.get(CORRECTION) or {}
    return {k: item.get(k) for k in ("note", "author", "updated_at")} | {"revision": item.get("revision", 0)}


def _lines(value):
    lines = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, dict):
            text = item.get("fact") or item.get("direction") or item.get("text") or item.get("content")
            detail = " · ".join(str(item[k]) for k in ("source", "quote", "why") if item.get(k))
            item = f"{text}（{detail}）" if text and detail else text
        if isinstance(item, str) and item.strip():
            lines.append(item.strip())
    return lines


async def _view(db, task_id, row):
    state = row.state if row and isinstance(row.state, dict) else {}
    correction = _correction(state)
    # 旧折叠可能包含非公开讨论。只展示公开版摘要和仍公开的排查回合。
    fields = ("goal", "current_judgment", "confirmed_facts", "ruled_out", "failed_attempts",
              "key_identifiers", "open_next_steps", "open_questions", "corrected")
    summary = {k: _lines(state.get(k)) for k in fields} if state.get("_public_only") else {}
    turns = [t for t in state.get("_investigation_v1") or []
             if isinstance(t, dict) and type(t.get("comment")) is int]
    if turns:
        public = set((await db.execute(select(TaskComment.id).where(
            TaskComment.task_id == task_id, TaskComment.is_public.is_(True),
            TaskComment.id.in_([t["comment"] for t in turns])))).scalars())
        turns = [t for t in turns if t["comment"] in public]
    latest = turns[-1] if turns else {}
    # 仅展示同环境、同一问题且仍公开的判断。人工纠正立即使历史排除失效。
    exclusions = {}
    for turn in reversed(turns):
        if turn.get("env") != latest.get("env"):
            continue
        if turn.get("correction_revision") != correction["revision"]:
            break
        for note in turn.get("exclusions") or []:
            if isinstance(note, dict) and isinstance(note.get("text"), str):
                exclusions.setdefault((note.get("direction"), note.get("scope")), note)
        if turn.get("progress") == "new" or turn.get("response") == "corrected":
            break
    if exclusions:
        summary["exclusions"] = [note["text"] for note in exclusions.values()]
    return {
        "summary": summary, "pending": _lines(latest.get("pending")),
        "reported": _lines(latest.get("reported")),
        "actions": list(dict.fromkeys(t["action"] for t in reversed(turns)
                                      if t.get("env") == latest.get("env") and isinstance(t.get("action"), str))),
        "correction": correction,
        "applied": any(t.get("correction_revision") == correction["revision"] for t in turns),
    }


@router.get("/{task_id}/investigation")
async def get_investigation(task_id: int, db: AsyncSession = Depends(get_async_db),
                            actor: dict = Depends(get_current_active_user_from_token)):
    return await _view(db, task_id, await _load(db, task_id, actor))


@router.put("/{task_id}/investigation")
async def correct_investigation(task_id: int, payload: Correction, db: AsyncSession = Depends(get_async_db),
                                actor: dict = Depends(get_current_active_user_from_token)):
    row = await _load(db, task_id, actor, lock=True)
    state = row.state if row and isinstance(row.state, dict) else {}
    current = _correction(state)
    if payload.revision != current["revision"]:
        raise HTTPException(409, "纠正已由其他人更新，请刷新后核对")
    note = payload.note.strip()
    if not note and (payload.note or not current["note"]):
        raise HTTPException(422, "请填写纠正内容")
    if row is None:
        row = TaskAgentState(task_id=task_id)
        db.add(row)
    row.state = {**state, CORRECTION: {
        "revision": payload.revision + 1, "note": note, "author": actor_username(actor),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }}
    view = await _view(db, task_id, row)
    await db.commit()
    return view
