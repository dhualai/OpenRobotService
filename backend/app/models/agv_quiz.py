"""AGV 行业 100 题闯关小游戏 — 题库与单局战绩。

- agv_quiz_questions：10 关 × 10 题的题库，payload 结构与 LearningQuestion 同构
  （stem/options/correct_keys/explanation/question_type），便于将来双向迁移。
- agv_quiz_plays：单局记录，关卡进度/星级从 plays 聚合（每关取最高 stars/score）。
"""
from uuid import uuid4

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, JSON, String, UniqueConstraint

from app.models.base import Base


def new_id():
    return uuid4().hex


class AgvQuizQuestion(Base):
    __tablename__ = "agv_quiz_questions"
    __table_args__ = (
        UniqueConstraint("level", "seq", name="uq_agv_quiz_question_level_seq"),
        Index("ix_agv_quiz_questions_level_enabled", "level", "enabled"),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    level = Column(Integer, nullable=False)          # 关卡 1..10
    seq = Column(Integer, nullable=False)            # 关内题号 1..10
    payload = Column(JSON, nullable=False)           # {stem, options:[{key,text}], correct_keys, explanation, question_type}
    enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class AgvQuizPlay(Base):
    """单局记录——answers 存逐题明细，用于结算与防重复作答。"""

    __tablename__ = "agv_quiz_plays"
    __table_args__ = (
        Index("ix_agv_quiz_plays_user_level", "user_id", "level"),
    )

    id = Column(String(32), primary_key=True, default=new_id)
    user_id = Column(String(64), nullable=False, index=True)
    level = Column(Integer, nullable=False)
    # playing / finished / failed（failed = 电量归零提前终止）
    status = Column(String(16), nullable=False, default="playing", index=True)
    score = Column(Integer, nullable=False, default=0)
    combo_max = Column(Integer, nullable=False, default=0)
    correct_count = Column(Integer, nullable=False, default=0)
    stars = Column(Integer, nullable=False, default=0)      # 0..3，结算后写入
    battery_left = Column(Integer, nullable=False, default=10)
    answers = Column(JSON, nullable=False, default=list)    # [{question_id, is_correct, combo, gained}]
    started_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class AgvQuizPvzPlay(Base):
    """阳光保卫战（植物大战僵尸玩法）单局记录。

    随机抽题循环答，答对得阳光（累计入 sun_total，含已花费部分），
    僵尸攻防在前端进行；植物全灭时前端提交击杀数结算，
    最终得分 = 累计阳光 + 击杀僵尸 × 100。
    """

    __tablename__ = "agv_quiz_pvz_plays"

    id = Column(String(32), primary_key=True, default=new_id)
    user_id = Column(String(64), nullable=False, index=True)
    # playing / finished
    status = Column(String(16), nullable=False, default="playing", index=True)
    sun_total = Column(Integer, nullable=False, default=0)      # 累计获得阳光（含已花费）
    zombies_killed = Column(Integer, nullable=False, default=0)
    correct_count = Column(Integer, nullable=False, default=0)
    total_count = Column(Integer, nullable=False, default=0)
    combo = Column(Integer, nullable=False, default=0)         # 当前连击数
    combo_max = Column(Integer, nullable=False, default=0)
    score = Column(Integer, nullable=False, default=0)         # 结算后写入
    started_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
