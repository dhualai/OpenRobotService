"""AI 回答反馈（1203 v1）：服务号「我要摇人」回答后的「不满意」反馈。

v1 只收集反馈（原因 + 文字 + 可选截图），不提供用户侧补充答案入口；
`supplement_question_id` / `reward_cents` 为后续「补充答案 → 审核 → 现金奖励」预留。
"""
from uuid import uuid4

from sqlalchemy import Column, DateTime, Integer, String, Text, func, text

from app.models.base import Base


class AiAnswerFeedback(Base):
    __tablename__ = "ai_answer_feedbacks"

    id = Column(String(36), primary_key=True, default=lambda: uuid4().hex,
                comment="反馈ID")
    conversation_id = Column(Integer, nullable=True, index=True, comment="关联会话ID")
    message_id = Column(Integer, nullable=True, index=True, comment="关联 AI 回答消息ID（messages.id）")
    session_id = Column(String(64), nullable=True, index=True, comment="AI session_id（排查溯源用）")
    user_id = Column(String(64), nullable=False, index=True, comment="提交人 users.id")
    username = Column(String(100), nullable=True, comment="提交人 username")
    user_name = Column(String(100), nullable=True, comment="提交人显示名快照")
    question = Column(Text, nullable=True, comment="用户问题快照")
    answer_excerpt = Column(Text, nullable=True, comment="AI 回答快照（截断）")
    sources = Column(Text, nullable=True, comment="本轮检索来源摘要 JSON")
    reason = Column(String(24), nullable=False,
                    comment="unsolved/wrong/incomplete/other；点👍/👎 即时反应占位为 like/dislike")
    # 1204：回答下方 👍/👎 的态度复用本表记录——reason='like'/'dislike' 为纯反应占位行
    # （status='reaction'），点踩后再提交详细反馈时合并为正式 reason。不新增列，
    # 避免生产发布因 schema check 缺列被拦。
    content = Column(Text, nullable=True, comment="用户描述")
    images = Column(Text, nullable=True, comment="截图 URL 列表 JSON，≤3 张")
    # 反馈时可附带的「前几轮对话」快照（[{role,content}]，JSON）——
    # 只带当前这条回答之前的内容，供工作台判断上下文；老数据为空
    dialog_context = Column(Text, nullable=True, comment="前几轮对话快照 JSON")
    status = Column(String(24), nullable=False, default="pending",
                    server_default=text("'pending'"), index=True,
                    comment="pending/accepted/rejected")
    supplement_question_id = Column(String(64), nullable=True,
                                    comment="预留：采纳为知识补充后的知识点ID")
    reward_cents = Column(Integer, nullable=False, default=0, server_default=text("0"),
                          comment="预留：后续补充答案奖励（分）")
    reviewer_id = Column(String(64), nullable=True, comment="处理人 users.id")
    review_comment = Column(String(512), nullable=True, comment="处理备注")
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    reviewed_at = Column(DateTime, nullable=True)
