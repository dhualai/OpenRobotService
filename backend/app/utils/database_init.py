from app.core.db import engine
from app.models.base import Base
import logging

logger = logging.getLogger("FQA")

def init_fqa_db():
    try:
        from app.modules.call.models.conversation import Conversation
        from app.modules.call.models.message import Message
        from app.modules.admin.resource_manager.models.resource import Resource
        from app.modules.admin.resource_manager.models.resource_folder import ResourceFolder
        from app.models.task import Task, TaskComment
        
        Base.metadata.create_all(bind=engine)
        
        logger.info("FQA数据库表初始化完成")
        return True
    except Exception as e:
        logger.error(f"FQA数据库表初始化失败: {str(e)}")
        return False

if __name__ == "__main__":
    init_fqa_db()
