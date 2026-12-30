"""一张工单至多一条未完成的讨论记录，不复制评论正文。"""
from sqlalchemy import BigInteger, Column, ForeignKey, Integer, JSON

from app.models.base import Base


class TaskProactivePending(Base):
    __tablename__ = "task_proactive_pending"

    task_id = Column(BigInteger, ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    comment_ids = Column(JSON, nullable=False)
    ready_at = Column(BigInteger, nullable=False, index=True)
    failures = Column(Integer, nullable=False, default=0)
