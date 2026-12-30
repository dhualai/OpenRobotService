"""AGV 阳光保卫战（植物大战僵尸玩法）API — 挂在 /tasks 下，登录即可访问。

路径前缀完整为 /api/tasks/agv-quiz/pvz/*，前端通过 API_CONFIG.TASKS 调用。
"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.core.auth_routes import get_current_active_user_from_token
from app.core.database import get_async_db
from app.modules.tasks.services import agv_quiz_pvz_service as service

router = APIRouter(prefix="/agv-quiz/pvz", tags=["tasks-agv-quiz-pvz"])


class AnswerBody(BaseModel):
    question_id: str = Field(min_length=1, max_length=32)
    keys: list[str] = Field(min_length=1, max_length=6)


class FinishBody(BaseModel):
    zombies_killed: int = Field(0, ge=0)


@router.post("/games")
async def start_game(db=Depends(get_async_db), actor=Depends(get_current_active_user_from_token)):
    return await service.start_game(db, actor)


@router.get("/question")
async def question(db=Depends(get_async_db), actor=Depends(get_current_active_user_from_token)):
    return await service.random_question(db)


@router.post("/games/{play_id}/answer")
async def answer(
    play_id: str,
    body: AnswerBody,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.answer(db, actor, play_id, body.question_id, body.keys)


@router.post("/games/{play_id}/finish")
async def finish(
    play_id: str,
    body: FinishBody | None = None,
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    kills = body.zombies_killed if body else 0
    return await service.finish_game(db, actor, play_id, kills)


@router.get("/leaderboard")
async def leaderboard(
    limit: int = Query(50, ge=1, le=200),
    db=Depends(get_async_db),
    actor=Depends(get_current_active_user_from_token),
):
    return await service.get_leaderboard(db, actor, limit)
