"""记录已发布的 TaskAgent 回复由哪个入口触发。"""

from sqlalchemy import BigInteger, Column, ForeignKey, String

from app.models.base import Base


class TaskAgentReplyOrigin(Base):
    __tablename__ = "task_agent_reply_origins"

    comment_id = Column(
        BigInteger, ForeignKey("task_comments.id", ondelete="CASCADE"), primary_key=True,
    )
    trigger = Column(String(24), nullable=False)
