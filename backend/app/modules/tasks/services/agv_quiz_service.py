"""AGV 行业 100 题闯关小游戏 — 服务层。

规则（与设计方案一致）：
- 10 关 × 10 题，关卡顺序即题目表 level/seq。
- 每题基础 10 分，连击加成：第 n 连击 +min(2n, 10)。
- 电量每关 10 格，答错扣 1，归零立即终止（failed，0 星）。
- 星级：答对 ≥9 三星、7~8 两星、5~6 一星、其余失败；三星解锁下一关。
- 排行榜按「10 关历史最佳分之和」排名，同分按最高连击/先达成者在前。
"""
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select

from app.models.agv_quiz import AgvQuizPlay, AgvQuizQuestion
from app.models.identity import UserDB

TOTAL_LEVELS = 10
QUESTIONS_PER_LEVEL = 10
MAX_BATTERY = 10
BASE_SCORE = 10          # 每题基础分
COMBO_BONUS_CAP = 10     # 连击加成封顶
UNLOCK_STARS = 3         # 解锁下一关所需星级


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _actor_id(actor) -> str:
    return str(actor.get("id") or actor.get("username") or "")


def _stars_for(correct_count: int) -> int:
    if correct_count >= 9:
        return 3
    if correct_count >= 7:
        return 2
    if correct_count >= 5:
        return 1
    return 0


def _combo_bonus(combo: int) -> int:
    """第 n 连击的加成：min(2n, 10)。"""
    return min(2 * combo, COMBO_BONUS_CAP)


def _enabled_questions():
    return select(AgvQuizQuestion).where(AgvQuizQuestion.enabled.is_(True))


async def _level_questions(db, level: int):
    rows = (await db.execute(
        _enabled_questions().where(AgvQuizQuestion.level == level)
        .order_by(AgvQuizQuestion.seq)
    )).scalars().all()
    return list(rows)


async def _user_best(db, user_id: str):
    """用户每关历史最佳 {level: (stars, score)}，只统计已结算的局。"""
    plays = (await db.execute(
        select(AgvQuizPlay).where(
            AgvQuizPlay.user_id == user_id,
            AgvQuizPlay.status == "finished",
        )
    )).scalars().all()
    best = {}
    for play in plays:
        prev = best.get(play.level)
        # 同关按星级优先、得分次之保留最佳
        if prev is None or (play.stars, play.score) > prev:
            best[play.level] = (play.stars, play.score)
    return best


def _unlocked_levels(best: dict) -> set[int]:
    unlocked = {1}
    for level in range(2, TOTAL_LEVELS + 1):
        prev_stars = best.get(level - 1, (0, 0))[0]
        if prev_stars >= UNLOCK_STARS:
            unlocked.add(level)
    return unlocked


async def _require_question(db, level: int, question_id: str):
    question = (await db.execute(
        _enabled_questions().where(
            AgvQuizQuestion.level == level,
            AgvQuizQuestion.id == question_id,
        )
    )).scalar_one_or_none()
    if question is None:
        raise HTTPException(404, "题目不存在或未启用")
    return question


async def _own_play(db, user_id: str, play_id: str):
    play = (await db.execute(
        select(AgvQuizPlay).where(
            AgvQuizPlay.id == play_id,
            AgvQuizPlay.user_id == user_id,
        )
    )).scalar_one_or_none()
    if play is None:
        raise HTTPException(404, "对局不存在")
    return play


def _question_brief(question: AgvQuizQuestion):
    """做题人视角题目——剥离 correct_keys，解析由提交接口返回。"""
    payload = question.payload or {}
    return {
        "id": question.id,
        "seq": question.seq,
        "question_type": payload.get("question_type", "single_choice"),
        "stem": payload.get("stem", ""),
        "options": payload.get("options", []),
    }


async def get_overview(db, actor):
    """总星数、总分、每关状态与解锁情况、排行榜名次。"""
    user_id = _actor_id(actor)
    best = await _user_best(db, user_id)
    unlocked = _unlocked_levels(best)
    levels = []
    for level in range(1, TOTAL_LEVELS + 1):
        stars, score = best.get(level, (0, 0))
        levels.append({
            "level": level,
            "stars": stars,
            "best_score": score,
            "unlocked": level in unlocked,
        })
    total_stars = sum(item["stars"] for item in levels)
    total_score = sum(item["best_score"] for item in levels)
    rank = await _my_rank(db, user_id)
    return {
        "total_levels": TOTAL_LEVELS,
        "total_stars": total_stars,
        "total_score": total_score,
        "levels": levels,
        "rank": rank,
    }


async def list_level_questions(db, actor, level: int):
    """该关 10 题（脱敏）。未解锁关卡不允许查看。"""
    if not 1 <= level <= TOTAL_LEVELS:
        raise HTTPException(422, "关卡不存在")
    best = await _user_best(db, _actor_id(actor))
    if level not in _unlocked_levels(best):
        raise HTTPException(403, "尚未解锁该关卡，请先三星通关上一关")
    questions = await _level_questions(db, level)
    if len(questions) != QUESTIONS_PER_LEVEL:
        raise HTTPException(503, "该关题库未就绪，请稍后再试")
    return {"level": level, "questions": [_question_brief(q) for q in questions]}


async def start_play(db, actor, level: int):
    """开始一局：校验已解锁 + 题库完整，服务端记录 started_at。"""
    if not 1 <= level <= TOTAL_LEVELS:
        raise HTTPException(422, "关卡不存在")
    user_id = _actor_id(actor)
    best = await _user_best(db, user_id)
    if level not in _unlocked_levels(best):
        raise HTTPException(403, "尚未解锁该关卡，请先三星通关上一关")
    questions = await _level_questions(db, level)
    if len(questions) != QUESTIONS_PER_LEVEL:
        raise HTTPException(503, "该关题库未就绪，请稍后再试")

    play = AgvQuizPlay(
        user_id=user_id,
        level=level,
        status="playing",
        score=0,
        combo_max=0,
        correct_count=0,
        stars=0,
        battery_left=MAX_BATTERY,
        answers=[],
        started_at=utcnow(),
    )
    db.add(play)
    await db.commit()
    await db.refresh(play)
    return {"play_id": play.id, "level": level, "question_ids": [q.id for q in questions]}


async def answer_question(db, actor, play_id: str, question_id: str, keys: list[str]):
    """判题并推进对局状态。返回对错/解析/连击/电量；电量归零立即终止。"""
    user_id = _actor_id(actor)
    play = await _own_play(db, user_id, play_id)
    if play.status != "playing":
        raise HTTPException(409, "对局已结束")

    question = await _require_question(db, play.level, question_id)
    answered_ids = {item.get("question_id") for item in (play.answers or [])}
    if question_id in answered_ids:
        raise HTTPException(409, "该题已作答")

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

    combo = play.answers[-1].get("combo", 0) if play.answers else 0
    if is_correct:
        combo += 1
        gained = BASE_SCORE + _combo_bonus(combo)
        play.combo_max = max(play.combo_max, combo)
        play.score += gained
        play.correct_count += 1
    else:
        combo = 0
        gained = 0
        play.battery_left = max(play.battery_left - 1, 0)

    play.answers = list(play.answers or []) + [{
        "question_id": question_id,
        "is_correct": is_correct,
        "combo": combo,
        "gained": gained,
    }]

    finished = False
    if play.battery_left <= 0:
        play.status = "failed"
        play.finished_at = utcnow()
        finished = True
    await db.commit()

    return {
        "is_correct": is_correct,
        "correct_keys": correct_keys,
        "explanation": payload.get("explanation", ""),
        "combo": combo,
        "gained": gained,
        "battery_left": play.battery_left,
        "score": play.score,
        "correct_count": play.correct_count,
        "finished": finished,
    }


async def finish_play(db, actor, play_id: str):
    """结算：评星 + 解锁提示。幂等——重复调用返回同一结算结果。"""
    user_id = _actor_id(actor)
    play = await _own_play(db, user_id, play_id)
    if play.status == "failed":
        # 电量归零提前终止：0 星，直接返回已有结算
        return _finish_payload(play, unlocked_next=False)
    if play.status == "finished":
        return _finish_payload(play, unlocked_next=play.stars >= UNLOCK_STARS and play.level < TOTAL_LEVELS)

    answered = len(play.answers or [])
    if answered < QUESTIONS_PER_LEVEL:
        raise HTTPException(409, f"还有 {QUESTIONS_PER_LEVEL - answered} 题未作答，无法结算")

    play.stars = _stars_for(play.correct_count)
    play.status = "finished"
    play.finished_at = utcnow()
    await db.commit()
    await db.refresh(play)
    return _finish_payload(play, unlocked_next=play.stars >= UNLOCK_STARS and play.level < TOTAL_LEVELS)


def _finish_payload(play, unlocked_next: bool):
    return {
        "play_id": play.id,
        "level": play.level,
        "stars": play.stars,
        "score": play.score,
        "correct_count": play.correct_count,
        "combo_max": play.combo_max,
        "battery_left": play.battery_left,
        "unlocked_next": unlocked_next,
    }


async def _my_rank(db, user_id: str) -> int | None:
    """按历史最佳总分排名；没有有效战绩时返回 None。"""
    rows = await _leaderboard_rows(db)
    for index, row in enumerate(rows, start=1):
        if row.user_id == user_id:
            return index
    return None


async def _leaderboard_rows(db):
    """每用户每关最佳分 → 求和 → 总分降序。"""
    per_level = (
        select(
            AgvQuizPlay.user_id.label("user_id"),
            AgvQuizPlay.level.label("level"),
            func.max(AgvQuizPlay.score).label("best_score"),
            func.max(AgvQuizPlay.stars).label("best_stars"),
        )
        .where(AgvQuizPlay.status == "finished")
        .group_by(AgvQuizPlay.user_id, AgvQuizPlay.level)
        .subquery("per_level")
    )
    rows = (await db.execute(
        select(
            per_level.c.user_id,
            func.sum(per_level.c.best_score).label("total_score"),
            func.sum(per_level.c.best_stars).label("total_stars"),
            func.max(AgvQuizPlay.finished_at).label("last_finished_at"),
        )
        .join(AgvQuizPlay, AgvQuizPlay.user_id == per_level.c.user_id)
        .group_by(per_level.c.user_id)
        .order_by(
            func.sum(per_level.c.best_score).desc(),
            func.max(AgvQuizPlay.finished_at).asc(),
        )
    )).all()
    return rows


async def get_leaderboard(db, actor, limit: int = 50):
    """总分榜 + 我的名次。"""
    rows = await _leaderboard_rows(db)
    user_ids = [row.user_id for row in rows]
    name_map = {}
    if user_ids:
        users = (await db.execute(
            select(UserDB.id, UserDB.name).where(UserDB.id.in_(user_ids))
        )).all()
        name_map = {user.id: (user.name or "").strip() or "未设置姓名" for user in users}

    items = [
        {
            "rank": index,
            "name": name_map.get(row.user_id, "未设置姓名"),
            "total_score": row.total_score,
            "total_stars": row.total_stars,
        }
        for index, row in enumerate(rows[:limit], start=1)
    ]
    my_rank = next(
        (index for index, row in enumerate(rows, start=1) if row.user_id == _actor_id(actor)),
        None,
    )
    return {"items": items, "my_rank": my_rank}
