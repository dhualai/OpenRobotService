"""知识补充（ORS-1159）：待补充知识点 + 多人答案草稿。

数据链：
  dar_weekly supplement 步骤把漏斗「未覆盖」段的用户提问归纳成通用知识点
  → 工作台「知识补充」审核台人工过一遍 → 推送本表（upsert，id=标题 hash 跨周稳定）
  → 服务号「知识库 → 待补充」：部门多人提交答案草稿（互相可见）
  → AI 汇总成标准答案（is_merged 草稿）→ 提交审核 → 审核人通过
  → 写 kb/team/kb_supplement/{标题}.md（H1 + 正文）→ 下次周入库生效。

状态机（1126 起改提单制）：
  open（待补充）→ ticketed（已提补充工单，等接单人写）→ reviewing（提交审核）
  → approved（通过入库）/ rejected（驳回，回 ticketed）
  旧共创态 drafting / merged 仅存历史数据，不再流转。
"""
from sqlalchemy import (BigInteger, Boolean, Column, DateTime, Integer, String, Text,
                        UniqueConstraint, func, text)

from app.models.base import Base


class KbSupplementQuestion(Base):
    __tablename__ = "kb_supplement_questions"

    id = Column(String(64), primary_key=True, comment="知识点ID（标题 hash，跨周稳定）")
    week_date = Column(String(8), nullable=False, index=True, comment="最近一次推送批次的周日期")
    env = Column(String(16), nullable=False, default="prod", comment="数据环境 prod/test")
    title = Column(String(255), nullable=False, comment="通用问题标题（未来入库 H1/检索入口）")
    description = Column(Text, nullable=True, comment="知识点要回答什么（现象/条件/影响）")
    qtype = Column(String(32), nullable=False, default="其他", comment="故障处置/操作指引/…")
    hit_count = Column(Integer, nullable=False, default=0, comment="累计出现次数（推送批次累加）")
    status = Column(String(24), nullable=False, default="open", index=True,
                    comment="open/ticketed/reviewing/approved/rejected（drafting/merged 为共创遗留）；"
                            "用户自助投稿用 submitted")
    # 用户自助补充（ORS-1332）：与「缺口知识点」共用同一张表/审核/入库/奖励链路，
    # 用 source 区分，避免再造一套审核系统。
    source = Column(String(16), nullable=False, default="gap", server_default=text("'gap'"),
                    index=True, comment="gap=漏斗缺口知识点；user=用户自助投稿")
    submitter_id = Column(String(64), nullable=True, index=True,
                          comment="投稿人 users.id（source=user 时必填）")
    submitter_name = Column(String(128), nullable=True, comment="投稿人显示名快照")
    feedback_id = Column(String(36), nullable=True,
                         comment="来源回答反馈 ai_answer_feedbacks.id（可选）")
    usp_version = Column(String(32), nullable=True, comment="关联 USP 版本号（选填，仅 USP 相关投稿）")
    similar_hits = Column(Text, nullable=True,
                          comment="提交时相似知识检索结果 JSON（审核参考/防重复）")
    duplicate_ack = Column(Boolean, nullable=False, default=False, server_default=text("0"),
                           comment="用户是否已勾选「已知有相似知识，仍要补充」")
    # 提单制（ORS-1212 后续）：一条知识点同一时间最多挂一张补充工单
    ticket_id = Column(BigInteger, nullable=True, index=True, comment="关联补充工单 tasks.id")
    ticket_no = Column(Integer, nullable=True, comment="补充工单专属号（展示为「知识补充 #n」）")
    assignee_id = Column(String(64), nullable=True, comment="接单人 users.id（快照）")
    assignee_name = Column(String(128), nullable=True, comment="接单人显示名（快照）")
    review_comment = Column(String(512), nullable=True,
                            comment="最近一次审核意见（驳回原因，接单人在工单里可见）")
    # 接单人退回（return）记录：管理员在待补充详情页可见（此前原因只写服务端日志、没落库）
    return_reason = Column(String(512), nullable=True, comment="最近一次接单人退回原因")
    returned_by = Column(String(128), nullable=True, comment="最近一次退回人显示名（快照）")
    returned_at = Column(DateTime, nullable=True, comment="最近一次退回时间")
    # 奖励机制：提单时选定，审核通过后按此金额发奖励给接单人（单位：分）
    reward_cents = Column(
        Integer, nullable=False, default=0,
        # server_default 进 DDL（DEFAULT 0）：schema_sync 才会判 AUTOMATIC 自动补列；
        # 只写 default= 是 Python 侧默认值，生产部署的结构门禁会判 MANUAL 直接中止。
        server_default=text("0"),
        comment="补充奖励（分），0=无奖励",
    )
    pushed_at = Column(DateTime, nullable=True, comment="首次推送时间")
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    __table_args__ = (
        UniqueConstraint("id", name="uq_kb_supplement_question_id"),
    )


class KbSupplementDraft(Base):
    __tablename__ = "kb_supplement_drafts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    question_id = Column(String(64), nullable=False, index=True, comment="知识点ID")
    author_id = Column(String(64), nullable=False, index=True, comment="作者 users.id")
    author_name = Column(String(128), nullable=True, comment="作者显示名（快照）")
    content_md = Column(Text, nullable=False, default="", comment="答案草稿 markdown")
    media = Column(Text, nullable=True, comment="图片引用 JSON（[{path, url}]）")
    is_merged = Column(Boolean, nullable=False, default=False,
                       comment="AI 汇总稿（一个知识点最多一条，重新汇总覆盖）")
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(),
                        nullable=False)

    __table_args__ = (
        # 每人每个知识点只有一条草稿（重复提交覆盖）；汇总稿用 author_id='__ai__'
        UniqueConstraint("question_id", "author_id", name="uq_kb_supp_draft_author"),
    )
