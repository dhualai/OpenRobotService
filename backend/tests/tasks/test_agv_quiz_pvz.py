"""AGV 阳光保卫战（PvZ 玩法）后端测试 — SQLite 内存库服务层流程。"""
import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.agv_quiz import AgvQuizPvzPlay, AgvQuizQuestion
from app.modules.tasks.services import agv_quiz_pvz_service as service


@pytest_asyncio.fixture
async def db():
    # :memory: 必须配 StaticPool——否则每个连接都是独立的新空库
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        # 只建 PvZ 用到的两张表（全库 create_all 会因 MySQL 专用类型在 SQLite 编译失败）
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(
            sync_conn,
            tables=[AgvQuizQuestion.__table__, AgvQuizPvzPlay.__table__],
        ))
        # 排行榜只查 users.id/name 两列，建最小 users 表即可
        await conn.execute(text(
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), name VARCHAR(128))"
        ))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _question(seq: int, correct: str = "A"):
    return AgvQuizQuestion(
        level=1,
        seq=seq,
        payload={
            "stem": f"随机题{seq}",
            "options": [{"key": "A", "text": "甲"}, {"key": "B", "text": "乙"},
                        {"key": "C", "text": "丙"}, {"key": "D", "text": "丁"}],
            "correct_keys": [correct],
            "explanation": "解析",
            "question_type": "single_choice",
        },
        enabled=True,
        created_at=service.utcnow(),
        updated_at=service.utcnow(),
    )


async def _seed(db, count: int = 5):
    for seq in range(1, count + 1):
        db.add(_question(seq))
    await db.commit()


def _actor(user_id: str):
    return {"id": user_id, "username": f"user_{user_id}"}


def test_combo_bonus_capped():
    assert service._combo_bonus(1) == 2
    assert service._combo_bonus(5) == 10
    assert service._combo_bonus(9) == 10  # 封顶


@pytest.mark.asyncio
async def test_random_question_hides_answers(db):
    await _seed(db)
    for _ in range(5):
        question = await service.random_question(db)
        assert "correct_keys" not in question
        assert question["stem"].startswith("随机题")
        assert len(question["options"]) == 4


@pytest.mark.asyncio
async def test_random_question_empty_pool(db):
    with pytest.raises(HTTPException) as exc:
        await service.random_question(db)
    assert exc.value.status_code == 503


@pytest.mark.asyncio
async def test_start_game(db):
    await _seed(db)
    game = await service.start_game(db, _actor("u1"))
    assert game["initial_sun"] == 100
    assert game["play_id"]


@pytest.mark.asyncio
async def test_answer_scoring_and_combo(db):
    await _seed(db)
    question = await service.random_question(db)
    game = await service.start_game(db, _actor("u1"))
    play_id = game["play_id"]

    # 连对 2 题：25 + 连击加成（第 1 连 +2、第 2 连 +4）
    first = await service.answer(db, _actor("u1"), play_id, question["id"], ["A"])
    assert first["is_correct"] and first["gained"] == 27 and first["combo"] == 1
    second = await service.answer(db, _actor("u1"), play_id, question["id"], ["A"])
    assert second["is_correct"] and second["gained"] == 29 and second["combo"] == 2
    assert second["sun_total"] == 56

    # 答错：0 阳光、连击清零、返回正确答案与解析
    wrong = await service.answer(db, _actor("u1"), play_id, question["id"], ["B"])
    assert not wrong["is_correct"] and wrong["gained"] == 0 and wrong["combo"] == 0
    assert wrong["correct_keys"] == ["A"] and wrong["explanation"] == "解析"
    assert wrong["total_count"] == 3 and wrong["correct_count"] == 2

    # 同一题可循环重复作答（PvZ 随机抽题不防重复）
    again = await service.answer(db, _actor("u1"), play_id, question["id"], ["A"])
    assert again["is_correct"]


@pytest.mark.asyncio
async def test_answer_validation(db):
    await _seed(db)
    question = await service.random_question(db)
    game = await service.start_game(db, _actor("u1"))
    play_id = game["play_id"]

    with pytest.raises(HTTPException):  # 无效选项
        await service.answer(db, _actor("u1"), play_id, question["id"], ["E"])
    with pytest.raises(HTTPException):  # 单选多选
        await service.answer(db, _actor("u1"), play_id, question["id"], ["A", "B"])
    with pytest.raises(HTTPException):  # 空选项
        await service.answer(db, _actor("u1"), play_id, question["id"], [])
    with pytest.raises(HTTPException) as exc:  # 他人不能代答
        await service.answer(db, _actor("u2"), play_id, question["id"], ["A"])
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_finish_scoring_and_idempotent(db):
    await _seed(db)
    question = await service.random_question(db)
    game = await service.start_game(db, _actor("u1"))
    play_id = game["play_id"]
    for _ in range(5):
        await service.answer(db, _actor("u1"), play_id, question["id"], ["A"])
    # 答对 5 题：27+29+31+33+35 = 155 阳光
    result = await service.finish_game(db, _actor("u1"), play_id, zombies_killed=2)
    assert result["sun_total"] == 155
    assert result["score"] == 155 + 2 * 100
    assert result["combo_max"] == 5
    assert result["correct_count"] == 5 and result["total_count"] == 5

    # 幂等：重复结算返回同样结果
    again = await service.finish_game(db, _actor("u1"), play_id, zombies_killed=99)
    assert again["score"] == result["score"]

    # 已结束对局不能再答题
    with pytest.raises(HTTPException) as exc:
        await service.answer(db, _actor("u1"), play_id, question["id"], ["A"])
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_finish_without_any_answer(db):
    await _seed(db)
    game = await service.start_game(db, _actor("u1"))
    result = await service.finish_game(db, _actor("u1"), game["play_id"], zombies_killed=1)
    assert result["score"] == 100  # 0 阳光 + 1 击杀


@pytest.mark.asyncio
async def test_leaderboard(db):
    await _seed(db)
    await db.execute(text("INSERT INTO users (id, username, name) VALUES ('u1', 'u1', '甲'), ('u2', 'u2', '乙')"))
    await db.commit()
    question = await service.random_question(db)

    # u1 两局：第一局分高、第二局分低 → 只取最佳；u2 一局
    game1 = await service.start_game(db, _actor("u1"))
    for _ in range(4):
        await service.answer(db, _actor("u1"), game1["play_id"], question["id"], ["A"])
    await service.finish_game(db, _actor("u1"), game1["play_id"], zombies_killed=3)  # 27+29+31+33=120 + 300
    game2 = await service.start_game(db, _actor("u1"))
    await service.finish_game(db, _actor("u1"), game2["play_id"], zombies_killed=1)  # 100

    game3 = await service.start_game(db, _actor("u2"))
    await service.answer(db, _actor("u2"), game3["play_id"], question["id"], ["B"])
    await service.finish_game(db, _actor("u2"), game3["play_id"], zombies_killed=2)  # 200

    board = await service.get_leaderboard(db, _actor("u2"))
    assert board["items"][0]["name"] == "甲"
    assert board["items"][0]["best_score"] == 420
    assert board["items"][1]["best_score"] == 200
    assert board["my_rank"] == 2

    # 未上榜用户 my_rank 为 None
    empty = await service.get_leaderboard(db, _actor("u3"))
    assert empty["my_rank"] is None
