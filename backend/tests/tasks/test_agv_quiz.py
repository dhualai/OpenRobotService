"""AGV 闯关小游戏后端测试 — 纯逻辑 + Excel 解析 + SQLite 内存库服务层流程。"""
import io

import pytest
import pytest_asyncio
from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.models.base import Base
from app.models.agv_quiz import AgvQuizPlay, AgvQuizQuestion
from app.modules.admin.api.agv_quiz import (
    _parse_row,
    _rows_from_workbook,
    _validate_full_grid,
)
from app.modules.tasks.services import agv_quiz_service as service

# ============ 纯逻辑 ============


def test_stars_boundaries():
    assert service._stars_for(10) == 3
    assert service._stars_for(9) == 3
    assert service._stars_for(8) == 2
    assert service._stars_for(7) == 2
    assert service._stars_for(6) == 1
    assert service._stars_for(5) == 1
    assert service._stars_for(4) == 0
    assert service._stars_for(0) == 0


def test_combo_bonus_capped():
    assert service._combo_bonus(1) == 2
    assert service._combo_bonus(2) == 4
    assert service._combo_bonus(5) == 10
    assert service._combo_bonus(6) == 10  # 封顶


def test_unlocked_levels():
    # 无战绩：只有第 1 关
    assert service._unlocked_levels({}) == {1}
    # 第 1 关 3 星 → 第 2 关解锁
    assert 2 in service._unlocked_levels({1: (3, 120)})
    # 第 1 关 2 星 → 第 2 关不解锁
    assert 2 not in service._unlocked_levels({1: (2, 100)})
    # 全 3 星 → 10 关全解锁
    best = {level: (3, 120) for level in range(1, 11)}
    assert len(service._unlocked_levels(best)) == 10


# ============ Excel 解析 ============


def _make_row(**overrides):
    row = {
        "关卡": 1, "题号": 1, "题干": "AGV 全称？",
        "选项A": "自动导引车", "选项B": "自动运输车", "选项C": "自动抓取车", "选项D": "自动导航车",
        "正确答案": "A", "解析": "Automated Guided Vehicle", "题型": "",
    }
    row.update(overrides)
    return row


def test_parse_row_single_choice():
    level, seq, payload = _parse_row(_make_row(), 2)
    assert level == 1 and seq == 1
    assert payload["question_type"] == "single_choice"
    assert payload["correct_keys"] == ["A"]
    assert len(payload["options"]) == 4


def test_parse_row_multi_choice_inferred():
    level, seq, payload = _parse_row(_make_row(正确答案="A,C"), 2)
    assert payload["question_type"] == "multiple_choice"
    assert payload["correct_keys"] == ["A", "C"]


def test_parse_row_errors():
    with pytest.raises(HTTPException):
        _parse_row(_make_row(题干=""), 2)                      # 题干为空
    with pytest.raises(HTTPException):
        _parse_row(_make_row(正确答案="E"), 2)                 # 无效 key
    with pytest.raises(HTTPException):
        _parse_row(_make_row(正确答案="A,B", 题型="single_choice"), 2)  # 单选多答案
    with pytest.raises(HTTPException):
        _parse_row(_make_row(关卡=11), 2)                      # 关卡越界
    with pytest.raises(HTTPException):
        _parse_row(_make_row(选项C="", 选项D="", 正确答案="C"), 2)  # key 对应空选项


def test_validate_full_grid():
    rows = [(level, seq, {}) for level in range(1, 11) for seq in range(1, 11)]
    _validate_full_grid(rows)  # 100 题通过
    with pytest.raises(HTTPException):
        _validate_full_grid(rows[:-1])  # 99 题拒绝
    dup = rows + [(1, 1, {})]
    with pytest.raises(HTTPException):
        _validate_full_grid(dup)  # 重复拒绝
    uneven = [r for r in rows if not (r[0] == 1 and r[1] == 1)]  # 第 1 关缺 1 题
    with pytest.raises(HTTPException):
        _validate_full_grid(uneven)


def test_rows_from_workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["关卡", "题号", "题干", "选项A", "选项B", "选项C", "选项D", "正确答案", "解析", "题型"])
    for level in range(1, 11):
        for seq in range(1, 11):
            sheet.append([level, seq, f"第{level}关第{seq}题", "A项", "B项", "C项", "D项", "A", "解析", ""])
    buffer = io.BytesIO()
    workbook.save(buffer)
    rows = _rows_from_workbook(buffer.getvalue())
    assert len(rows) == 100
    assert rows[0][0] == 1 and rows[0][1] == 1


# ============ SQLite 内存库服务层流程 ============


@pytest_asyncio.fixture
async def db():
    # :memory: 必须配 StaticPool——否则每个连接都是独立的新空库
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        # 只建闯关两张表（全库 create_all 会因 LONGTEXT/TINYINT 等 MySQL 类型在 SQLite 编译失败）
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(
            sync_conn,
            tables=[AgvQuizQuestion.__table__, AgvQuizPlay.__table__],
        ))
        # 排行榜只查 users.id/name 两列，建最小 users 表即可（真实表含 MySQL 专用类型）
        await conn.execute(text(
            "CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), name VARCHAR(128))"
        ))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _question(level: int, seq: int, correct: str = "A"):
    return AgvQuizQuestion(
        level=level,
        seq=seq,
        payload={
            "stem": f"第{level}关第{seq}题",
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


async def _seed_two_levels(db):
    for level in (1, 2):
        for seq in range(1, 11):
            db.add(_question(level, seq))
    await db.commit()


def _actor(user_id: str):
    return {"id": user_id, "username": f"user_{user_id}"}


@pytest.mark.asyncio
async def test_start_play_locked_level(db):
    await _seed_two_levels(db)
    with pytest.raises(HTTPException) as exc:
        await service.start_play(db, _actor("u1"), level=2)
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_answer_scoring_and_battery(db):
    await _seed_two_levels(db)
    play = await service.start_play(db, _actor("u1"), level=1)
    play_id = play["play_id"]
    question_ids = play["question_ids"]

    # 连对 2 题：第 1 连 +2、第 2 连 +4
    first = await service.answer_question(db, _actor("u1"), play_id, question_ids[0], ["A"])
    assert first["is_correct"] and first["gained"] == 12 and first["combo"] == 1
    second = await service.answer_question(db, _actor("u1"), play_id, question_ids[1], ["A"])
    assert second["is_correct"] and second["gained"] == 14 and second["combo"] == 2

    # 答错：连击清零、电量 -1
    wrong = await service.answer_question(db, _actor("u1"), play_id, question_ids[2], ["B"])
    assert not wrong["is_correct"] and wrong["combo"] == 0
    assert wrong["battery_left"] == 9
    assert wrong["correct_keys"] == ["A"] and wrong["explanation"] == "解析"

    # 重复作答拒绝
    with pytest.raises(HTTPException) as exc:
        await service.answer_question(db, _actor("u1"), play_id, question_ids[0], ["A"])
    assert exc.value.status_code == 409

    # 无效选项拒绝
    with pytest.raises(HTTPException):
        await service.answer_question(db, _actor("u1"), play_id, question_ids[3], ["E"])

    # 他人不能代答
    with pytest.raises(HTTPException) as exc:
        await service.answer_question(db, _actor("u2"), play_id, question_ids[3], ["A"])
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_finish_stars_and_unlock(db):
    await _seed_two_levels(db)
    play = await service.start_play(db, _actor("u1"), level=1)
    play_id = play["play_id"]
    # 全对 10 题
    for question_id in play["question_ids"]:
        await service.answer_question(db, _actor("u1"), play_id, question_id, ["A"])
    result = await service.finish_play(db, _actor("u1"), play_id)
    assert result["stars"] == 3
    assert result["unlocked_next"] is True

    # 幂等：再结算返回同样结果
    again = await service.finish_play(db, _actor("u1"), play_id)
    assert again["stars"] == 3

    # 第 2 关现在可开局
    play2 = await service.start_play(db, _actor("u1"), level=2)
    assert play2["level"] == 2


@pytest.mark.asyncio
async def test_finish_two_stars(db):
    await _seed_two_levels(db)
    play = await service.start_play(db, _actor("u1"), level=1)
    play_id = play["play_id"]
    ids = play["question_ids"]
    for index, question_id in enumerate(ids):
        await service.answer_question(db, _actor("u1"), play_id, question_id, ["A" if index < 8 else "B"])
    result = await service.finish_play(db, _actor("u1"), play_id)
    assert result["stars"] == 2
    assert result["unlocked_next"] is False


@pytest.mark.asyncio
async def test_finish_requires_all_answers(db):
    await _seed_two_levels(db)
    play = await service.start_play(db, _actor("u1"), level=1)
    with pytest.raises(HTTPException) as exc:
        await service.finish_play(db, _actor("u1"), play["play_id"])
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_battery_depleted_fails_play(db):
    await _seed_two_levels(db)
    play = await service.start_play(db, _actor("u1"), level=1)
    play_id = play["play_id"]
    # 连错 10 题 → 电量归零 failed
    for question_id in play["question_ids"]:
        result = await service.answer_question(db, _actor("u1"), play_id, question_id, ["B"])
    assert result["finished"] is True
    settled = await service.finish_play(db, _actor("u1"), play_id)
    assert settled["stars"] == 0


@pytest.mark.asyncio
async def test_overview_and_leaderboard(db):
    await _seed_two_levels(db)
    # 排行榜展示用最小用户表
    await db.execute(text("INSERT INTO users (id, username, name) VALUES ('u1', 'u1', '甲'), ('u2', 'u2', '乙')"))
    await db.commit()
    # u1 第 1 关 3 星，u2 第 1 关 2 星
    for user_id, wrong_after in (("u1", 10), ("u2", 8)):
        play = await service.start_play(db, _actor(user_id), level=1)
        for index, question_id in enumerate(play["question_ids"]):
            await service.answer_question(db, _actor(user_id), play["play_id"], question_id,
                                          ["A" if index < wrong_after else "B"])
        await service.finish_play(db, _actor(user_id), play["play_id"])

    overview = await service.get_overview(db, _actor("u1"))
    assert overview["total_stars"] == 3
    assert overview["levels"][0]["stars"] == 3
    assert overview["levels"][1]["unlocked"] is True
    assert overview["rank"] == 1

    board = await service.get_leaderboard(db, _actor("u2"))
    assert board["items"][0]["name"]  # 有名字占位
    assert board["my_rank"] == 2
    assert board["items"][0]["total_score"] > board["items"][1]["total_score"]


@pytest.mark.asyncio
async def test_level_questions_hides_answers(db):
    await _seed_two_levels(db)
    result = await service.list_level_questions(db, _actor("u1"), level=1)
    assert len(result["questions"]) == 10
    assert "correct_keys" not in result["questions"][0]
