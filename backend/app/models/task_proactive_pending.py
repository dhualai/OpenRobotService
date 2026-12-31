"""一张工单至多一条未完成的讨论记录，不复制评论正文。"""
import logging

from sqlalchemy import BigInteger, Column, ForeignKey, Integer, JSON, inspect
from sqlalchemy.exc import SQLAlchemyError

from app.models.base import Base


class TaskProactivePending(Base):
    __tablename__ = "task_proactive_pending"

    task_id = Column(BigInteger, ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    # 同一 ID 只保留最后一次变更，旧记录为纯 ID 数组。
    comment_ids = Column(JSON, nullable=False)
    ready_at = Column(BigInteger, nullable=False, index=True)
    failures = Column(Integer, nullable=False, default=0)


def create_service_tables(engine, tables=None):
    """必需表的建表错误仍阻止启动。主动介入降级时允许人工评论继续服务。"""
    optional = TaskProactivePending.__table__
    required = Base.metadata.tables.values() if tables is None else tables
    Base.metadata.create_all(bind=engine, tables=[t for t in required if t is not optional])
    try:
        optional.create(bind=engine, checkfirst=True)
        actual = {col["name"] for col in inspect(engine).get_columns(optional.name)}
        missing = set(optional.columns.keys()) - actual
        if missing:
            logging.getLogger(__name__).error("主动回复待办缺列 %s，人工评论启用降级记录", sorted(missing))
    except SQLAlchemyError:
        logging.getLogger(__name__).exception("主动回复待办表不可用，人工评论启用降级记录")
