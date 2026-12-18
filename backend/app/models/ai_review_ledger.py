"""AI 检视台账（后台「系统工具 → AI 检视台账」）。

数据由 `.github/ai-review/scripts/ledger.py` 生成并推送（ingest），
后台页面点击 ✅/❌ 判定时先回写 PR 评论行尾标记，再把结果落入本表。
"""
from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Index, Integer, String, Text,
    UniqueConstraint,
)

from app.models.base import Base


class AiReviewLedgerPR(Base):
    __tablename__ = "ai_review_ledger_prs"

    pr_number = Column(Integer, primary_key=True, comment="PR 编号")
    repo = Column(String(100), nullable=False, default="dhualai/OpenRobotService")
    title = Column(String(255), nullable=False, default="")
    author = Column(String(64), nullable=False, default="")
    url = Column(String(500), nullable=False, default="")
    state = Column(String(16), nullable=False, default="OPEN")
    head_branch = Column(String(255), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, comment="PR 创建时间（UTC naive）")
    merged_at = Column(DateTime, nullable=True, comment="合并时间（UTC naive）")
    week_start = Column(String(10), nullable=False, index=True,
                        comment="归属自然周（UTC+8 周一 YYYY-MM-DD）")
    runs = Column(Integer, nullable=False, default=0)
    sentinel = Column(Integer, nullable=False, default=0)
    quick_triggered = Column(Boolean, nullable=False, default=False)
    deep_review = Column(Boolean, nullable=False, default=False)
    review_layer = Column(String(8), nullable=True, comment="解析所用评论层：deep/quick")
    comment_id = Column(BigInteger, nullable=True)
    comment_url = Column(String(500), nullable=True)
    report_sha = Column(String(64), nullable=True)
    ingested_at = Column(DateTime, nullable=False, comment="最近入库时间（UTC naive）")


class AiReviewLedgerItem(Base):
    __tablename__ = "ai_review_ledger_items"

    id = Column(Integer, primary_key=True, autoincrement=True)
    pr_number = Column(Integer, nullable=False)
    item_key = Column(String(64), nullable=False, comment="level|location|desc 指纹")
    item_index = Column(Integer, nullable=False, default=1,
                        comment="该评论内 1 基条目序号（与 verdict.py --item 对齐）")
    level = Column(String(8), nullable=False, comment="快筛 / AI")
    location = Column(String(500), nullable=False, comment="原始路径定位（可含 :line）")
    line = Column(Integer, nullable=True)
    desc = Column(Text, nullable=False)
    comment_id = Column(BigInteger, nullable=True)
    comment_url = Column(String(500), nullable=True)
    verdict = Column(String(8), nullable=True, comment="adopt / reject / NULL=待判定")
    verdict_source = Column(String(16), nullable=True, comment="comment / page")
    verdict_by = Column(String(64), nullable=True)
    verdict_at = Column(DateTime, nullable=True)
    verdict_reason = Column(String(500), nullable=True)
    updated_at = Column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("pr_number", "item_key", name="uq_ai_review_item_pr_key"),
        Index("ix_ai_review_items_pr_number", "pr_number"),
    )
