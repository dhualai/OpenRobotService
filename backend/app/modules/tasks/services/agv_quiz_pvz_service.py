"""AGV 阳光保卫战（植物大战僵尸玩法）— 服务层。

规则（与玩法设计一致）：
- 开局领 100 阳光；向日葵采阳光时前端随机抽题，答对 +25 阳光（连击加成 min(2n, 10)），
  答错阳光消失（本题得 0 阳光且连击清零）。
- 僵尸攻防（波次/种植/啃咬）在前端进行，服务端只负责抽题、判题与记账。
- 植物全灭即游戏结束，前端提交击杀数结算；最终得分 = 累计阳光 + 击杀 × 100。
- 排行榜按「历史最佳单局得分」排名（只统计已结算对局）。
"""
import random
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.agv_quiz import AgvQuizPvzPlay, AgvQuizQuestion
from app.models.identity import UserDB

INITIAL_SUN = 100        # 开局赠送阳光
BASE_SUN = 25            # 答对基础阳光
COMBO_BONUS_CAP = 10     # 连击加成封顶
KILL_SCORE = 100         # 每击杀一只僵尸的得分


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _actor_id(actor) -> str:
    return str(actor.get("id") or actor.get("username") or "")


def _combo_bonus(combo: int) -> int:
    """第 n 连击的阳光加成：min(2n, 10)。"""
    return min(2 * combo, COMBO_BONUS_CAP)


def _question_brief(question: AgvQuizQuestion):
    """做题人视角题目——剥离 correct_keys，解析由提交接口返回。"""
    payload = question.payload or {}
    return {
        "id": question.id,
        "question_type": payload.get("question_type", "single_choice"),
        "stem": payload.get("stem", ""),
        "options": payload.get("options", []),
    }


async def random_question(db):
    """从启用题库随机抽 1 题（脱敏）。允许同一题反复抽到。"""
    ids = list((await db.execute(
        select(AgvQuizQuestion.id).where(AgvQuizQuestion.enabled.is_(True))
    )).scalars().all())
    if not ids:
        raise HTTPException(503, "题库为空，请先在管理端导入题目")
    question = (await db.execute(
        select(AgvQuizQuestion).where(AgvQuizQuestion.id == random.choice(ids))
    )).scalar_one()
    return _question_brief(question)


async def start_game(db, actor):
    """开局：创建对局记录，返回开局阳光。"""
    play = AgvQuizPvzPlay(
        user_id=_actor_id(actor),
        status="playing",
        sun_total=0,
        zombies_killed=0,
        correct_count=0,
        total_count=0,
        combo=0,
        combo_max=0,
        score=0,
        started_at=utcnow(),
    )
    db.add(play)
    await db.commit()
    await db.refresh(play)
    return {"play_id": play.id, "initial_sun": INITIAL_SUN}


async def _own_game(db, user_id: str, play_id: str):
    play = (await db.execute(
        select(AgvQuizPvzPlay).where(
            AgvQuizPvzPlay.id == play_id,
            AgvQuizPvzPlay.user_id == user_id,
        )
    )).scalar_one_or_none()
    if play is None:
        raise HTTPException(404, "对局不存在")
    return play


async def answer(db, actor, play_id: str, question_id: str, keys: list[str]):
    """判题并记账：答对加阳光（连击加成），答错阳光消失（0 阳光、连击清零）。"""
    user_id = _actor_id(actor)
    play = await _own_game(db, user_id, play_id)
    if play.status != "playing":
        raise HTTPException(409, "对局已结束")

    question = (await db.execute(
        select(AgvQuizQuestion).where(
            AgvQuizQuestion.id == question_id,
            AgvQuizQuestion.enabled.is_(True),
        )
    )).scalar_one_or_none()
    if question is None:
        raise HTTPException(404, "题目不存在或未启用")

    payload = question.payload or {}
    option_keys = {option.get("key") for option in payload.get("options", [])}
    submitted = list(dict.fromkeys(keys))  # 去重保序
    if not submitted or any(key not in option_keys for key in submitted):
        raise HTTPException(422, "无效的选项")
    question_type = payload.get("question_type", "single_choice")
    if question_type == "single_choice" and len(submitted) != 1:
        raise HTTPException(422, "单选题只能选择一个选项")

    correct_keys = payload.get("correct_keys", [])
    is_correct = set(submitted) == set(correct_keys)

    if is_correct:
        play.combo += 1
        gained = BASE_SUN + _combo_bonus(play.combo)
        play.combo_max = max(play.combo_max, play.combo)
        play.sun_total += gained
        play.correct_count += 1
    else:
        play.combo = 0
        gained = 0
    play.total_count += 1
    await db.commit()

    return {
        "is_correct": is_correct,
        "correct_keys": correct_keys,
        "explanation": payload.get("explanation", ""),
        "combo": play.combo,
        "gained": gained,
        "sun_total": play.sun_total,
        "correct_count": play.correct_count,
        "total_count": play.total_count,
    }


def _finish_payload(play: AgvQuizPvzPlay):
    return {
        "play_id": play.id,
        "score": play.score,
        "sun_total": play.sun_total,
        "zombies_killed": play.zombies_killed,
        "correct_count": play.correct_count,
        "total_count": play.total_count,
        "combo_max": play.combo_max,
    }


async def finish_game(db, actor, play_id: str, zombies_killed: int = 0):
    """结算：植物全灭时调用。幂等——重复调用返回同一结算结果。"""
    user_id = _actor_id(actor)
    play = await _own_game(db, user_id, play_id)
    if play.status == "finished":
        return _finish_payload(play)

    play.zombies_killed = max(play.zombies_killed, max(zombies_killed, 0))
    play.score = play.sun_total + play.zombies_killed * KILL_SCORE
    play.status = "finished"
    play.finished_at = utcnow()
    await db.commit()
    await db.refresh(play)
    return _finish_payload(play)


async def get_leaderboard(db, actor, limit: int = 50):
    """历史最佳单局得分榜 + 我的名次。"""
    limit = limit if isinstance(limit, int) else 50  # 测试直调时 Query 默认值不解析
    best = (
        select(
            AgvQuizPvzPlay.user_id.label("user_id"),
            func.max(AgvQuizPvzPlay.score).label("best_score"),
            func.max(AgvQuizPvzPlay.finished_at).label("last_finished_at"),
        )
        .where(AgvQuizPvzPlay.status == "finished")
        .group_by(AgvQuizPvzPlay.user_id)
        .subquery("pvz_best")
    )
    rows = (await db.execute(
        select(best.c.user_id, best.c.best_score)
        .order_by(best.c.best_score.desc(), best.c.last_finished_at.asc())
        .limit(max(limit, 1))
    )).all()

    user_ids = [row.user_id for row in rows]
    name_map = {}
    if user_ids:
        users = (await db.execute(
            select(UserDB.id, UserDB.name).where(UserDB.id.in_(user_ids))
        )).all()
        name_map = {user.id: (user.name or "").strip() or "未设置姓名" for user in users}

    items = [
        {"rank": index, "name": name_map.get(row.user_id, "未设置姓名"), "best_score": row.best_score}
        for index, row in enumerate(rows, start=1)
    ]
    my_rank = next(
        (index for index, row in enumerate(rows, start=1) if row.user_id == _actor_id(actor)),
        None,
    )
    return {"items": items, "my_rank": my_rank}
