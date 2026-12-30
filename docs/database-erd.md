# 摇人吧（OpenRobotService）数据库关系模型（ERD）

> 生成方式：以代码中的 **ORM 真实定义**为准（唯一定义点 `backend/app/models/`），并与本地库 `helpdesk_7_16` 实测的 37 张表、14 条物理外键逐一核对。
> 生成日期：2026-09-14 ｜ 库：MySQL 8（字符集 utf8mb4） ｜ 时间字段统一 **naive UTC**

> 增量说明（2026-10-15）：下文37表为2026-09-14实测基线，并非当前ORM总表数。本次贡献榜及讨论新增6张表及归档报告价值点，详见2.7；本机dev已迁移至 `d0e3f6a9b215`，生产及其他环境未执行，不能把ORM定义视为所有环境的已部署结构。

## 0. 数据来源与口径

### 2026-12-09 增量：USP 配置整合进原 settings 表

`backend/app/models/usp_version.py` 保留 `UspVersionSettings` 和 `UspVersionMember`。`UspVersion` 只是 `UspVersionSettings` 的兼容别名，映射原表 `usp_version_settings`，不注册或创建 `usp_versions`。

| 列 | 类型 | 约束与含义 |
|---|---|---|
| `version_id` | varchar(100) | 原主键；人工维护的规范版本号，可新增、跳号及事务改号 |
| `members` | json | 允许 SQL NULL；数组元素为 `role`、`user_id`、`updated_by`。NULL 表示历史人员尚未归入该字段；空数组结合配置标记区分未配置或明确清空 |
| `version_meta` | json | 周排期新增的可空列；保存 `origin`、带 +08:00 时区的 `development_start`、`release` 路径/日期/标题、`previous_ids`、`manual_updated_at`、`schedule_superseded` 及配置保护标记 |
| `document_ids` | json | 原非空数组；按选择顺序保存拓扑平台需求文档 ID |
| `members_configured` | boolean | 原非空列、默认 false；显式保存或清空后禁止回退旧人员 |
| `updated_by` | varchar(64) | 原非空列；最后修改版本配置的登录用户 ID，兼容缺少 ID 时的账号 |

人员和文档独立修改原表同一行。明确保存人员时将绑定写入 `members`，并在同一事务维护旧成员表镜像；保存同版本文档时刷新该版本已有人员的聚合值，不替换人员绑定或配置标记。GET 仅兼容读取，不隐式创建版本或写库。只有旧成员行的版本也纳入维护列表；首次保存时归入 settings，保留真实别名文档，不能用合成空文档遮蔽历史配置。

过渡期 `usp_version_members` 仍为兼容校验源，不能视为只读备份：旧代码回退后的人员新增、替换、清空均按其当前内容读取，不恢复已过期的聚合 JSON。新代码写入和改号必须同步维护两处，任一失败一起回滚。原表的额外 nullable 列不影响旧 ORM；代码回退不删字段、不删表、不依赖自动 DDL 回滚。旧成员表后续物理清理需独立安排，不包含在本次发布。

部署沿用现有 schema 门禁，人员整合需要 `usp_version_settings.members JSON NULL`，周排期还需要下节的 `version_meta JSON NULL`；check 模式发现缺列即中止，sync 模式可补齐这些 AUTOMATIC 列。生产环境应先按现有结构同步流程干跑、备份并补列，再以 check 模式发布，不能用 `--schema-mode off` 绕过。无需发布时跨表全量回填，也不要求服务器运行 Alembic。修订 `d6e9b2c47a10` 接续 `c2f8a7d04193`，原未接入部署的建新表方案已替换为可选的仅加 members 列脚本；重复运行不覆盖数据，downgrade 保留新增列与数据。

若任一环境已经运行过旧版 `d6e9b2c47a10` 或启动创建过 `usp_versions`，现有部署门禁与可选脚本均检测并中止。必须先备份、核对该表与旧两表中的最新配置，由人工处理后重新校验；不能假设旧表一定最新、自动覆盖、直接删表或强制改 Alembic 修订号。测试只覆盖内存 SQLite 的结构、兼容读写与事务行为，本次未连接或改动真实数据库。

### 2026-12-09 增量：开发周与知识库 Release

原表再补 `version_meta JSON NULL`，现有 schema 门禁将其识别为 AUTOMATIC。可选修订 `f4c27d91a8b0` 接续 `d6e9b2c47a10`，只加该列，重复运行不覆盖数据，downgrade 保留列和内容；部署仍不要求运行 Alembic。

后端启动任务读取 `KB_DIR/team/USP/release_notes/版本历史`（兼容小写产品目录及中文目录名），将实际历史版本、当前开发周和未来一个自然月的周排期写入 settings。同号多份日期文档会中止整轮事务，不按文件顺序猜测。历史周号不按自然月重新计算；开发周取文档日期所在周一 09:00。未有文档的计划版本从相邻版本递增，跨月按零基年/月建议；每周推进后保留历史并扩展未来窗口，停机重启补跑。

只扫描和读取“版本历史”子目录，不纳入“版本升级须知”下其他同级文档。超过未来一个月排期窗口的文档不会提前创建或提升自动版本行，重复同步结果一致，人工维护的远期行则保留。旧号 `previous_ids` 按规范版本号校验唯一归属；冲突时同步事务失败回滚，新增和改号返回 409。排期和列表统一以规范键行优先，旧等价行保留但不覆盖规范键元数据；空计划行覆盖与清理同时检查旧成员表的所有等价别名，不得遮蔽已有人员配置。

删除被人工跳号淘汰的空规范计划行前，其保留别名写入 `schedule_superseded=true`；历史文档、Release、配置人不变，但该号不再自动排期或重新使用，列表按历史项展示。后续知识库同步保留该标记，显式人工改号才清除并恢复原开发周，避免代表行删除后旧别名重新接管未来排期。

人工新增应用于当前开发周；人工改号保留原开发周和 Release 引用，并在目标行保存原号，后续同步不重建原号。自动任务不覆盖人员、需求文档、配置标记和实际配置人；只有完全未配置的自动计划占位可随人工编号调整，已保存或明确清空的版本保持稳定。旧成员镜像不参与自动生成或清理。

上线前先备份并确认两列均存在：前次的 `members JSON NULL` 和本次的 `version_meta JSON NULL`。生产默认 check，缺列时需先按结构同步流程补齐；测试默认 sync 可自动补齐，仓库 `DEPLOY_SCHEMA_MODE` 变量可覆盖默认值，但不能设为 off 规避校验。确认后端进程可读知识库目录，然后发布前后端；后台自行初始化，无需人工 INSERT 历史版本或新建表。Release 正文接口复用知识库部门可见范围和安全媒体签名。

### 2026-12-10 增量：Release 编辑与产品可见性

`users.usp_product_visible BOOLEAN NULL` 保存产品可见性覆盖：NULL 使用在职研究院默认规则，true/false 显式显示/隐藏；停用状态仍强制拒绝。现有 schema-sync 将该可空新增列识别为 AUTOMATIC，可选修订 `a9e3c6f108d2` 只补列、无回填，downgrade 保留列与值；新后端启动前必须先通过 schema 检查，不依赖部署自动执行 Alembic。

Release/tip 不新建业务表，在既有 `usp_version_settings.version_meta.release_state` 保存当前内容、tip、变更链头、实际编辑人/时间、文件基线摘要及待同步状态。不可变的历史快照独立保存到持久化 `KB_DIR/.usp-release-history`，按已提交父链读取；数据库与 Markdown、快照必须一起备份。先提交数据库同步意图，再以已提交链头命名的原文件暂存及不覆盖式文件发布恢复中断，周期恢复与周排期使用独立事务。

本阶段 Release 读取改用 USP 产品范围授权，不再借用整个知识库授权；知识库编辑入口仍额外要求原有知识库权限。专属图片签名仅限版本历史目录内允许的图片，不签发任意知识文档。部署、存储卷要求及验收见 `docs/usp-release-editing.md`。

### 2026-12-11 增量：ORS 独立版本表及产品文档

仅新增 `ors_version_settings` 一张表，字段与 `usp_version_settings` 对齐；ORS 人员、需求文档、Release/tip、技术方案和 Bug 文档都保存在这一张表及其 JSON 配置内，不新增 ORS 成员或文档业务表。原 `ors:` 行通过显式工具复制并校验，另行确认后清理；USP 数据保持不变。

两产品的技术/Bug 文档正文与来源绑定分别存于各自 `version_meta.managed_documents` / `document_sources`，原件复用 MinIO；不新增 USP 文档表。详细上线路径与回滚边界见 `docs/product-version-documents.md`，不得跳过建表或直接全量运行 Alembic。

### 保留兼容：USP 旧成员关系表

`usp_version_members` 由历史修订 `b7d4f0a91c62` 创建，继续注册 `UspVersionMember` ORM，不在本次发布删除。

| 列 | 类型 | 约束与含义 |
|---|---|---|
| `version_id` | varchar(100) | 联合主键；规范版本号，兼容原版本别名和旧 Release ID |
| `role` | varchar(16) | 联合主键；负责人、产品经理、研发、测试 |
| `user_id` | varchar(64) | 联合主键；逻辑关联用户 ID，保存时限智能规划研究院在职人员 |
| `updated_by` | varchar(64) | 非空；该人员绑定的配置人，写入身份由后端确定 |

原设置表由历史修订 `c2f8a7d04193` 创建。三段版本号统一移除 `v` / `V` 和前导零，校验非负数字及零基月份，不再以自然月周数上限拒绝历史编号；新写入拒绝 Release ID，旧 Release ID 只兼容读取。规范键已确认配置优先，多个旧别名冲突返回 409，不自动合并。改号迁移设置、人员、清空状态和排期元数据，并清理源号在两表中的等价别名，不改外部 Release。需求文档 ID 为跨服务逻辑引用，不建立物理外键。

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
| 责任双树（3） | `resp_trees`、`resp_nodes`、`resp_node_links` |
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

### 2.6 责任双树（AI 派单主数据）+ 统计表

```mermaid
erDiagram
    resp_trees ||--o{ resp_nodes : "tree_id"
    resp_nodes ||--o{ resp_node_links : "node_id"
    users ||--o{ resp_node_links : "user_id(逻辑)"

    resp_trees {
        int id PK
        varchar kind "org / skill"
        varchar name
        varchar status "draft / approved"
        int revision "乐观锁"
    }
    resp_nodes {
        int id PK
        int tree_id FK
        int parent_id "null=根"
        varchar name
        text description
        json keywords
        text anchor
        json owners "编制负责人 user_id 数组"
        int linked_node_id "跨树弱关联"
        varchar node_kind "umbrella/module/leaf/org/func"
        varchar org_kind "company/department"
        varchar vehicle_models
        int sort_order
        json legacy_ref
        boolean is_deleted
    }
    resp_node_links {
        int id PK
        varchar user_id
        int node_id FK
        varchar link_type "solid / dotted"
        varchar role "leader/owner/specialist/member"
        varchar source
        float confidence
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

答题表 `learning_answers` 增加可空的 `first_answered_at`（UTC，迁移 `f2b613e4a95c`），用于学习排行榜。`created_at` 仍记录当前存储记录的最近提交时间；首次时间缺失时，用现存 `created_at` 近似，并在下一次重答更新前保留该值。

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
| `resp_nodes.tree_id` | `resp_trees.id` | 树节点归属 |
| `resp_node_links.node_id` | `resp_nodes.id` | 人挂载节点 |
| `resp_node_links.user_id` | `users.id` | 挂载工程师（逻辑关联） |

---

## 4. 设计要点速查（读图必看）

1. **任务是统一抽象**：`tickets`（AI 诊断旧表）与 `tasks`（现行工单表）并存，新代码一律用 `tasks`；`Task.ticket_type` 是 `task_type` 的兼容 property。
2. **两套「已读」互补**：`task_comment_read`= 每用户每工单游标（`last_read_comment_id`）；`task_comment_read_record`= 每条评论 × 每人的已读名单（飞书式）。二者不可互相替代。
3. **一工单一问题文档**：`task_spec_doc` 独立成表 + `revision` 乐观锁。原因：AI `upsert_task` 会整体覆盖 `tasks.metadata_info`，文档若塞进 metadata 会被反复覆盖。
4. **派单可审计**：`task_dispatch_log` append-only，一轮派单一行（含 Top10 候选快照、置信度、同名/拼音命中标记），前端只取 `dispatch_round` 最大的一条。
5. **交付域用项目 code 而非 id 关联**：`project.code` = `project.id`，风险/日报/License/运输效率表全部以 `project_code` 关联，且大量字段是字符串时间（`String(20/30)`），非 DATETIME。
6. **软删除三处**：`project.status='已删除'`（保留编号/名称占位）、`resources.deleted_at`、`resource_folders.deleted_at`。
7. **冗余字段是刻意的**：`tasks.project_name/curr_step_name`、`risk.project_name`、`project_transport_efficiency_robot` 的明细列——为免联表直接展示，改主数据时需同步。
8. **唯一约束清单**：`uq_task_source_external`(tasks)、`uq_task_read_user`、`uq_comment_read_user`、`uq_mapping_src_account`、`uq_task_spec_doc_task`、`uq_department_name_company`、`uq_resp_link_user_node`、`project.code`、`risk.risk_code`、`users.username`、`roles.name`、`permissions.code`、`resources.resource_hash_code`，以及交付域的 (project_code, report_date[+robot_model]) 组合唯一。

---

## 5. 关于 CodeQL

CodeQL 是**语义代码查询 / 漏洞审计**引擎（数据流 Source→Sink 分析），它的强项是找注入、越权等安全缺陷，**不适合**做 ER 模型抽取——它没有"ORM 实体—关系"的领域抽象，且建库（CodeQL database）对 Python 全仓需数十分钟，产出仍只是 AST/调用图，还得再写大量手写 QL 才能还原字段与关系，精度不如直接读 `declarative` 定义。

本项目数据库结构的**唯一可信来源**就是 `backend/app/models/`（`Base = declarative_base()` 单一 metadata），配合 `information_schema` 校验，结果如上。若确实需要"代码变更自动同步 ERD"，更合适的做法是：写一个脚本 import `app.models` → 遍历 `Base.metadata.tables` → 生成 Mermaid（比 CodeQL 短两个数量级且零误差）。需要的话我可以补这个生成器。
