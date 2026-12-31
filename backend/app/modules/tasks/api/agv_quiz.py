"""AGV 行业 100 题闯关小游戏 API — 挂在 /tasks 下，登录即可访问。

路径前缀完整为 /api/tasks/agv-quiz/*，前端通过 API_CONFIG.TASKS 调用。
"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.modules.tasks.services import agv_quiz_service as service

router = APIRouter(prefix="/agv-quiz", tags=["tasks-agv-quiz"])


class StartPlayBody(BaseModel):
    level: int = Field(ge=1, le=service.TOTAL_LEVELS)


class AnswerBody(BaseModel):
    question_id: str = Field(min_length=1, max_length=32)
    keys: list[str] = Field(min_length=1, max_length=6)


@router.get("/overview")
async def overview(db=Depends(get_async_db), actor=Depends(get_current_active_user_from_token)):
    return await service.get_overview(db, actor)


@router.get("/levels/{level}/questions")
async def level_questions(
    level: int,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.list_level_questions(db, actor, level)


@router.post("/plays")
async def start_play(
    body: StartPlayBody,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.start_play(db, actor, body.level)


@router.post("/plays/{play_id}/answer")
async def answer(
    play_id: str,
    body: AnswerBody,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.answer_question(db, actor, play_id, body.question_id, body.keys)


@router.post("/plays/{play_id}/finish")
async def finish(
    play_id: str,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.finish_play(db, actor, play_id)


@router.get("/leaderboard")
async def leaderboard(
    limit: int = Query(50, ge=1, le=200),
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.get_leaderboard(db, actor, limit)
