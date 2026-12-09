# 摇人吧（OpenRobotService）数据库关系模型（ERD）

> 生成方式：以代码中的 **ORM 真实定义**为准（唯一定义点 `backend/app/models/`），并与本地库 `helpdesk_7_16` 实测的 37 张表、14 条物理外键逐一核对。
> 生成日期：2026-09-14 ｜ 库：MySQL 8（字符集 utf8mb4） ｜ 时间字段统一 **naive UTC**

> 增量说明（2026-10-15）：下文37表为2026-09-14实测基线，并非当前ORM总表数。本次贡献榜及讨论新增6张表及归档报告价值点，详见2.7；本机dev已迁移至 `d0e3f6a9b215`，生产及其他环境未执行，不能把ORM定义视为所有环境的已部署结构。

## 0. 数据来源与口径

### 2026-12-08 增量：USP 单表版本管理

当前 ORM 定义为 `backend/app/models/usp_version.py` 的 `UspVersion`，业务只读写 `usp_versions`，一版本一行。

| 列 | 类型 | 约束与含义 |
|---|---|---|
| `version_id` | varchar(100) | 主键；人工维护的规范版本号，可新增、跳号及事务改号；迁移将合法别名按字段归并到规范键，保留旧 Release 键供兼容读取 |
| `members` | json | 非空数组；元素为 `role`、`user_id`、`updated_by`，同一用户可任多角色 |
| `document_ids` | json | 非空数组；按选择顺序保存需求文档 ID |
| `members_configured` | boolean | 非空、默认 false；显式保存或清空人员后禁止回退到旧配置 |
| `updated_by` | varchar(64) | 非空；最后修改该版本的登录用户 ID，缺少 ID 时兼容账号 |

迁移 `d6e9b2c47a10` 接续 `c2f8a7d04193`，按规范版本分组并分别判断文档和人员的真实来源：规范 settings 的文档优先，规范成员或明确清空标记优先；没有对应规范字段时才使用一致的历史别名，冲突则中止。不能让“规范键仅有成员”合成的空文档盖过别名中的真实文档。保留有效角色/用户/每条配置人、文档及清空标记，旧两表原始行不修改。版本级配置人优先取文档来源 settings；只有成员的版本沿用其一条成员的配置人（旧表没有时间，不能据此推断真实修改先后）。已存在的新表记录如与迁移数据冲突则停止，不覆盖。

旧两表保留为部署备份，不再注册为当前 ORM 或作为运行时数据源。“只读”需由部署方落实：发布/降级前停止所有新旧实例及后台写任务、排空在途事务、备份，并限制应用账号对备份表的写权限；脚本不自动停服务或修改数据库授权。停写期间升级至 `d6e9b2c47a10`，自动建表不能替代数据迁移。降级将单表最新状态按规范号重建到两表、逐行核对后删除新表，不复活改号前旧号、重复别名或已清空人员。这里只进行了内存迁移测试，未连接或改动任何真实数据库；旧表清理应在上线核验后另行安排。

迁移重入仅允许补齐未完成的首次导入或对相同数据安全无操作；若新表已出现改号后的新键且旧源键缺失，停止重导，防止用过期备份复活旧版本。正常发布应由 Alembic 修订号记录完成状态，不重复手工调用导入逻辑。

### 历史迁移：USP 两表结构（2026-12-07）

原关系表 `usp_version_members`，历史迁移为 `b7d4f0a91c62`；以下两表描述仅供迁移和回滚参考，不是当前业务 ORM。

| 列 | 类型 | 约束与含义 |
|---|---|---|
| `version_id` | varchar(100) | 联合主键；新配置使用规范化日期版本号，如 `2.11.1`；原 doc-service Release ID 仅兼容读取 |
| `role` | varchar(16) | 联合主键；负责人、产品经理、研发、测试 |
| `user_id` | varchar(64) | 联合主键；逻辑关联 `users.id`，只允许智能规划研究院在职人员 |
| `updated_by` | varchar(64) | 非空；最后保存配置的登录用户 ID（兼容缺少 ID 时记录账号） |

同一用户可担任多个角色，每个角色可配置多人。整版配置在同一事务内替换，非法人员或重复关系不覆盖旧配置；无 doc-service 的物理外键，不涉及工单类型及关联表。

接口统一移除版本号的 `v` / `V` 前缀和各段前导零，校验零基月份及对应年月的有效周数，按规范版本号维护人员和文档。新写入不允许使用 Release ID，旧记录仅保留读取兼容。

旧别名键的人员、文档及人员清空标记可由规范版本读取。规范键中已确认的配置优先；多个旧别名配置冲突时返回 409，不自动合并。首次保存规范版本人员时继承旧文档配置，文档保存不覆盖旧人员；仅在用户保存所选版本时写入规范键，不删除旧行。

日期版本配置表 `usp_version_settings` 由迁移 `c2f8a7d04193` 创建，接续 `b7d4f0a91c62`，同样未在实际数据库执行。

| 列 | 类型 | 约束与含义 |
|---|---|---|
| `version_id` | varchar(100) | 主键；日期版本号，与人员配置逻辑关联 |
| `document_ids` | json | 非空；按选择顺序保存拓扑平台 USP 需求文档 ID 列表，空数组表示未选择 |
| `members_configured` | boolean | 非空、默认 false；日期版本已明确保存人员时为 true，清空后也不得回退旧 Release 配置 |
| `updated_by` | varchar(64) | 非空；最后保存配置的登录用户 ID，兼容记录账号 |

文档与人员配置独立更新；文档 ID 为跨服务逻辑引用，不保存客户端标题、URL 或权限声明，不建立物理外键。

| 项 | 说明 |
|---|---|
| ORM 唯一定义点 | `backend/app/models/`（`base.py` 单一 `declarative_base()`，Alembic 导入本包即注册全部模型） |
| 表总数 | **37 张**（与本地库 `information_schema` 实测完全一致） |
| 其他镜像模型 | `ai/core/database.py`、`co/db.py` 只是**只读投影**（users / tasks / project / risk / conversations / messages / user_project_roles），不额外建表 |
| 独立存储 | MinIO（对象存储，对应 `resources` 元数据）、Redis（会话/缓存）、Meilisearch（检索索引）、`app/kb/*.sqlite`（知识库），均非本 ERD 范围 |
| 关系口径 | 物理外键（DB 真实约束）与**逻辑外键**（代码里存 ID、无 DB 约束）分开标注——本项目大量关联是逻辑外键，这是读图时最关键的注意点 |

---

## 1. 总览：37 张表按域划分

| 域 | 表 |
|---|---|
| 身份 / RBAC（5） | `users`、`roles`、`permissions`、`role_permissions`、`user_project_roles` |
| 组织主数据（2） | `companies`、`departments` |
| 任务 / 工单（9） | `tasks`、`task_comments`、`task_comment_read`、`task_comment_read_record`、`task_operation_logs`、`task_steps`、`task_spec_doc`、`task_dispatch_log`、`task_user_mapping` |
| AI 历史工单（1） | `tickets`（AI 诊断生成，已逐步被 `tasks` 取代） |
| 对话 / 消息（4） | `conversations`、`messages`、`dataqa_conversations`、`dataqa_messages` |
| 资源（2） | `resources`、`resource_folders` |
| 交付项目 / 数据（9） | `project`、`risk`、`project_daily_report`、`project_license`、`project_transport_efficiency`、`project_transport_efficiency_robot`、`realtime_data`、`history_data`、`collection_data` |
| 责任模块树（3） | `module_trees`、`module_tree_nodes`、`module_tree_edits` |
| 统计 / 杂项（2） | `user_info`、`user_statistics` |

---

## 2. 分域 ER 图

### 2.1 身份 / RBAC / 组织 / 项目

```mermaid
erDiagram
    companies ||--o{ departments : "company_id"
    companies ||--o{ users : "company_id(逻辑)"
    departments ||--o{ users : "department_id(逻辑)"
    users ||--o{ users : "supervisor_id 上级(模型FK,库内或未落)"
    users ||--o{ user_project_roles : "user_id"
    roles ||--o{ user_project_roles : "role_id"
    project ||--o{ user_project_roles : "project_id"
    roles ||--o{ role_permissions : "role_id"
    permissions ||--o{ role_permissions : "permission_id"
    users ||--o{ resources : "owner_id(逻辑)"
    project ||--o{ tasks : "project_id(逻辑)"

    users {
        varchar id PK
        varchar username UK
        varchar password_hash
        varchar name
        varchar status
        text external_credentials "USP 凭证 JSON"
        int avatar_resource_id "逻辑→resources.id"
        varchar company "废弃,改用company_id"
        varchar department "废弃,改用department_id"
        varchar company_id FK
        varchar department_id FK
        json responsibility_modules "三层 产品/界面/功能"
        tinyint job_level "1一线 2管理 3兜底"
        text duty_text "AI 派单画像"
        varchar supervisor_id FK
        varchar wechat_openid "微信转发接收"
        varchar phone "企微@人"
    }
    roles {
        varchar id PK
        varchar name UK
        varchar role_type "system/project"
    }
    permissions {
        varchar id PK
        varchar code UK
        varchar name
        text description
        varchar resource_type
        varchar action
        varchar enabled
    }
    role_permissions {
        varchar id PK
        varchar role_id FK
        varchar permission_id FK
    }
    user_project_roles {
        varchar id PK
        varchar user_id FK
        varchar project_id FK "可空=全局角色"
        varchar role_id FK
        varchar report_to_id FK "项目内汇报对象"
    }
    companies {
        varchar id PK
        varchar name UK
        varchar status "pending/approved/rejected"
        varchar created_by "存ID无FK"
        datetime created_at
        varchar approved_by
        datetime approved_at
        varchar reject_reason
    }
    departments {
        varchar id PK
        varchar name "UQ(name,company_id)"
        varchar company_id FK
        varchar status
        text profile_text "部门职责画像"
        json examples "典型工单示例"
        varchar created_by
        datetime created_at
    }
    project {
        varchar id PK "与 code 一致"
        varchar code UK
        varchar name
        varchar system_id "MQTT/外部标识"
        varchar contact_person_id "逻辑→users.id"
        varchar project_manager_id "逻辑→users.id"
        varchar status "已删除=软删"
        varchar undertake_status "是/待定"
        varchar settlement_period "业绩核算期"
        json stage_notes
        json project_documents
    }
```

### 2.2 任务 / 工单域（核心）

```mermaid
erDiagram
    tasks ||--o{ task_comments : "task_id"
    tasks ||--o{ task_operation_logs : "task_id"
    tasks ||--o{ task_dispatch_log : "task_id"
    tasks ||--|| task_spec_doc : "task_id(UQ 一工单一文档)"
    tasks ||--o{ task_comment_read : "task_id(逻辑,无物理FK)"
    tasks ||--o{ task_comment_read_record : "task_id"
    task_comments ||--o{ task_comments : "reply_to 引用(逻辑)"
    task_comments ||--o{ task_comment_read_record : "comment_id(逻辑)"
    tasks }o--o{ task_steps : "curr_step_id(逻辑)"
    users ||--o{ tasks : "created_by/assigned_to(逻辑)"

    tasks {
        bigint id PK
        varchar title
        text description
        varchar task_type "problem/bug/feature/support/other"
        varchar status "new/in_progress/pending/resolved/canceled/closed"
        varchar priority "low/medium/high/urgent"
        varchar created_by "username"
        varchar assigned_to "users.id"
        varchar project_id "逻辑→project.id"
        varchar project_name "冗余"
        bigint related_resource_id "逻辑→resources.id"
        datetime created_at
        datetime updated_at
        datetime resolved_at
        datetime deadline_at
        json tags
        json metadata_info "AI 整体覆盖写"
        json attachments
        json attachment_analysis "AI 附件分析记忆"
        varchar source "manual/zentao"
        varchar external_id "UQ(source,external_id)"
        varchar external_url
        bigint curr_step_id "逻辑→task_steps.id"
        varchar curr_step_name
        int step_negotiation_round
        int step_phase_round
        boolean curr_step_agreed
        int escalate_count
    }
    task_comments {
        bigint id PK
        bigint task_id FK
        text content
        varchar created_by
        boolean is_public
        json attachments
        bigint reply_to "逻辑自引用"
        datetime created_at
        datetime updated_at
    }
    task_comment_read {
        bigint id PK
        bigint task_id "无物理FK"
        varchar username
        bigint last_read_comment_id "游标"
        datetime updated_at
    }
    task_comment_read_record {
        bigint id PK
        bigint task_id FK
        bigint comment_id "逻辑→task_comments.id"
        varchar username
        datetime read_at
    }
    task_operation_logs {
        bigint id PK
        bigint task_id FK
        varchar operation_type "create/assign/status_change/view..."
        varchar operator
        varchar operator_name
        varchar to_status
        json detail
        datetime created_at
        int duration_seconds "仅 VIEW"
    }
    task_dispatch_log {
        bigint id PK
        bigint task_id FK
        int dispatch_round "第N轮派单"
        varchar preferred_id "意向人"
        varchar assigned_id "实际接单人"
        float confidence
        varchar decision_type "auto/recommend/fallback"
        text reasoning
        json profile "被派人画像+missing"
        json candidates "精排Top10快照"
        boolean name_collision
        boolean pinyin_match
        datetime created_at
    }
    task_steps {
        bigint id PK
        varchar task_type
        varchar step_name
        int sequence
    }
    task_spec_doc {
        bigint id PK
        bigint task_id FK "UQ 一工单一文档"
        longtext content "markdown"
        varchar source "inline/upload/ai_summary"
        json source_files
        int revision "乐观锁"
        datetime updated_at
    }
    task_user_mapping {
        bigint id PK
        varchar source "zentao/..."
        varchar external_account "UQ(source,account)"
        varchar external_realname
        varchar local_user_id
    }
    tickets {
        int id PK
        varchar session_id "AI 会话"
        varchar ticket_ai_id
        varchar status "pending_dispatch/..."
        varchar created_by
        json diagnosis "Agent 诊断链"
        json attachments
        datetime created_at
    }
```

### 2.3 对话 / 消息域（摇人 + 数据助手，两套隔离）

```mermaid
erDiagram
    conversations ||--o{ messages : "conversation_id"
    messages ||--o{ messages : "parent_message_id(逻辑)"
    dataqa_conversations ||--o{ dataqa_messages : "conversation_id"
    dataqa_messages ||--o{ dataqa_messages : "parent_message_id(逻辑)"

    conversations {
        int id PK
        varchar title
        varchar user_id
        varchar scene_type "chat/faq/support/consultation/other"
        varchar service_ticket_id "关联工单"
        text metadata_
        datetime created_at
        datetime updated_at
    }
    messages {
        int id PK
        int conversation_id FK
        varchar role "user/assistant/system"
        varchar message_type "text/image/file/audio/multimodal"
        text content
        text file_urls
        int parent_message_id "逻辑自引用"
        int sequence
        datetime created_at
        text metadata_
    }
    dataqa_conversations {
        int id PK
        varchar title
        varchar user_id
        text metadata_
        datetime created_at
    }
    dataqa_messages {
        int id PK
        int conversation_id FK
        varchar role
        text content
        int parent_message_id
        int sequence
        datetime created_at
    }
```

### 2.4 资源域（MinIO 元数据）

```mermaid
erDiagram
    resource_folders ||--o{ resource_folders : "parent_id(逻辑)"
    resource_folders ||--o{ resources : "folder_id(逻辑)"
    users ||--o{ resource_folders : "无 owner 列(逻辑)"

    resources {
        bigint id PK
        varchar resource_name
        varchar resource_hash_code UK "秒传去重"
        varchar owner_id "逻辑→users.id"
        varchar resource_type "file/image/video/..."
        varchar resource_status
        varchar resource_url
        bigint resource_size
        varchar storage_type "MINIO/OSS"
        bigint folder_id "逻辑→resource_folders.id"
        json extra_metadata
        datetime created_at
        datetime deleted_at "软删"
    }
    resource_folders {
        bigint id PK
        varchar folder_name
        bigint parent_id "逻辑自引用"
        varchar path
        int level
        json child_folder_ids
        json child_resource_ids
        datetime deleted_at
    }
```

### 2.5 交付项目 / 数据域

```mermaid
erDiagram
    project ||--o{ risk : "project_code(逻辑)"
    project ||--o{ project_daily_report : "project_code(逻辑)"
    project ||--o{ project_license : "project_code(逻辑)"
    project ||--o{ project_transport_efficiency : "project_code(逻辑)"
    project ||--o{ project_transport_efficiency_robot : "project_code(逻辑)"

    risk {
        int id PK
        varchar risk_code UK
        varchar project_code "逻辑→project.code"
        varchar project_name "冗余"
        varchar risk_category
        text description
        varchar risk_level
        varchar responsible_person_id
        varchar status
        varchar discovery_time
    }
    project_daily_report {
        int id PK
        varchar project_code
        varchar report_date "UQ(project_code,report_date)"
        text report_content "JSON"
        varchar reporter_id
    }
    project_license {
        int id PK
        varchar project_code
        varchar machine_code
        varchar apply_time
        varchar expire_time
        text license_code
        varchar applicant_id
        int max_vehicles
    }
    project_transport_efficiency {
        int id PK
        varchar project_code
        varchar report_date "UQ(project_code,report_date)"
        int total_tasks
        float effective_work_hours
        float fault_hours
        float manual_intervention_rate
    }
    project_transport_efficiency_robot {
        int id PK
        varchar project_code
        varchar report_date
        varchar robot_model "UQ(项目+日期+型号)"
        int carry_task_total
        float effective_efficiency
    }
    realtime_data {
        int id PK
        varchar project "项目名字符串"
        varchar indicator
        text data
        varchar collection_time
        varchar record_time
    }
    history_data {
        int id PK
        varchar project
        varchar indicator
        text data
        bigint start_time
        bigint end_time
        varchar time_str
    }
    collection_data {
        int id PK
        varchar project
        varchar indicator
        bigint start_time_int
        bigint end_time_int
        text data
    }
```

### 2.6 责任模块树（AI 派单主数据）+ 统计表

```mermaid
erDiagram
    module_trees ||--o{ module_tree_nodes : "product(逻辑,同名产品)"
    module_tree_nodes ||--o{ module_tree_edits : "product+func(逻辑)"
    users ||--o{ module_tree_edits : "requester_id(逻辑)"

    module_trees {
        varchar product PK "产品名"
        json tree_json "整树:产品→界面→功能"
        datetime updated_at
    }
    module_tree_nodes {
        int id PK
        varchar product
        varchar iface_name
        int iface_order
        varchar func_name "UQ(product,func_name)"
        int func_order
        json keywords
        text anchor
        json engineers "负责工程师 user_id 数组"
        datetime updated_at
    }
    module_tree_edits {
        int id PK
        varchar product
        varchar iface_key
        varchar func_key
        json old_json
        json new_json
        varchar requester_id
        json owner_ids "需同意的原负责人"
        varchar status "pending/approved/rejected/cancelled"
        varchar decider_id
        datetime decided_at
    }
    user_info {
        int id PK
        json user_info
        date created_time
    }
    user_statistics {
        int id PK
        date ref_date
        int user_source
        int new_user
        int cancel_user
    }
```

---

### 2.7 一期知识贡献榜与匿名审核（2026-10-15增量）

ORM：`backend/app/models/knowledge.py`。Alembic：`b8c1d4e7f203 → c9d2e5f8a104 → d0e3f6a9b215`，后一版本仅增加公开知识讨论表。以下ID关系均为逻辑关联，无新增物理外键；时间按naive UTC保存，活动按北京时间自然月计算。

| 表 / 字段 | 主键与关键口径 |
|---|---|
| `knowledge_publications` | `task_id`主键，一工单一条；关联当前通过报告 `report_id`，固定首次提单/解答人和 `first_approved_at`，保存公开正文与匿名意见快照；正文MySQL LONGTEXT |
| `knowledge_question_likes` | `(task_id, user_id)`联合主键；保存激活状态、风险状态、当前原因、标记人及更新时间 |
| `knowledge_like_events` | 自增 `id`，关联工单与用户；记录每次点赞/取消状态及时间，用于还原月末状态 |
| `archive_review_decisions` | 自增 `id`，`(report_id, version)`唯一；保存审核人、通过/驳回意见、价值点和当时报告，正文MySQL LONGTEXT；仅意见作者可查询本人历史 |
| `knowledge_settlements` | `month`主键；一期固定11月和12月，保存修订版本、综合排名JSON、核验/发放状态及审计JSON |
| `knowledge_discussions` | 自增INTEGER `id`；BIGINT `task_id`、VARCHAR(64) `author_id`、TEXT `content`、DATETIME `created_at`；工单、作者和时间各有索引。正文1—2000字，登录用户仅可读写仍有效公开的问题讨论；不复用 `task_comments`，不计贡献或奖励 |
| `archive_reports.value_point` | 新增可空TEXT，通过审核时必填；审核意见继续使用现有 `review_comment` |

```mermaid
erDiagram
    tasks ||--o| knowledge_publications : "一工单一条发布"
    archive_reports ||--o{ knowledge_publications : "当前公开报告"
    archive_reports ||--o{ archive_review_decisions : "按提交版本留存"
    users ||--o{ archive_review_decisions : "非公开审核人"
    knowledge_publications ||--o{ knowledge_question_likes : "点赞明细"
    knowledge_publications ||--o{ knowledge_like_events : "点赞时间线"
    users ||--o{ knowledge_question_likes : "每人每题一条"
    tasks ||--o{ knowledge_discussions : "公开知识讨论(逻辑)"
    users ||--o{ knowledge_discussions : "讨论作者(逻辑)"
```

`knowledge_settlements.rankings`固化名次、贡献/获赞数及预计奖金；入账复用 `reward_record`，来源类型 `knowledge_monthly`，来源ID按一期/月份/用户生成幂等键，不新增另一套余额或支付流水。

2026-10-16 财务闭环增量：无新增表字段或迁移。单题闭环奖励复用 `reward_record`，`source_type=task_archive`、`source_id=工单ID`，`role=reporter/assignee/reviewer` 各一条，复用 `(source_type, source_id, role)` 唯一约束。内容通过只创建 `pending_audit` 奖励；财务整单通过后三方为 `pending`，填充 `audit_by/audit_at/audit_remark` 并从此时计算 `expire_at`，工单终态归档和 `knowledge_publications` 发布同事务落库。新增发布的 `first_approved_at` 表示首次财务闭环时间；2026-10-19起月榜归属改用 `tasks.created_at`（提问时间，北京时间自然月），不回写 `first_approved_at`。财务结果同时写入既有 `task_operation_logs`，本次统计口径调整不修改表结构、资金记录或已冻结/已发奖快照。

### 2.8 高价值问题（2026-10-20增量，未在目标环境迁移）

ORM：`backend/app/models/knowledge_challenge.py`。迁移：`d0e3f6a9b215 → e1f4a7b0c326`，仅新增以下5张表，不修改原财务表。已用隔离SQLite验证升级、重复升级和降级；不代表任何真实环境已完成迁移。时间仍为naive UTC，以下关系均为逻辑关联，无新增物理外键。

| 表 | 关键字段及约束 |
|---|---|
| `knowledge_challenges` | INTEGER自增 `id`；可空BIGINT `task_id` 唯一（允许多个NULL独立问题）；唯一发布 `request_key` 与内容指纹 `creation_fingerprint`；发布人、可空实际提问人、匿名标题/正文、整数分奖金、截止/首次发布/提问时间、状态/隐藏/版本、规则版本、默认及当前最佳答案、截止快照JSON、财务差异标记及最后错误 |
| `knowledge_challenge_answers` | INTEGER自增 `id`；`(challenge_id,author_id)`唯一；公开正文与私有 `draft_content` 分离，首次提交时间、更新/版本、隐藏标记、已发布历史版本JSON |
| `knowledge_challenge_likes` | `(target_kind,target_id,user_id)`联合主键，激活状态；独立问题和答案使用不同目标类型。有关联工单的问题继续使用原 `knowledge_question_likes` |
| `knowledge_challenge_like_events` | 自增ID；目标类型/ID、真实用户、点赞或取消状态、UTC事件时间；用户和时间索引，共享问题日额度及独立答案日额度依据 |
| `knowledge_challenge_audits` | 自增ID、问题ID、操作人、动作、原因、前后值JSON、时间；保存发布、状态操作、系统结算和结果纠正记录 |

```mermaid
erDiagram
    tasks o|--o| knowledge_challenges : "可选来源(逻辑)"
    knowledge_challenges ||--o{ knowledge_challenge_answers : "多人回答(逻辑)"
    knowledge_challenges ||--o{ knowledge_challenge_audits : "操作留痕(逻辑)"
    users ||--o{ knowledge_challenge_answers : "非公开真实作者(逻辑)"
    users ||--o{ knowledge_challenge_likes : "目标去重(逻辑)"
    users ||--o{ knowledge_challenge_like_events : "额度事件(逻辑)"
```

专项奖复用 `reward_record`，`source_type=knowledge_challenge`、`source_id=问题ID`、`role=answerer`，保留原唯一约束。管理员改选不修改原账本收款人、金额或支付状态，已存在记录的差异交原财务路径核对，不重新生成一笔奖励。社区知识直接读取问题截止快照及当前最佳，不创建伪工单或冒充已审核归档报告。

### 2.9 后台知识点文章与题目（2026-11-20增量，未在目标环境迁移）

ORM：`backend/app/models/learning.py`；迁移：`a4c8e2f6b901 → b5d9f307ca12`。新增以下五张表，不修改现有归档知识、工单状态或学习任务结构。ID采用UUID十六进制字符串，时间为naive UTC，实体间均为逻辑关联，没有新增物理外键。本轮仅使用隔离SQLite验证迁移，不代表真实环境已部署。

| 表 | 关键字段及约束 |
|---|---|
| `learning_articles` | `id`、标题/分类、可空编辑草稿 `draft` JSON、脱敏来源 `sources` JSON、当前确认版本号 `active_version`、启用标记、乐观锁 `revision`、创建人与时间；每篇至多一个编辑草稿 |
| `learning_article_versions` | `id`、文章ID、版本号、不可变 `snapshot` JSON（实际正文及脱敏来源）、确认人与时间；`(article_id, version)` 唯一 |
| `learning_questions` | `id`、文章ID与绑定版本号、题目 `payload` JSON（题干/选项/答案/解析/知识点与文章摘录）、独立审核/启用状态、乐观锁与时间 |
| `learning_generations` | 请求ID主键、文章ID、类型、请求指纹、输入修订与文章版本、操作人、运行状态、结果JSON、安全错误摘要与时间；用于生成幂等和状态查询 |
| `learning_audits` | `id`、文章ID、可空题目ID、操作人/动作、内容与被审核修订的不可变快照JSON、时间；保留确认、采用、审核和启停历史 |

```mermaid
erDiagram
    learning_articles ||--o{ learning_article_versions : "不可变确认版本(逻辑)"
    learning_articles ||--o{ learning_questions : "关联题目(逻辑)"
    learning_article_versions ||--o{ learning_questions : "文章ID及版本号绑定(逻辑)"
    learning_articles ||--o{ learning_generations : "生成记录(逻辑)"
    learning_articles ||--o{ learning_audits : "操作留痕(逻辑)"
    learning_questions o|--o{ learning_audits : "审核及编辑快照(逻辑)"
```

来源工单ID仅保存在受限来源JSON内，并非学习阅读投影字段；非工单来源无需伪造工单ID。文章确认新版本、旧题退回草稿及停用、审计记录在同一事务中完成。后台预览仅返回白名单阅读字段及题干选项，不新增正式作答表。管理权限码为 `frontend:admin:learning:manage`，迁移同时在既有 `permissions` 中幂等登记。

## 3. 关系总表（父子 + 基数 + 是否物理约束）

### 3.1 物理外键

模型声明共 16 处 `ForeignKey`；本地库 `information_schema` 实测落库 **14 条**（`users.company_id`、`users.department_id`、`users.supervisor_id` 中仅部分环境存在，见下方备注）：

| 父表 | 子表 | 关联字段 | 基数 | 删除行为 | 落库 |
|---|---|---|---|---|---|
| `users` | `user_project_roles` | user_id | 1:N | — | ✅ |
| `users` | `user_project_roles` | report_to_id | 1:N | — | ✅ |
| `roles` | `user_project_roles` | role_id | 1:N | — | ✅ |
| `project` | `user_project_roles` | project_id | 1:N | — | ✅ |
| `roles` | `role_permissions` | role_id | M:N | — | ✅ |
| `permissions` | `role_permissions` | permission_id | M:N | — | ✅ |
| `companies` | `departments` | company_id | 1:N | — | ✅ |
| `tasks` | `task_comments` | task_id | 1:N | CASCADE | ✅ |
| `tasks` | `task_comment_read_record` | task_id | 1:N | CASCADE | ✅ |
| `tasks` | `task_operation_logs` | task_id | 1:N | CASCADE | ✅ |
| `tasks` | `task_dispatch_log` | task_id | 1:N | CASCADE | ✅ |
| `tasks` | `task_spec_doc` | task_id | 1:1 | CASCADE | ✅ |
| `conversations` | `messages` | conversation_id | 1:N | CASCADE | ✅ |
| `dataqa_conversations` | `dataqa_messages` | conversation_id | 1:N | CASCADE | ✅ |
| `users` | `users` | supervisor_id | 1:N（自引用） | — | ⚠️ 模型声明，本地库未落 |
| `companies` | `users` | company_id | 1:N | — | ⚠️ 模型声明，本地库未落 |
| `departments` | `users` | department_id | 1:N | — | ⚠️ 模型声明，本地库未落 |

> 注：`users.company_id` / `users.department_id` 在**模型**里声明了 FK，但本地库实测未落物理约束（历史上手工加列），按逻辑外键处理更安全。

### 3.2 逻辑外键（代码存 ID、无 DB 约束，共 20 处——最易踩坑）

| 子表.字段 | 指向 | 说明 |
|---|---|---|
| `users.avatar_resource_id` | `resources.id` | 头像资源 |
| `users.responsibility_modules`（JSON） | 模块树 | 结构 `{产品:{界面:[功能]}}` |
| `companies.created_by / approved_by` | `users.id` | 刻意不建 FK，避免与 users 循环依赖 |
| `departments.created_by / approved_by` | `users.id` | 同上 |
| `tasks.created_by / assigned_to` | `users.id` | 存 username / id |
| `tasks.project_id` | `project.id` | 同时冗余 `project_name` |
| `tasks.related_resource_id` | `resources.id` | |
| `tasks.curr_step_id` | `task_steps.id` | 冗余 `curr_step_name / curr_step_endtime` |
| `task_comment_read.task_id` | `tasks.id` | **无物理 FK**，需应用层清理 |
| `task_comment_read_record.comment_id` | `task_comments.id` | 唯一键 (comment_id, username) |
| `task_comments.reply_to` | `task_comments.id` | 自引用（消息引用/回复） |
| `task_dispatch_log.preferred_id / assigned_id` | `users.id` | |
| `task_user_mapping.local_user_id` | `users.id` | |
| `task_spec_doc.created_by / updated_by` | `users.id` | |
| `conversations.service_ticket_id` | 任务 ID（字符串） | |
| `messages.parent_message_id` | `messages.id` | 自引用 |
| `resources.owner_id` / `resources.folder_id` | `users.id` / `resource_folders.id` | |
| `resource_folders.parent_id` | `resource_folders.id` | 自引用 |
| `risk / project_daily_report / project_license / *_transport_efficiency*.project_code` | `project.code` | 交付域普遍用 **code 字符串**关联，非 id |
| `module_tree_nodes.product`、`module_tree_edits.product` | `module_trees.product` | 产品名关联 |
| `module_tree_nodes.engineers`（JSON 数组） | `users.id` | 负责工程师 |

---

## 4. 设计要点速查（读图必看）

1. **任务是统一抽象**：`tickets`（AI 诊断旧表）与 `tasks`（现行工单表）并存，新代码一律用 `tasks`；`Task.ticket_type` 是 `task_type` 的兼容 property。
2. **两套「已读」互补**：`task_comment_read`= 每用户每工单游标（`last_read_comment_id`）；`task_comment_read_record`= 每条评论 × 每人的已读名单（飞书式）。二者不可互相替代。
3. **一工单一问题文档**：`task_spec_doc` 独立成表 + `revision` 乐观锁。原因：AI `upsert_task` 会整体覆盖 `tasks.metadata_info`，文档若塞进 metadata 会被反复覆盖。
4. **派单可审计**：`task_dispatch_log` append-only，一轮派单一行（含 Top10 候选快照、置信度、同名/拼音命中标记），前端只取 `dispatch_round` 最大的一条。
5. **交付域用项目 code 而非 id 关联**：`project.code` = `project.id`，风险/日报/License/运输效率表全部以 `project_code` 关联，且大量字段是字符串时间（`String(20/30)`），非 DATETIME。
6. **软删除三处**：`project.status='已删除'`（保留编号/名称占位）、`resources.deleted_at`、`resource_folders.deleted_at`。
7. **冗余字段是刻意的**：`tasks.project_name/curr_step_name`、`risk.project_name`、`project_transport_efficiency_robot` 的明细列——为免联表直接展示，改主数据时需同步。
8. **唯一约束清单**：`uq_task_source_external`(tasks)、`uq_task_read_user`、`uq_comment_read_user`、`uq_mapping_src_account`、`uq_task_spec_doc_task`、`uq_department_name_company`、`uq_module_tree_nodes_product_funcname`、`project.code`、`risk.risk_code`、`users.username`、`roles.name`、`permissions.code`、`resources.resource_hash_code`，以及交付域的 (project_code, report_date[+robot_model]) 组合唯一。

---

## 5. 关于 CodeQL

CodeQL 是**语义代码查询 / 漏洞审计**引擎（数据流 Source→Sink 分析），它的强项是找注入、越权等安全缺陷，**不适合**做 ER 模型抽取——它没有"ORM 实体—关系"的领域抽象，且建库（CodeQL database）对 Python 全仓需数十分钟，产出仍只是 AST/调用图，还得再写大量手写 QL 才能还原字段与关系，精度不如直接读 `declarative` 定义。

本项目数据库结构的**唯一可信来源**就是 `backend/app/models/`（`Base = declarative_base()` 单一 metadata），配合 `information_schema` 校验，结果如上。若确实需要"代码变更自动同步 ERD"，更合适的做法是：写一个脚本 import `app.models` → 遍历 `Base.metadata.tables` → 生成 Mermaid（比 CodeQL 短两个数量级且零误差）。需要的话我可以补这个生成器。
