from pydantic import BaseModel, Field, field_serializer
from typing import List, Dict, Optional, Any, Union
from datetime import datetime

from app.modules.tasks.models.ticket import TicketStatus, TicketPriority, TicketType
from app.models.task import RelationType
from app.modules.tasks.schemas.archive_report import ArchiveReportResponse

# 附件可以是字符串（本平台手动上传流程存的是 object_path 字符串），
# 也可以是字典（外部任务源/微信会话写入的 {path, size, filename} 结构）。
# 二者在 tasks/task_comments.attachments(JSON) 列中并存，故统一用联合类型承接。
AttachmentItem = Union[str, Dict[str, Any]]


class TicketBase(BaseModel):
    title: str = Field(..., description="工单标题")
    description: str = Field(..., description="工单描述")
    ticket_type: TicketType = Field(default=TicketType.PROBLEM, description="工单类型")
    priority: TicketPriority = Field(default=TicketPriority.MEDIUM, description="工单优先级")
    customer: Optional[str] = Field(None, description="客户信息")
    team: Optional[str] = Field(None, description="所属团队")
    project_name: Optional[str] = Field(None, description="项目名称")
    project_id: Optional[str] = Field(None, description="项目ID")
    related_resource_id: Optional[int] = Field(None, description="关联资源ID")
    tags: Optional[List[str]] = Field(None, description="标签列表")
    metadata_info: Optional[Dict[str, Any]] = Field(None, description="扩展元数据")
    attachments: Optional[List[AttachmentItem]] = Field(None, description="附件列表")
    deadline_at: Optional[datetime] = Field(None, description="截止时间")
    # ── 业务专属时间（强类型，从 metadata_info 提升） ──
    expected_delivery_date: Optional[datetime] = Field(None, description="需求单：期望交付日期")
    planned_release_at: Optional[datetime] = Field(None, description="版本单：计划发布时间")


class TicketCreate(TicketBase):
    assigned_to: Optional[str] = Field(None, description="处理者ID")
    on_behalf_of: Optional[str] = Field(
        None,
        description="代他人提单：被代理人 users.id 或 username（留空=普通自提单）。"
                    "被代理人须为注册在职用户，后端二次校验；关系建立为 pending，"
                    "确认跟随后获协办权。",
    )
    # ── 协商节点初始化：前端可显式指定初始 step ──
    # 留空时后端自动按 ticket_type 取 TaskStep 模板的第一个节点
    curr_step_id: Optional[int] = Field(None, description="初始协商节点ID（不传则后端按 ticket_type 自动取第一个节点）")
    curr_step_endtime: Optional[datetime] = Field(None, description="初始协商节点截止时间（naive UTC，不传则兜底 deadline_at 或 +7 天）")


class TicketUpdate(BaseModel):
    title: Optional[str] = Field(None, description="工单标题")
    description: Optional[str] = Field(None, description="工单描述")
    status: Optional[TicketStatus] = Field(None, description="工单状态")
    priority: Optional[TicketPriority] = Field(None, description="工单优先级")
    ticket_type: Optional[TicketType] = Field(None, description="工单类型")
    assigned_to: Optional[str] = Field(None, description="处理者ID")
    customer: Optional[str] = Field(None, description="客户信息")
    team: Optional[str] = Field(None, description="所属团队")
    project_name: Optional[str] = Field(None, description="项目名称")
    project_id: Optional[str] = Field(None, description="项目ID")
    related_resource_id: Optional[int] = Field(None, description="关联资源ID")
    tags: Optional[List[str]] = Field(None, description="标签列表")
    metadata_info: Optional[Dict[str, Any]] = Field(None, description="扩展元数据")
    attachments: Optional[List[AttachmentItem]] = Field(None, description="附件列表")
    resolved_at: Optional[datetime] = Field(None, description="解决时间")
    deadline_at: Optional[datetime] = Field(None, description="截止时间")
    curr_step_endtime: Optional[datetime] = Field(None, description="当前阶段截止时间（更新时同步 deadline_at，对用户不可见）")
    # 用于操作日志识别，不入库
    operation_type: Optional[str] = Field(None, description="操作类型：escalate/return/reassign/update")
    reassign_kind: Optional[str] = Field(
        None,
        description="转派类型：misassign=派错了 / stage=阶段转派 / other=其它。仅 misassign 进入派单学习",
    )
    reassign_reason: Optional[str] = Field(None, description="转派原因（选填；有则落日志，并再写一条评论给人看）")


class TicketCommentBase(BaseModel):
    content: str = Field(..., description="评论内容")
    is_public: bool = Field(default=True, description="是否公开")
    attachments: Optional[List[AttachmentItem]] = Field(None, description="附件列表")
    reply_to: Optional[int] = Field(None, description="引用的评论ID（消息引用/回复）")


class TicketCommentCreate(TicketCommentBase):
    pass


class TicketCommentUpdate(BaseModel):
    content: Optional[str] = Field(None, description="评论内容")
    is_public: Optional[bool] = Field(None, description="是否公开")
    attachments: Optional[List[AttachmentItem]] = Field(None, description="附件列表")


class QuotedComment(BaseModel):
    id: int
    content: str
    created_by_name: Optional[str] = None


class TicketCommentResponse(TicketCommentBase):
    id: int
    ticket_id: int
    created_by: str
    created_by_name: Optional[str] = None
    created_by_avatar_resource_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    quoted: Optional[QuotedComment] = Field(None, description="被引用评论的简要信息")

    class Config:
        from_attributes = True


class RedispatchCandidate(BaseModel):
    """R2 重派弹窗候选（精排 Top10 快照）"""
    rank: int = Field(..., description="按权重顺序的排名")
    engineer_id: str = Field(..., description="工程师 users.id")
    name: str = Field(..., description="工程师姓名")
    department: Optional[str] = Field(None, description="部门")
    job_level: Optional[int] = Field(None, description="职级")
    modules: Optional[List[str]] = Field(None, description="责任模块")
    duty: Optional[str] = Field(None, description="职责一句话")
    # 画像缺失英文字段（department/job_level），供前端权威判定"待补充画像"
    missing: Optional[List[str]] = Field(None, description="缺失画像字段（全空数组=画像完整）")
    scores: Optional[Dict[str, float]] = Field(None, description="各维度分 {llm,semantic,history,total}")
    tags: Optional[List[str]] = Field(None, description="标记如 项目对接人/上次倾向")


class RedispatchProfile(BaseModel):
    """被派人画像 + 完整性"""
    dept: Optional[str] = None
    job_level: Optional[int] = None
    modules: Optional[List[str]] = None
    duty: Optional[str] = None
    missing: Optional[List[str]] = Field(None, description="缺失画像字段（缺则为空数组）")


class RedispatchResult(BaseModel):
    """R3 派单结果信息（结果卡片/提醒数据源）"""
    assigned_id: str = Field(..., description="实际接单人 users.id")
    assigned_name: Optional[str] = Field(None, description="实际接单人姓名")
    preferred_id: Optional[str] = Field(None, description="意向处理人 users.id（首次派单可为 None）")
    preferred_name: Optional[str] = Field(None, description="意向处理人姓名")
    confidence: Optional[float] = Field(None, description="置信度（拼音命中略降 0.85）")
    decision_type: Optional[str] = Field(None, description="auto/recommend/fallback")
    reasoning: Optional[str] = Field(None, description="派单理由")
    profile: Optional[RedispatchProfile] = Field(None, description="被派人画像+缺失字段（R4 补画像用）")
    matched_pref: Optional[bool] = Field(None, description="是否派到意向人")
    name_collision: Optional[bool] = Field(None, description="是否同名命中（同名提醒）")
    pinyin_match: Optional[bool] = Field(None, description="是否拼音近似名命中（近似名提醒）")
    tip_detail: Optional[str] = Field(None, description="派单说明（列表/气泡/详情同一出口：未派到倾向人为详情模板；Step0 为短句）")


class TicketRedispatch(BaseModel):
    """详情接口 redispatch 子对象（最新一轮派单完整评估）"""
    dispatch_round: int = Field(..., description="派单轮次")
    # 最近一次「人工转派」的原因（operation_log.detail.reason）。与 result.reasoning 一起，
    # 在详情页「派单原因」那一块并排展示；后端已按角色过滤（非接单人/提单人/管理员为 None）。
    # ⚠️ 字段必须在这里声明 —— 这是个类型化响应模型，没声明的键会被 Pydantic 丢掉。
    reassign_reason: Optional[str] = Field(None, description="最近一次人工转派的原因")
    candidates: Optional[List[RedispatchCandidate]] = Field(None, description="R2 本轮精排 Top10 快照")
    result: Optional[RedispatchResult] = Field(None, description="R3 本轮派单结果信息")


class TicketParticipantItem(BaseModel):
    """列表卡片「评论区参与人」头像堆叠元素（见 participant_service）。

    - ``comment_count`` / ``last_comment_at``：供前端排序展示（评论数降序 → 评论时间降序），
      排序已在后端完成，前端按数组顺序渲染即可。
    - ``has_unread``：当前登录用户是否**未读**该参与者发的评论 → 头像右上角红点。
    """
    username: str
    name: Optional[str] = None
    avatar_resource_id: Optional[int] = None
    comment_count: int = 0
    last_comment_at: Optional[str] = None
    has_unread: bool = False


class TicketResponse(TicketBase):
    @field_serializer("archived_by")
    def private_reviewer(self, value):
        return None

    id: int
    status: TicketStatus
    redispatch: Optional[TicketRedispatch] = Field(None, description="最新一轮派单评估（无记录为 None）")
    # 临时：详情页「重新指派」选人置顶用；无对接人则为 None
    project_contact_person_id: Optional[str] = Field(None, description="所属项目对接人 users.id")
    project_contact_person_name: Optional[str] = Field(None, description="所属项目对接人姓名")
    created_by: str
    created_by_name: Optional[str] = None
    assigned_to: Optional[str]
    assigned_to_name: Optional[str] = None
    reporter_name: Optional[str] = None
    assignee_name: Optional[str] = None
    customer: Optional[str]
    customer_name: Optional[str] = None
    team: Optional[str]
    project_name: Optional[str]
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime]
    closed_at: Optional[datetime]
    deadline_at: Optional[datetime]
    archived_by: Optional[str] = Field(None, description="归档审核人 users.id")
    archived_at: Optional[datetime] = Field(None, description="归档完成时间")
    # --- 协商阶段（工单阶段性处理：当前节点 + 节点结束时间 + 回合）---
    curr_step_id: Optional[int] = Field(None, description="当前协商节点ID")
    curr_step_name: Optional[str] = Field(None, description="当前协商节点名称")
    curr_step_endtime: Optional[datetime] = Field(None, description="当前协商节点结束时间（naive UTC）")
    step_last_updated_by: Optional[str] = Field(None, description="最近一次改step的操作人侧标识：assigned/creator")
    step_last_updated_at: Optional[datetime] = Field(None, description="最近一次step更新时间")
    step_negotiation_round: int = Field(0, description="协商回合数：对手回应一次+1")
    step_phase_round: int = Field(0, description="阶段回合数：complete-step推进+1，初始0=第一轮；0时协商节点不受sequence下限限制")
    curr_step_agreed: bool = Field(False, description="当前协商节点是否已协商一致：确认同意后 True；进入新节点或协商后重置为 False")
    escalate_count: int = Field(0, description="升级上报次数：>0 表示已升级，协商回合重置为1且不再受限")
    step_neg_max_rounds: int = Field(3, description="该工单适用的协商回合上限（全局默认或工单专属）")
    reply_count: int
    view_count: int
    comments: Optional[List[TicketCommentResponse]] = []
    # 详情页「相关参与人」/评论区参与人：由 GET /tasks/{id} 的 participants_service 回填。
    # 之前只在列表响应里声明，详情接口 setattr 后被 Pydantic 丢弃 → 前端显示「—」。
    participants: List[TicketParticipantItem] = Field(
        default_factory=list,
        description="评论区参与讨论人员（详情页「相关参与人」用）",
    )
    current_archive_report: Optional["ArchiveReportResponse"] = Field(None, description="当前最新一版归档报告（无则为 None）")
    # --- 业务角色参与人：手动分配的角色 → 用户映射（非评论触发的 TaskParticipant）---
    participant_roles: Optional[Dict[str, List[str]]] = Field(
        None,
        description="角色参与人：{ '产品经理': ['alice'], '开发': ['bob','carol'], '测试': [], '关注': ['dave'] }。"
                    "服务端全量返回，前端编辑后 PUT 回来全量 replace。",
    )

    class Config:
        from_attributes = True


class TicketListItemResponse(TicketBase):
    review_pending_mine: bool = Field(False, description="当前用户本轮尚需打分")
    id: int
    status: TicketStatus
    created_by: str
    created_by_name: Optional[str] = None
    assigned_to: Optional[str]
    assigned_to_name: Optional[str] = None
    customer: Optional[str]
    customer_name: Optional[str] = None
    team: Optional[str]
    project_name: Optional[str]
    created_at: datetime
    updated_at: datetime
    resolved_at: Optional[datetime]
    closed_at: Optional[datetime]
    deadline_at: Optional[datetime]
    curr_step_id: Optional[int] = Field(None, description="当前协商节点ID")
    curr_step_name: Optional[str] = Field(None, description="当前协商节点名称")
    curr_step_endtime: Optional[datetime] = Field(None, description="当前协商节点结束时间（naive UTC）")
    step_last_updated_by: Optional[str] = Field(None, description="最近一次改step的操作人侧标识：assigned/creator")
    curr_step_agreed: bool = Field(False, description="当前协商节点是否已协商一致")
    reply_count: int
    view_count: int
    redispatch_tip: Optional[str] = Field(None, description="派单结果提醒一句话摘要（无提醒为 None，见 §3.6）")
    is_followed: bool = Field(False, description="当前登录用户是否已关注该工单（卡片星标）")
    participants: List[TicketParticipantItem] = Field(
        default_factory=list,
        description="评论区参与讨论人员（头像堆叠用，已按评论数→评论时间降序，见 participant_service）",
    )

    # --- 代他人提单关系（见 docs/PRODUCT/代他人提单（代理提单）功能设计方案.md）---
    # 脱敏：非参与人不下发这些字段（由 TicketService 侧裁剪为空），
    # 避免通过列表接口探测「谁代谁提单」。
    proxy_relation_status: Optional[str] = Field(
        None, description="代理关系状态：pending / acknowledged / declined（无关系为 None）"
    )
    proxy_agent_name: Optional[str] = Field(None, description="代理人姓名（仅参与人可见）")
    proxy_principal_name: Optional[str] = Field(None, description="被代理人姓名（仅参与人可见）")
    is_proxy_agent: bool = Field(False, description="当前登录用户是否为该单代理人")
    is_principal: bool = Field(False, description="当前登录用户是否为该单被代理人")
    is_proxy_assignee: bool = Field(
        False,
        description="当前登录用户是否为该代理单的接单人（接单人视角展示「谁代谁提单」）",
    )

    # --- 父子工单 & 前置依赖关系（见 docs/PRODUCT/工单关系模型设计.md）---
    parent_id: Optional[int] = Field(
        None, description="父工单ID（subtask 关系中 source=父）"
    )
    predecessor_ids: List[int] = Field(
        default_factory=list, description="前置依赖工单ID列表（predecessor 关系）"
    )
    child_count: int = Field(0, description="子工单总数（所有状态）")
    child_done: int = Field(0, description="子工单中已解决/已关闭的数量")

    class Config:
        from_attributes = True


class TicketListResponse(BaseModel):
    items: List[TicketListItemResponse]
    total: int
    page: int
    size: int
    pages: int
    related_tickets: List["TicketListItemResponse"] = Field(
        default_factory=list, description="关联工单完整数据（with_relations=true 时返回）"
    )


class TicketQueryParams(BaseModel):
    page: int = Field(default=1, ge=1, description="页码")
    size: int = Field(default=10, ge=1, le=100, description="每页数量")
    id: Optional[int] = Field(None, description="工单ID")
    id_op: Optional[str] = Field(None, description="工单ID过滤操作：equals|gt|gte|lt|lte|ne")
    title: Optional[str] = Field(None, description="工单标题")
    title_op: Optional[str] = Field(None, description="标题过滤操作：equals|contains|notEquals")
    status: Optional[str] = Field(None, description="工单状态，支持多个状态用逗号分隔")
    priority: Optional[TicketPriority] = Field(None, description="工单优先级")
    ticket_type: Optional[TicketType] = Field(None, description="工单类型")
    created_by: Optional[str] = Field(None, description="创建者ID")
    created_by_op: Optional[str] = Field(None, description="创建者过滤操作")
    created_by_name: Optional[str] = Field(None, description="创建者姓名")
    assigned_to: Optional[str] = Field(None, description="处理者ID")
    assigned_to_op: Optional[str] = Field(None, description="处理者过滤操作")
    assigned_to_name: Optional[str] = Field(None, description="处理者姓名")
    customer: Optional[str] = Field(None, description="客户信息")
    customer_op: Optional[str] = Field(None, description="客户过滤操作")
    customer_name: Optional[str] = Field(None, description="客户姓名")
    keyword: Optional[str] = Field(None, description="关键词搜索")
    related_resource_id: Optional[int] = Field(None, description="关联资源ID")
    related_resource_id_op: Optional[str] = Field(None, description="关联资源ID过滤操作")
    tag: Optional[str] = Field(None, description="标签过滤")
    project_name: Optional[str] = Field(None, description="项目名称")
    project_name_op: Optional[str] = Field(None, description="项目名称过滤操作")
    project_id: Optional[str] = Field(None, description="项目ID")
    project_id_op: Optional[str] = Field(None, description="项目ID过滤操作")
    source: Optional[str] = Field(None, description="任务来源：manual/zentao/...")
    source_op: Optional[str] = Field(None, description="来源过滤操作")
    deadline_at: Optional[datetime] = Field(None, description="截止时间")
    created_at_start: Optional[datetime] = Field(None, description="创建时间起始")
    created_at_end: Optional[datetime] = Field(None, description="创建时间结束")
    updated_at_start: Optional[datetime] = Field(None, description="更新时间起始")
    updated_at_end: Optional[datetime] = Field(None, description="更新时间结束")
    resolved_at_start: Optional[datetime] = Field(None, description="解决时间起始")
    resolved_at_end: Optional[datetime] = Field(None, description="解决时间结束")
    closed_at_start: Optional[datetime] = Field(None, description="关闭时间起始")
    closed_at_end: Optional[datetime] = Field(None, description="关闭时间结束")
    deadline_at_start: Optional[datetime] = Field(None, description="截止时间起始")
    deadline_at_end: Optional[datetime] = Field(None, description="截止时间结束")
    with_relations: bool = Field(
        False, description="是否同时返回关联工单完整数据（解决父子工单跨页问题）"
    )


class TicketCuibanNotification(BaseModel):
    ticket_id: Optional[int] = Field(None, description="工单ID")
    notify_type: int = Field(..., description="通知类型")
    assigned_to: Optional[str] = Field(None, description="处理者ID")
    to_admin: Optional[bool] = Field(False, description="是否通知管理员")
    # 紧急通道：为 True 时绕过接收人工作时间排程，立即推送（仅管理员可用）
    force: Optional[bool] = Field(False, description="是否强制立即发送（跳过工作时间排程）")
    # 触发次序标识：同一工单同一类型的第 N 次触发（如逾期第 2 天）用不同的 occurrence，
    # 否则会被幂等键合并、只发一次
    occurrence: Optional[str] = Field(None, description="触发次序标识，用于幂等去重（如 day2 / warn24h）")


class TicketCreateNotificationRequest(BaseModel):
    """新建工单通知请求（内部接口，供 AI 派单服务调用）。
    调用方只传 task_id，后端查库组装标题/项目/截止时间/受理人等完整字段后发通知。"""
    task_id: int = Field(..., description="工单ID")


class RobotAlarmNotificationRequest(BaseModel):
    """设备报警提醒请求（对外接口，供内部其他后端服务调用）。

    调用方直接传入报警字段，后端按 template.yaml 模板 10 组装后发送微信模板消息。
    鉴权走 URL ?key=（仿企业微信 webhook），需与后端 ROBOT_ALARM_API_KEY 一致。

    收件人解析：
      - `project_code` 实际是 `project.id`，后端据此查 user_project_roles 拿到项目成员。
      - `users` 列表传入的不是 user.username，而是 user.external_credentials.usp.username；
        后端将 `users` 与项目成员的 usp.username 比对，命中者用其真实 user.username 发通知；
        未命中项目成员的入参会被丢弃。
    """
    project_code: str = Field(..., description="项目 ID（实际是 project.id，非代号；用于查项目成员）")
    robot_type: str = Field(..., description="报警机型")
    robot_id: str = Field(..., description="设备编号")
    content: str = Field(..., description="报警原因")
    level: str = Field(..., description="告警级别")
    start_time: datetime = Field(..., description="告警时间")
    users: List[str] = Field(default=[], description="接收人 user.external_credentials.usp.username 列表；后端会与项目成员比对，未匹配者丢弃")


class TicketFilter(BaseModel):
    field: Optional[str] = Field(None, description="字段名")
    op: Optional[str] = Field(None, description="运算符")
    value: Optional[Any] = Field(None, description="过滤值")
    or_conditions: Optional[List['TicketFilter']] = Field(None, alias='or', description="OR条件列表")
    and_conditions: Optional[List['TicketFilter']] = Field(None, alias='and', description="AND条件列表")

    class Config:
        populate_by_name = True


class TicketSort(BaseModel):
    field: str = Field(..., description="排序字段")
    direction: str = Field(..., description="排序方向：asc 或 desc")


class TicketFilterRequest(BaseModel):
    filters: List[TicketFilter] = Field(default_factory=list, description="过滤条件列表")
    sorts: Optional[List[TicketSort]] = Field(default_factory=list, description="排序条件列表")
    page: int = Field(default=1, ge=1, description="页码")
    size: int = Field(default=10, ge=1, le=100, description="每页数量")
    with_relations: bool = Field(
        False, description="是否同时返回关联工单完整数据（解决父子工单跨页问题）"
    )


class TicketBatchCountRequest(BaseModel):
    """批量计数请求：每组 queries 独立统计 total，一次网络往返返回多组角标数。"""
    queries: List[TicketFilterRequest] = Field(default_factory=list, description="多组过滤查询")


class ProjectMemberResponse(BaseModel):
    """项目成员（用于 @ 提及选择），复用 user_project_roles 表数据。"""
    id: str
    username: str
    name: Optional[str] = None
    role_name: Optional[str] = None


# ---------------------------------------------------------------------------
# 代他人提单（代理提单）—— 见 docs/PRODUCT/代他人提单（代理提单）功能设计方案.md
# ---------------------------------------------------------------------------

class OnBehalfCandidate(BaseModel):
    """代提选人候选项。

    ``group`` 必须显式返回，前端**不靠顺序猜**：
    - ``project``：与工单项目同项目的在职人员
    - ``all``：其他全量在职人员（兜底）
    """
    id: str = Field(..., description="users.id")
    username: str = Field(..., description="username（通知/展示用）")
    name: Optional[str] = Field(None, description="姓名")
    group: str = Field("all", description="分组标记：project | all")


class ProxyRelationResponse(BaseModel):
    """代理关系（返回给前端做横幅/胶囊展示）。"""
    id: int
    task_id: int
    relation_status: str = Field(..., description="pending / acknowledged / declined")
    source: Optional[str] = Field(None, description="manual / ai / admin")
    remark: Optional[str] = Field(None, description="拒绝原因（declined 时）")
    # 当前登录用户视角，避免前端自行拼身份判定
    is_agent: bool = Field(False, description="当前用户是否为代理人")
    is_principal: bool = Field(False, description="当前用户是否为被代理人")
    is_assignee: bool = Field(False, description="当前用户是否为该代理单接单人")
    agent_name: Optional[str] = Field(None, description="代理人姓名（参与人可见）")
    principal_name: Optional[str] = Field(None, description="被代理人姓名（参与人可见）")
    notified_at: Optional[datetime] = None
    acked_at: Optional[datetime] = None
    declined_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ── 工单关联（task_relations）Schema ──

class TaskRelationCreate(BaseModel):
    """创建工单关联请求"""
    target_task_id: int = Field(..., description="目标工单ID")
    relation_type: RelationType = Field(..., description="关系类型")


class TaskRelationBrief(BaseModel):
    """关联工单概要（嵌入 RelationResponse）"""
    id: int
    title: str
    status: TicketStatus
    created_by_name: Optional[str] = None
    assigned_to_name: Optional[str] = None

    class Config:
        from_attributes = True


class ProxyRelationDeclineRequest(BaseModel):
    """被代理人拒绝（与我无关）请求体。"""
    remark: str = Field(..., min_length=1, max_length=500, description="与本单无关的原因（必填）")


# --- 业务角色参与人（手动分配）---

DEFAULT_PARTICIPANT_ROLES = ("产品经理", "开发", "测试", "关注")


class ParticipantRolesUpsertRequest(BaseModel):
    """PUT /tasks/{id}/participants/roles —— 全量 replace。

    客户端发送完整映射，后端按 task_id 先删后插，幂等。
    空数组表示「该角色没有任何人」（会清掉旧记录）。

    ``notify_override``：可选，覆盖参与人通知的「处理措施」文案。
        不传则默认「{操作人} 将你添加为参与人」；评审场景传「有需求待你参与评审」。
    """
    roles: Dict[str, List[str]] = Field(
        ...,
        description="{ '产品经理': ['alice'], '开发': ['bob','carol'], '测试': [], '关注': ['dave'] }",
    )
    notify_override: Optional[str] = Field(
        default=None,
        description="覆盖参与人通知的「处理措施」文案；为空则用默认文案",
    )

    def clean(self) -> Dict[str, List[str]]:
        """规整：去空角色、去重 username、strip 字符串。"""
        out: Dict[str, List[str]] = {}
        for role, users in self.roles.items():
            role_clean = (role or "").strip()
            if not role_clean:
                continue
            dedup = list(dict.fromkeys((u or "").strip() for u in users if (u or "").strip()))
            out[role_clean] = dedup
        return out


class TaskRelationResponse(BaseModel):
    """工单关联响应"""
    id: int
    source_task_id: int
    target_task_id: int
    relation_type: RelationType
    created_by: Optional[str] = None
    created_at: datetime
    # 目标工单概要（前端展示用）
    target: Optional[TaskRelationBrief] = None
    # 反向关联：当当前工单是 target 时（如作为子任务的父工单回链）
    source: Optional[TaskRelationBrief] = None

    class Config:
        from_attributes = True


class BlockedTaskInfo(BaseModel):
    """被阻塞工单信息（状态变更校验失败时返回）"""
    task_id: int
    title: str
    status: str
    reason: str = Field(..., description="阻塞原因：predecessor 或 subtask")
