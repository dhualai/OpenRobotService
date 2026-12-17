"""人工审核已发布的 U 老师回复。"""

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, String

from app.models.base import Base


class TaskAgentReview(Base):
    __tablename__ = "task_agent_reviews"

    comment_id = Column(
        BigInteger, ForeignKey("task_comments.id", ondelete="CASCADE"), primary_key=True,
    )
    outcome = Column(String(24), nullable=False)
    evidence = Column(String(1000), nullable=False)
    reviewer_id = Column(String(64), nullable=False)
    reviewed_at = Column(DateTime, nullable=False)
