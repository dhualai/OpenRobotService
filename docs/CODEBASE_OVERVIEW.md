# 代码结构总览（仓库级 CODEBASE_OVERVIEW）

> 本文对 OpenRobotService 仓库**全部代码**（backend / frontend / ai / automation / dags / deploy / scripts）的结构与功能做整体梳理（2026-09-01 基于代码库与既有文档生成）。
> 相关文档索引：
> - 产品形态：`docs/PRODUCT/PRODUCT.md`；技术设计蓝图：`docs/PRODUCT/ARCHITECTURE.md`
> - 数据库表结构（唯一权威）：`docs/database-erd.md`
> - 后端 API 清单与权限分析：`backend/API.md`；外部任务源集成设计：`backend/INTEGRATION_DESIGN.md`
> - AI 服务接口文档：`ai/AI_Service_Description.md`
> - 前端工程文档（含全部维护历史）：`frontend/项目文档.md`（本地文件，已 gitignore）
> - 自动化测试平台：`automation/README.md`
> - 测试视角架构说明：`docs/project_architecture.md`

---

## 一、项目定位

### 2026-12-09 增量：同篇生成去重与人工媒体

- `learning_content.py` 增加核心知识点内容去重及可选 `media` 结构；`learning_service.py` 出题携带同篇历史题干，生成结果在文章行锁内过滤同篇历史/本批重复，保留原题及人工媒体，不跨文章检索去重。
- 新增 `learning_media.py` 复用MinIO，按文章隔离存储，校验文件头/大小/引用归属，经维护权限、审核工单权限或已发布文章权限校验后提供临时地址；接口挂在登录可用的 `/api/tasks/learning/articles/{article_id}/media`。媒体内容通过其 `/{media_id}/content` 子路径同域代理，使用60分钟路径绑定HMAC签名，复用 `attachment_proxy.py` 支持Range及私有禁缓存响应，避免浏览器访问内网MinIO；前端按环境API基址补齐路径。
- `ArticleMedia.tsx` 提供人工上传、说明、排序、移除及共用图片/视频展示；接入后台编辑/预览、审核编辑/详情和学习阅读。媒体引用随现有草稿/版本JSON保存，不新增数据库迁移，历史媒体不物理删除。
- 回归见 `backend/tests/test_learning_dedup.py`、`backend/tests/test_learning_media.py` 及前端 `ArticleMedia.test.tsx`、文章维护/API协议测试。

### 2026-12-07 增量：USP 产品页面

- 后台跨项目看板的底部增加 USP 调度产品入口，替换紧急度卡片；月度统计、同步及四项指标不变，不新增 ORS 服务号页面。
- 真实路由注册于 `frontend/src/main.tsx` 的 `/admin/usp`。`UspProduct.tsx` 和 `components/UspTopology.tsx`、`components/UspMembers.tsx` 分别负责版本总览、只读功能拓扑及版本人员配置。
- 2026-12-09 调整为周排期加人工优先：`usp_version_schedule.py` 将知识库历史版本和未来一个自然月的计划版本写入原设置表，按北京时间每周一 09:00 识别开发周，默认当前开发号而非最大未来号。`usp_version_tasks.py` 复用启动/停止生命周期，立即同步并周期重试，停机后补齐遗漏周。`UspVersionEditor.tsx` 仍允许人工新增、改号和跳号；改号保留原排期并抑制旧号自动重建。
- `frontend/src/api/usp.ts` 通过 `VITE_KB_PORTAL_URL` 调用 doc-service 的 USP `releases`（仅历史人员兼容映射）、`requirements`、`graph`；复用现有 Token 刷新客户端。开发代理由 `VITE_DEV_KB_TARGET` 指定，默认 `http://127.0.0.1:8767`。`UspKnowledgeRelease.tsx` 改为读取业务接口关联的本地知识库 Markdown，来源为 `KB_DIR/team/USP/release_notes/版本历史`，按标题版本号匹配及日期排序，不按目录位置硬配。需求接口仍作为搜索多选候选，只展示当前版本已配置文档；拓扑仍为实时结构。
- 工单、开发进度、自动化测试与通知、技术方案及 Bug 文档保持空态；定制分支和版本 tip 本次不接入。参考原型目录不参与 TypeScript 编译、Vitest 或 ESLint，不修改其内容及依赖。
- 配置整合进原表 `usp_version_settings`，每版本一行，新增可空 `members` JSON 保存角色/用户/人员配置人，保留文档 ID、人员显式配置标记和版本最后配置人。`UspVersionSettings` 为实体，`UspVersion` 仅为同一 ORM 的兼容别名，不创建 `usp_versions`。过渡期保留 `usp_version_members` 和旧 ORM，同事务维护成员镜像，使旧代码可回退读取。API 为 `GET/POST /api/admin/usp/versions`、`PATCH /api/admin/usp/versions/{version_id}`、`GET /api/admin/usp/member-options`、`GET/PUT /api/admin/usp/versions/{version_id}/members`。读取需登录，写入复用智库编辑或管理员权限；选人和保存均限智能规划研究院在职用户。改号连同原表配置及兼容成员行事务迁移，不修改外部 Release。
- 人员及文档接口使用统一的版本号规范化逻辑，移除 `v` / `V` 和前导零，例如 `v02.011.01` 与 `2.11.1` 共用同一份配置。写入校验非负三段数字及月份 0–11，保留历史周号和人工跳号；旧 Release ID 仅允许兼容读取，最后配置人由后端记录。列表返回服务端状态和 `next_refresh_at`，页面到时刷新并在恢复可见时补刷新；历史查看和编辑草稿不会被跨周切走。
- 历史别名键按规范版本兼容读取，保留人员清空标记，规范键已确认配置优先；不同旧别名冲突时返回 409 而非自动合并。首次保存规范人员配置时保留旧别名文档，保存文档不覆盖旧人员，不批量修改或删除旧数据。
- 文档 API 为 `GET/PUT /api/admin/usp/versions/{version_id}/documents`，同样使用登录和智库编辑/管理员权限。支持清空，单版本最多 200 份；文档与人员独立更新。历史成员按原版本或等价别名兼容读取，包括只有成员行的版本，不要求全量回填；GET 不写库。过渡期旧成员表作为兼容校验源，避免回退旧代码后再升级读到过期 JSON；保存成员或同版本文档时更新原表聚合数据。
- `UspVersionProgress.tsx` 按已解决工单数 / 关联工单总数计算百分比条；尚未接入真实版本工单统计，页面显示无关联工单空态，不按日期或模拟数据生成百分比。
- 2026-12-09 发布修复：现有 schema 门禁检查 `usp_version_settings.members`，该列可空，可由 sync 模式安全补齐；check 模式缺列阻断，不能跳过门禁发布。`d6e9b2c47a10` 已改为仅加该列的可选脚本，不建新表、不跨表全量回填、不删表，降级保留新增列和数据。发现旧方案遗留的 `usp_versions` 时，门禁及手工脚本均中止，须备份并人工对账，不自动覆盖或丢弃。部署与代码回退均不依赖 Alembic 自动执行；旧成员表不能设为只读。
- 测试：`backend/tests/test_usp_version_members.py`、`backend/tests/test_usp_version_migration.py`、`backend/tests/test_schema_sync.py`、`deploy/tests/test_schema_artifacts.py` 及既有 USP 前端回归；数据库测试只使用内存 SQLite，未连接或迁移真实数据库。
- 排期新增一个可空 `version_meta` JSON 字段，保存开发周、Release 引用及人工覆盖信息；不新增业务表。可选迁移 `f4c27d91a8b0` 和现有 schema 门禁均仅补列，降级保留数据；新增测试 `test_usp_version_schedule.py`、`test_usp_version_tasks.py` 覆盖周一临界、跨月跨年、幂等、人工优先、补跑与失败回滚。

### 2026-12-10 增量：USP Release 编辑、AI 草稿与可见性

- `usp_release_content.py` 维护版本 Release/tip、乐观 revision、持久化同步意图和不可变审计父链；Markdown 与知识库编辑器共用同一写入口。旧号兼容、人工改号及周排期保留内容与链头，周期任务恢复中断发布，不需要新的 Release 业务表。
- `usp_release_ai.py` 仅从人工选择且重新鉴权的系统工单生成草稿，不修改数据库或发布文件。前端 Release 编辑器保留过期/同步失败草稿，显示公开警告、实际编辑人/时间及历史对比。
- `core/usp_access.py` 与 `api/usp_scope.py` 实施产品范围授权；用户管理设置 nullable `users.usp_product_visible`，默认只对智能规划研究院在职用户开放。Dashboard 与两套路由使用相同有效权限；后端每次重新校验数据库状态，不能借产品可见性打开整个知识库。
- 本节更新前述仅登录读取和只读 Release 的旧规则；人员/文档 GET 不创建版本，Release GET 可同步已有版本的外部文件变更和审计，不自动创建版本。部署新增用户可空列，并持久化/备份内部快照目录；具体说明见 `docs/usp-release-editing.md`。

### 2026-12-04 增量：题目审核工单奖金

- 整篇题目提交入口增加 `reward_amount`（整数分，默认0），存储在现有 `tasks.metadata_info`，追加题目不覆盖奖金；无新增表、字段或数据迁移。
- `learning_reviews.py` 在审核通过的同一事务中调用 `RewardService.grant_batch(auto_commit=False)`，奖励来源为 `learning_review`、来源ID为工单号、角色为 `assignee`，支付身份使用最终接单人的有效微信OpenID。复用奖励唯一索引、全局财务策略和提现规则，驳回/取消不发奖金，旧单不追溯。
- 新增登录可用且受当前接单人权限保护的 `GET /api/tasks/learning/reviews/{task_id}/reviewers` 和 `POST /api/tasks/learning/reviews/{task_id}/reassign`；转派复用审核行锁和修订校验，保留奖金并刷新快照。通用工单编辑/改派接口禁止改动审核接单人。
- 提交对话框以元配置奖金，专用审核详情的奖金区域仅展示金额，顶部提供「转派工单」入口；实际奖励状态统一在奖励管理查看，该页支持「题目审核奖励」来源及工单/收款人展示。回归见 `backend/tests/test_learning_review_bonus.py` 和相关 learning / reward 前端测试。
- 支付服务仅对 `learning_review` 在新建支付单前重新解析用户绑定OpenID，调度器允许此来源的旧空OpenID记录进入同一校验；未绑定不支付，之后绑定可以领取，已有有效支付单复用及其他奖励来源逻辑保持不变。

### 2026-12-02 增量：按文章整单审核与题目集合维护

- `learning_reviews.py` 使用 `kind=learning_article_review`、`schema_version=2` 和 `question_revisions/review_revision` 管理文章级活动工单；文章锁内聚合当前版本待审题目，整单决定、追加成员和集合编辑复用同一服务。题目及答案快照仍仅存受限 `learning_audits`，旧单题历史保持兼容，不新增表或字段。
- 后台新增文章提交审核、手动新增题目和逻辑删除接口；后台修改待审题目同步原工单，不丢失指派。文章改版在整单校验后重绑全部成员，仅本单外旧题失效；通过不自动启用。
- 审核详情与后台共用 `ArticleReading`、`QuestionPresentation`、`ArticleFields`、`QuestionFields`；文章在前，草稿允许先保存主题再AI提炼，确认文章版本及审核内文章编辑执行五项完整性校验。知识点和题目可手动增删，题库按文章展示审核操作。题目 `review_status` 在模型及建表迁移中均为 `VARCHAR(24)`，无枚举或状态CHECK约束，逻辑删除状态 `deleted` 无需新增枚举迁移。通用工单详情兼容新旧 `kind` 并转向专用审核路由。
- 显式存量服务为 `backend/app/services/learning_review_migration.py`，CLI为 `backend/scripts/migrate_learning_reviews.py`，默认预演、`--apply` 才写入。2026-12-03修订：所有旧版待处理工单不分派单状态统一驳回，旧待审题目退回待修改，不合并或复用旧单；重新按文章提交时创建新单。保留历史记录及审计，逐篇事务、幂等、失败回滚；未对真实数据库执行。
- 回归新增 `backend/tests/test_learning_article_review.py`、`backend/tests/test_learning_review_migration_cli.py`、`frontend/src/pages/learning/__tests__/LearningArticleReview.test.tsx` 和任务审核路由测试，并扩展原有学习模块测试。详细设计、验收和部署顺序见 `docs/PRODUCT/出题功能.md` 第17节。

### 2026-11-27 增量：题目审核工单接入学习任务

- 后台「题库维护 → 提交审核」增加可选审核人弹窗，`GET /api/admin/learning/reviewers` 返回全量在职用户的轻量信息及部门，不依赖用户管理权限。`QuestionAction.reviewer_id` 为空表示自动派单。
- 共享逻辑位于 `backend/app/services/learning_reviews.py`：复用 `tasks`、`task_operation_logs` 和现有 Assigner Worker 发布入口，不新增表或迁移；题目状态和审核工单原子创建，派单/通知在提交之后执行。保持共享服务在中立层，避免后台管理和任务模块循环导入。
- 新增 `/api/tasks/learning/reviews`、`/{task_id}`、`/{task_id}/decision`、`/{task_id}/content`；列表仅当前审核人可见，详情按提交人/当前审核人授权。审核工单归工单任务，详情路由为 `/tasks/reviews/:taskId`，兼容历史 `/tasks/learning/reviews/:taskId`；普通工单/通知详情自动转入专用审核页。学习任务不再嵌入审核列表。
- 审核人可直接通过或编辑题目和脱敏文章，双修订号防覆盖。文章编辑创建新版本并使其他题目及审核失效，当前工单保留并重新绑定新快照；审核结果关闭工单，通过不自动启用题目。历史/编辑快照取自受限 `LearningAudit`，通用工单接口不能改审核关联元数据或直接完成审核。
- `/api/tasks/learning/question-count` 仅统计启用文章当前版本的已审核且启用题目。`MainLayout` 统一轮询工单与题目计数，通过 `TaskCountsContext` 向两个分类入口共享，`TaskCategoryTabs` 显示各自角标；底部系统任务角标为两类总和，学习审核单只在工单侧计一次。

### 2026-11-20 增量：后台题目生成与知识点维护

- 新入口为「后台管理 → 其他 → 运营与数据 → 题目生成」，实际路由在 `frontend/src/main.tsx` 注册 `/admin/question-generation`；页面及编辑、选材、审核、开卷预览组件位于 `frontend/src/pages/admin/learning/`，请求封装位于 `frontend/src/api/learning.ts`。
- 新增 `/api/admin/learning/*`：多来源脱敏、AI文章候选及显式采用、草稿保存、人工确认不可变版本、基于版本生成题目、题目编辑/审核/启停、列表与后台模拟答题。路由在 `backend/app/modules/admin/api/learning.py`，业务和内容校验在 `backend/app/modules/admin/services/learning_service.py`、`learning_content.py`。
- 题目生成选材和知识沉淀审核页的相似工单推荐共用 `backend/app/services/similar_tickets.py`；共享检索与结果过滤置于中立服务层，避免后台管理与用户学习模块初始化时循环导入。
- 独立ORM为 `backend/app/models/learning.py`，新增 `learning_articles`、`learning_article_versions`、`learning_questions`、`learning_generations`、`learning_audits` 五张表；来源和审核内容分别保存在版本JSON和审计快照中，不复用现有 `KnowledgePublication`。
- 管理权限为 `frontend:admin:learning:manage`。迁移 `b5d9f307ca12` 接在 `a4c8e2f6b901` 后，新增表及权限；本轮只做隔离迁移测试，没有对真实环境执行。AI复用现有 `LLM_*` 配置。
- 测试位于 `backend/tests/test_learning.py`、`frontend/src/pages/admin/learning/__tests__/learning.test.tsx`、`frontend/src/api/__tests__/learning.test.ts`，并扩展入口与真实路由回归。明确不接入系统任务、正式用户学习记录或通知分发；首版细粒度权限及批量/去重增强项见 `docs/PRODUCT/出题功能.md` 第16节。

### 2026-10-29 增量：用户奖励展示口径统一

- 奖励记录页移除原 `pending` 筛选，将原 `withdrawing` 筛选和奖励状态文案统一展示为“待提现”；首页及奖励页顶部均使用 `GET /api/wxpay/rewards/stats` 返回的 `withdrawing_amount/withdrawing_count`，按当前用户全量记录汇总，不受列表分页影响。
- 汇总接口保留原 `pending_amount/pending_count/withdrawn_amount` 含义，仅增加只读统计字段。原 `pending` 记录仍可在“全部”列表查看并按既有逻辑提现；财务审核、后台状态、转账确认、微信回调及轮询逻辑均不变，无数据库表、字段或迁移变更。

### 2026-10-21 增量：提问榜与解答榜独立排名

- 最佳提问人按有效沉淀工单的提问数量排名，最佳解答人按解答数量排名；各榜仅收录对应角色贡献者，同数量按本角色工单有效获赞数排序。继续使用有效知识发布、报告通过及财务闭环后的工单归档状态，不增加必须提现的条件，不修改财务、奖励入账或支付流程。
- `GET /api/admin/knowledge/rankings` 新增 `role=all/questioner/answerer`，默认仍为综合榜；`overview` 保留综合 `top_three`，新增 `top_questioners` 和 `top_answerers`。独立角色榜不复用或改写综合冻结快照，不产生分类奖金，不新增表、字段或迁移。
- `KnowledgeCenter` 的角色前三预览和前十列表使用独立榜单，只展示本榜名次及数量，不再展示综合名次或另一角色数量；缓存键包含月份及角色，切换角色重新取数。首页综合卡片、原卡片样式和人员工单详情保持不变。

### 2026-10-20 增量：知识榜数量展示与实际已获奖励

- `KnowledgeRankCard` 的综合/提问/解答预览改为对应数量，不显示金额；`KnowledgeCenter` 完整人员榜与 `KnowledgeContributorPage` 展示提问、解答及实际已获金额。标语更新为“让每一次问题的解决，都沉淀为知识。”，问题榜单更名为知识榜单。
- `knowledge_service.public_rankings` 在原排名上投影 `earned_reward_fen`：按提问月汇总实际财务通过的提问/解答奖励和当月月榜奖励，包含未提现、提现中、已到账和曾入账后过期的记录，排除待审/驳回/其他奖励；不修改冻结快照、内部预计奖金或发奖逻辑。月榜来源ID生成与原发奖服务共用同一函数，无表结构变更。
- `KnowledgeQuestionCard` 的空白、摘要、价值点与人员区域可直接打开原归档详情，保留键盘查看入口、独立点赞和返回列表上下文；不改变原访问权限。

### 2026-10-19 增量：知识沉淀按提问时间统计

- 活动内部统计起点扩展为北京时间2026-08-01 00:00，支持8—12月；公开知识仍须满足有效归档及审核通过条件，财务流程与奖励逻辑不变。
- `knowledge_service.eligible_publications`、人员贡献、问题列表及后台兼容统计接口统一用 `tasks.created_at` 归属月份；时间排序及公开列表/详情展示提问时间，API新增 `created_at`，`archived_at`/`first_approved_at` 仍表示真实首次有效归档时间。旧 `sort=archived_at` 保留请求兼容，时间排序统一按提问时间。
- 前端榜单与人员贡献页支持8—12月切换，保持原卡片布局与样式；无数据库结构变更，不自动回填发布记录、重算已冻结或已发奖快照、补发奖励。

### 2026-10-16 增量：内容审核接入既有财务审核

- `backend/app/modules/wxpay/archive_finance.py` 复用 `reward_record` 的 `source_type=task_archive`、`source_id=工单ID` 及 `reporter/assignee/reviewer` 三个角色；幂等键沿用已有唯一约束，不新增表、字段或迁移。
- 内容审核通过后报告 `approved`、工单保持 `archiving`，三条奖励为 `pending_audit`。现有奖励管理财务批量通过/驳回接口按工单整体处理；自动通过接口排除闭环奖励。财务通过时三方 `pending` 入账、工单 `archived` 和知识发布同事务完成；贡献月份现按提问时间确定（见2026-10-19增量）。
- 原“后台管理 → 运营与数据 → 奖励管理 → 待财务审核”中可查看工单、报告、审核意见和价值点；详情接口 `GET /api/wxpay/admin/archive-finance/{task_id}` 复用财务审核权限，匿名评审入口和原卡片样式不变。
- 存量归档和资金记录不自动回填或重发；未启用或未正确设置三方 `task_archive` 奖励配置时，内容审核提交返回明确错误，不落入无奖励的半闭环。

### 2026-10-22 增量：两个知识榜单向全部登录用户可见

- `Dashboard` 直接展示知识贡献榜及高价值问题榜单的标题、卡片和“详细榜单 / 所有问题”入口，`KnowledgeContributionCard` 移除独立角色标记门槛；无角色、未配置展示权限或角色加载失败均不再隐藏公开入口。原卡片结构、样式、位置和导航保持不变。
- `PermissionService.get_user_with_roles` 对存在的用户返回 `can_view_knowledge_contribution: true`，用户详情响应也默认true，兼容仍读取该字段的客户端；前端认证状态仍保留该字段，但两张卡片不再以其作为展示条件。旧 `frontend:admin:knowledge:show` 权限记录及角色关联保留兼容，设置变化不再影响公开榜单，不自动修改或补授权。
- 入口继续位于 `AuthGuard` 登录保护之内，知识与高价值问题接口仍要求有效登录。`can_manage_knowledge_challenges`、高价值问题发布/状态/结果管理、匿名评审、财务审核及支付权限不变；普通用户可浏览和按原规则点赞、讨论、解答，不因此获得管理权限。
- 无数据库表、字段或迁移变更，不重写既有奖励、结算或角色权限数据。

### 2026-10-16 增量：知识榜单每日点赞限额

- `knowledge_service.set_like` 按北京时间自然日限制每位用户每天成功点赞5个不同问题，超额返回429；同题重试/重赞不重复占额，取消不返还名额，旧日有效点赞不占当天名额。复用 `knowledge_like_events` 统计，不新增表或迁移。
- 点赞请求的第一次数据库读取即对规范用户行执行 `FOR UPDATE`，在现有每请求独立会话中先串行化同一用户的跨题请求，再建立一致性读快照及统计额度；限额校验在写入点赞状态/事件之前完成，取消保持可用。
- 2026-10-21调整：首页卡片与榜单顶部不再常驻展示点赞限制，保留原榜单样式与统计说明；仅在尝试超额点赞、后端返回429时由 `KnowledgeLikeButton` 弹出错误提示，额度内点赞不提醒。后端额度、幂等/取消、北京时间日界、身份归并、请求并发及API回归保持不变，前端覆盖无常驻文案、正常点赞不提醒及列表/详情超额提示。

### 2026-10-16 增量：移除异常观察与月度结算界面

- 激励方式改由专门入口说明：知识首页卡片、榜单总览、知识列表和人员榜不再展示奖金规则、叠加领奖、核验/发放或结算状态提示，也不直接展示后端 `rule_notice`。保留原有头像、名次、贡献/获赞数据和奖金数额；删除无用的结算状态文案映射，未新增专门提醒入口或占位文案。
- 知识榜单总览及三个完整榜单页均移除“异常观察与月度结算”展开入口，管理员也不再显示。删除 `KnowledgeRiskPanel.tsx`、对应前端风险/结算API封装和专用样式。
- 月度综合榜、前三/前十、预计奖金、公开知识、点赞、讨论和匿名评审保持不变；不删除既有奖励或结算数据，后端受限接口仅保留兼容，前端不再调用，也不因此自动发奖。本次不涉及数据库迁移或后端重启。

### 2026-10-15 增量：知识贡献榜与匿名审核

- 前端：`frontend/src/pages/admin/KnowledgeContributionCard.tsx` 位于后台首页用户头像/名字下方、工单数据看板之前；“知识贡献榜”标题复用看板的 `SectionTitle`。`KnowledgeRankCard` 统一横向榜单卡片：左侧榜单标识、右侧前三行。`KnowledgeCenter` 默认展示知识榜单、最佳提问人榜、最佳解答人榜三个预览模块，点击进入完整列表；两个用户模块按各自角色独立展示前三和前十，首页保留综合月榜，月份及问题排序保留在URL中。`KnowledgeQuestionDetail`、`KnowledgeReviewPage` 负责公开问题与匿名审核。实际路由注册在 `frontend/src/main.tsx`，样式复用 `mac-card` 与现有颜色变量。
- 后端：`modules/admin/api/knowledge.py` 提供登录用户开放的读/点赞接口和受限的风险/结算接口；`knowledge_service.py` 负责活动资格、发布投影、综合月榜与点赞截止口径；`knowledge_settlement.py` 负责修订快照、核验与现有奖励服务入账。
- 审核复用 `Task` / `ArchiveReport`；`modules/tasks/services/knowledge_review.py` 提供匿名投影、本人意见及原始任务读取限制。报告审批要求意见、价值点、revision及当前指定审核人身份校验；前置派审成功后不因提单人、接单人或报告作者同人而再次拦截，派审失败仍不允许提交，原候选回避优先策略与财务流程不变。AI初稿与手写模板同步为八章节。
- 新模型集中在 `backend/app/models/knowledge.py`：`knowledge_publications`、`knowledge_question_likes`、`knowledge_like_events`、`archive_review_decisions`、`knowledge_settlements`、`knowledge_discussions`；扩展 `archive_reports.value_point`。迁移链为 `b8c1d4e7f203 → c9d2e5f8a104 → d0e3f6a9b215`；2026-10-15 已对本机 dev 的 `127.0.0.1:3306/helpdesk` 执行增量迁移，生产及其他环境仍需独立执行。
- 知识列表使用 `KnowledgeQuestionCard`，列表右侧及详情均可点赞；`KnowledgeDiscussion` 通过独立讨论接口展示公开知识讨论，不复用原工单内部评论。人员完整榜采用前十名三列头像网格，`KnowledgeContributorPage` 提供当月公开归档工单及提单/接单筛选；人员归属沿用首次有效发布记录。
- 评审工作台在榜单总览提供直接入口。平台指定名单人员即使尚无任务也能看到；历史分配人员及管理员可进入，但只能查看/处理本人被分配的报告及本人意见。名单、队列、历史、审批和匿名访问限制统一匹配用户ID/账号/OpenID，待审任务不按活动月份过滤；本机当前有效审核名单为空，须在开发者模式的归档审核面板配置后才能派审。
- 结算来源 `knowledge_monthly` 与其他奖项分离，可叠加；本次不新增每题6元或优质问题金额未定的结算。管理权限为admin或 `backend:knowledge_incentive:manage`，微信到账仍通过已有提现链路。
- 完整范围、待定规则和隔离验证记录见 `docs/PRODUCT/后台知识贡献榜与匿名审核实现方案.md` 第10节。

**OpenRobotService**（公共实例：**「摇人吧」**）是面向工业移动机器人（AGV/AMR）项目交付场景的微信服务号平台：现场遇到问题 → 微信里 AI 咨询 / 提交工单 → 自动派给对应工程师 / 项目经理 → 工单内协作讨论 → 疑难一键上报 → 闭环解决，并把处理经验沉淀进知识库。

不仅是一个工单系统，还覆盖**项目交付管理**（项目 / 风险 / 日报 / 授权 / 人员画像）与**机器人运行数据**（USP 调度平台上传统计），由 **AI 沿"需求 / 供给 / 管理"三视角全流程参与**，配合**专业知识库（RAG）**提升响应效率。

代码形态：**前后端分离 + AI 独立服务**的单体仓库，三个独立服务：

| 服务 | 入口 | 端口 | 职责 |
|------|------|------|------|
| 业务后端 | `backend/main.py` | 8400 | `/api/auth \| admin \| tasks \| call \| wechat \| tasks/sources` |
| AI 服务 | `ai/run.py` | 8401 | `/api/ai/*`（问答 / 对话 / 记忆 / 任务 Agent / 企业微信 / 数据分析） |
| 前端 | `frontend/` | 5173（dev） | React H5（微信内打开），`/api/*` 经 nginx/vite 代理分流到两个后端 |

---

## 二、顶层目录结构

```
OpenRobotService/
├── backend/           # 业务后端（FastAPI 单体，Python 3.11+ / MySQL 8）
├── frontend/          # 前端（Vite 7 + React 19 + TS 5.9 strict + TDesign Mobile 0.23）
├── ai/                # AI 独立服务（FastAPI @8401：三视角 Agent + RAG + 会话记忆）
├── automation/        # 数据驱动自动化测试平台（Excel 用例 + Mock 后端 + pytest）
├── dags/              # Airflow DAG（工单截止预警 + 逾期通知）
├── deploy/            # 部署配置（nginx 按环境前缀分发）
├── scripts/           # 运维/迁移脚本（用户导入、时区迁移、DB 初始化）
├── docs/              # 文档中心（产品 / 架构 / 设计 / 方案）
├── app/  co/          # 边缘目录（app/kb 等，非核心）
└── README.md          # 项目入口说明（产品 + 快速开始）
```

---

## 三、后端 `backend/`（FastAPI 业务后端）

### 3.1 技术栈

| 类别 | 选型 |
|---|---|
| Web 框架 | FastAPI 0.111 + Uvicorn（`main.py` 仅 `uvicorn.run("app:app", port=8400)`） |
| ORM / DB | SQLAlchemy 2.0（同步 pymysql；异步 asyncmy 缺失时回退 aiomysql）+ MySQL 8（≥8.0.14） |
| 迁移 | Alembic（URL 由 `env.py` 从 `settings.DB_CONFIG` 注入） |
| 缓存/队列 | Redis（缓存 + Celery broker/backend）· Celery 5.6 |
| 对象存储 | MinIO（主）+ 阿里云 OSS |
| AI | OpenAI SDK 指向 DeepSeek/Qwen/GLM/SiliconFlow 兼容接口；MQTT 备用通道 |
| 全文检索 | Meilisearch（`MEILI_ENABLED=False` 时降级 ilike） |
| 消息 | 微信公众平台 API（access_token / 菜单 / 标签 / 模板消息 / 加解密） |
| 认证 | JWT（python-jose）+ passlib（pbkdf2_sha256），RBAC |
| 外部集成 | 禅道（Zentao）任务源适配器，插件化设计 |

### 3.2 分层架构

```
backend/
├── main.py                 # 进程入口
├── app/__init__.py         # ★ FastAPI app 实例 + 路由装配 + 启动事件（CORS 唯一中间件）
├── app/core/               # 基础设施层
│   ├── config.py           #   pydantic-settings 单例 settings（APP_ENV=production 强制校验）
│   ├── db.py               #   同步/异步 engine + 会话工厂 + get_db()
│   ├── database.py         #   DatabaseManager 门面 + init_users_db()（导入即 create_all 兜底）
│   ├── security.py         #   JWT 签发/校验 + 密码哈希
│   ├── auth_service.py     #   AuthService（login/refresh/me）
│   ├── auth_routes.py      #   /auth 路由 + 核心鉴权依赖 require_permission()
│   └── middleware/         #   timing.py（未注册）
├── app/models/             # ★ 全项目唯一 ORM 定义点（单一 Base.metadata）
│   ├── base.py             #   declarative_base()
│   ├── identity.py         #   users / roles / permissions / role_permissions / user_project_roles
│   ├── delivery.py         #   project / risk / project_daily_report / project_license + 采集表
│   ├── task.py             #   tasks / task_comments（+ task_comment_read 已读游标）
│   ├── task_dispatch_log.py#   task_dispatch_log（派单/重派日志）
│   ├── conversation.py     #   conversations / messages
│   ├── ticket.py           #   工单模型（兼容旧版）
│   ├── module_tree.py      #   产品→界面→功能 模块树（module_trees）
│   ├── module_tree_node.py #   功能节点（module_tree_nodes）
│   ├── module_tree_edit.py #   模块树协同编辑审批单
│   ├── organization.py     #   公司/部门组织架构（companies / departments）
│   └── resource.py         #   resources / resource_folders
├── app/schemas/            # 顶层 Pydantic 模型
├── app/services/           # 跨模块共享服务
│   ├── identity_service.py #   用户/角色/权限/项目 CRUD（db_manager 真实后端）
│   ├── permission_service.py # 角色权限聚合 → projectPermissions
│   ├── user_service.py     #   带 600s 内存缓存的用户查询
│   ├── redispatch_tip_service.py # 重派说明（派单说明气泡）服务
│   ├── logging.py / hmac_utils.py
├── app/utils/              # minio_client / notification_utils(MQTT+模板消息) / image_processor / data_utils / oss_client / database_init / migrate_org_data
├── app/modules/            # ★ 三大业务模块（垂直切分，api→services→schemas 三层）
│   ├── admin/              #   后台管理
│   ├── tasks/              #   系统任务收件箱
│   └── call/               #   我要摇人
├── app/integrations/       # 外部任务源集成（禅道，插件化）
├── app/wechat/             # 微信公众号外壳（OAuth/消息回调/菜单/标签/通知/JS-SDK）
├── alembic/                # 迁移（0001_baseline、wave2 ticket→task、task_source…）
├── dags/                   # ai_summarize_dag.py（AI 日报/周报总结 DAG）
├── tests/                  # pytest 集成测试
└── requirements.txt
```

### 3.3 三大业务模块速览

| 模块 | 视角 | 路由前缀 | 核心路由 | 主要 Service |
|---|---|---|---|---|
| `modules/admin` | 管理 | `/api/admin` | projects / risks / daily-reports / dashboard / export / users / roles / permissions / resource-manager / tickets（代理 AI）/ transport-efficiency / module-tree（+WS 协同编辑）/ data / user | AuthService、ProjectService、RiskService、DailyReportService、PermissionChecker、ResourceService、RedispatchTipService |
| `modules/tasks` | 供给（处理方） | `/api/tasks` | task CRUD + 状态机/派单 + comments/attachments + assignable-users + Celery 异步 + 评论实时 WebSocket（`/{id}/ws` 发布-订阅，presence/typing/read_receipt/task.updated） | TicketService、TaskService（异步） |
| `modules/call` | 需求（请求方） | `/api/call` | qa（AI 问答）/ conversations / messages / my-tasks / diagnosis / attachment（代理下载） | **ModelService（AI 核心）**、ConversationService、MessageService |
| `integrations` | 外部集成 | `/api/tasks/sources` | 任务源列表、映射配置 | Engine、Registry、ZentaoAdapter |
| `wechat` | 微信入口 | `/api/wechat` | OAuth 登录、消息回调、菜单/标签、通知、JS-SDK | WechatService、AuthService、DataService、PermissionService、ProjectTicketService、AiService |

### 3.4 关键业务功能（2026-08 新增亮点）

- **高价值问题（2026-10-20，代码已实现，未执行目标环境迁移/部署）**：`modules/admin/services/knowledge_challenge.py` 与独立API支持平台直接发布、可选关联工单、匿名答题、独立草稿及版本、问题/答案点赞、管理员状态与结果纠正。`knowledge_challenge_tasks.py` 随后端启动，每60秒扫描持久化到期问题，按答案有效赞、首次提交时间、ID确定唯一最佳并保存截止快照；失败重试，重复扫描不重复奖励。专项来源 `knowledge_challenge`、来源ID为问题ID，调用既有奖励服务进入原奖励管理，不更改财务审核及支付模块。
- **共享问题点赞额度**：`knowledge_like_quota.py` 在真实用户行锁内合计普通工单与独立问题的当日事件，统一每天5题；工单关联入口共享同题点赞事实。答案独立每天5条，不能自赞。`KNOWLEDGE_CHALLENGES_ENABLED=false` 停止新参与及自动结算，历史只读和原财务处理保留。

- **智能派单 / 重派（dispatch）**：`task_dispatch_log` 落派单日志；AI 端 Assigner（`ai/agents/AiDiagnosisPlatform/assigner.py`）精排推荐候选（倾向人/对接人保底 0.8 分、职级轻微打折），重派候选默认展示全部用户 + 画像，精排推荐仅含真有精排分者；派单说明（`redispatch_tip_service.py`）仅提单人可见。
- **模块树协同编辑（module-tree）**：产品→界面→功能树管理（`module_tree_ws.py` 提供 WebSocket 协同），编辑审批单（批准/驳回）、按行 id 并发安全的新增/更新/删除、各产品树版本哈希（乐观锁基准）+ 功能级冲突基准哈希。AI 派单据此选择召回目标（保存模块树/用户画像后调用 `/api/ai/assigner/reload` 热更新）。
- **搬运效率分析（transport-efficiency）**：Excel/JSON 导入搬运效率数据、按项目某日查询、历史数据访问。
- **组织架构（organization）**：公司 / 部门（organizations 相关接口），人员画像（DepartmentProfileManager / 工程师画像，供派单精排）。
- **工单截止预警 + 逾期通知**：`dags/notification_dag.py`（Airflow，每小时）：临期 24~25h / 60~120min 两次预警（模板 9），逾期按天升级通知受理人 + 上级（模板 6），无状态无去重文件、整点窗口天然去重。
- **AI 日报总结**：`backend/dags/ai_summarize_dag.py` 调 AI 服务生成日报/周报。

### 3.5 数据模型（约 24 张表，分 7 域）

| 域 | 表 | 来源 |
|---|---|---|
| 身份与权限 | users / roles / permissions / role_permissions / user_project_roles（含 report_to_id 汇报链） | AAS |
| 项目交付 | project / risk / project_daily_report / project_license / realtime_data / history_data / collection_data | DAS |
| 任务工单 | tasks / task_comments / task_comment_read | HelpDesk（ticket 升格） |
| 派单日志 | task_dispatch_log | 智能派单/重派 |
| 咨询对话 | conversations / messages | AI 问询 |
| 模块树 | module_trees / module_tree_nodes / module_tree_edits（审批单） | 派单知识底座 |
| 组织/资源 | companies / departments / resources / resource_folders | 组织架构 / resource_manager |
| 高价值问题（2026-10-20增量） | knowledge_challenges / knowledge_challenge_answers / knowledge_challenge_likes / knowledge_challenge_like_events / knowledge_challenge_audits | 独立ORM `knowledge_challenge.py`；迁移 `e1f4a7b0c326`，未在目标库执行 |

### 3.6 核心设计要点与工程债

设计要点：单一 ORM 归属（`models/base.py`）、RBAC 逐路由鉴权（`require_permission(perm, project_id)` 支持 admin 直通与 `resource:*` 通配）、任务状态机（`TaskStatus` 枚举 + `ALLOWED_TRANSITIONS`）、双 token（access 30min / refresh 7day）、外部任务源插件化（`TASK_SOURCES_ENABLED`）、通知线程池异步（MQTT + 微信模板消息）、评论区实时 WebSocket。

工程债（详见 `backend/CODEBASE_OVERVIEW.md` §9，部分已改善）：建表双轨（create_all 与 Alembic 并行）、全局 JWT 中间件未启用（靠逐路由 Depends）、shim 层冗余、重复实现（密码哈希/日志）、`setup_logging()` 未被调用、AI 配置新旧双套（AI_* / LLM_*）。

---

## 四、前端 `frontend/`（React H5）

### 4.1 技术栈与命令

Vite 7 + React 19 + TS 5.9（strict）+ TDesign Mobile React 0.23 + React Router v7 + Zustand 5 + ECharts 6 + lucide-react + vitest（jsdom + Testing Library）。

```bash
npm run dev            # localhost:5173，/api 代理（/api/ai/*→8401，其余→8400）
npm run build          # tsc -b + Vite 生产构建（vendor 拆分）
npm run build:test     # base='/t/app/'（配合 nginx /t/* 分发）
npm run build:prod     # base='/p/app/'（配合 nginx /p/* 分发）
npm run test           # Vitest
```

### 4.2 路由架构

```
/login, /no-permission                          # 无守卫
/app  → AuthGuard > MainLayout（底部三 Tab）
  ├─ /app/call            → CallView      （我要摇人）
  ├─ /app/call/history    → HistoryTicketsPage（历史工单列表，独立路由）
  ├─ /app/call/ticket/:id → TicketDetailPage（历史工单详情，全屏）
  ├─ /app/tasks           → TasksView     （系统任务）
  ├─ /app/tasks/:id       → TasksView（直接打开工单详情）
  └─ /app/admin           → AdminView（入口卡片网格）
       └─ AdminLayout（Navbar + ☰ 抽屉菜单）→ 40+ 个管理子页
旧路由（/、/home、/call、/tasks、/admin/*、*）全部 Navigate 重定向到 /app/call。
```

### 4.3 三大视角页面构成

- **CallView（我要摇人）**：上 `ChatPanel`（AI 对话，SSE 流式）+ 下 `HistoryTickets`（我提交的工单，虚拟滚动）；历史工单列表/详情为独立路由页。
- **TasksView（系统任务）**：上 `ChatPanel compact` + 下工单卡片列表（搜索/状态筛选/分页）+ Popup 工单详情（催办/修改/讨论/升级上报/重派）；`TicketDetailPage` 全屏详情（含 DiscussionPanel 评论区、WS 实时）。
- **AdminView（后台管理）**：按角色渲染入口卡片，40+ 管理页。

### 4.4 API 层（`src/config/api.ts` 五服务）

| 服务 | BASE_URL | 说明 |
|------|----------|------|
| AUTH | `${API_ROOT}/auth` | 登录/注册/刷新/用户信息 |
| CALL | `${API_ROOT}/call` | AI 对话/会话/消息/我的任务（业务后端侧） |
| AI | `${API_ROOT}/ai` | 诊断 Agent / LLM / 记忆（AI 服务 @8401） |
| TASKS | `${API_ROOT}/tasks` | 工单 CRUD/评论/附件/状态流转/WS |
| ADMIN | `${API_ROOT}/admin` | 项目/风险/日报/用户/角色/权限/资源/模块树/搬运效率 |

`src/api/client.ts`：通用 fetch 封装（GET 5 分钟缓存、401 自动刷新 pub-sub 防并发、500+ 重试 2 次指数退避、30s 超时、统一 ApiError）；`src/api/ai.ts`：SSE 流式（fetch + ReadableStream，不走 client.ts）；`src/api/ws.ts`：评论实时 WebSocket 封装。

### 4.5 状态管理（两个全局 store，不再新增）

- `stores/auth.ts`：isLoggedIn/username/token/isAdmin/roles，URL token 提取在 RouterProvider 渲染前（防旧路由重定向丢 query）。
- `stores/workbench.ts`：三视角联动中枢——`ticketDraft`（Call→Tasks）、`chatContext`（Tasks→Call）、`selectedTicketId`、`tasksRefreshKey`、`activeTab`；统一入口 `goToTab(tab, payload)`，消费型字段 `consumeXxx()`。
- `stores/dashboardCache.ts`：后台看板数据缓存。

### 4.6 关键共享组件（`src/shared/`）

- `ChatPanel.tsx`：可复用 AI 对话面板（SSE 流式、点赞点踩、语音、上传拍照、转工单二次确认弹窗、对话历史 DB 持久化、流式断连恢复轮询）。
- `MarkdownRenderer.tsx`：GFM 解析（stripCodeFences → preprocessMediaUrls → react-markdown）+ AuthImage Bearer 鉴权图片 + MdErrorBoundary 兜底。
- `AttachmentViewer.tsx`：统一附件预览（图片灯箱 / PDF iframe / Markdown 渲染 / 微信 JS-SDK 原生预览，防 XSS）。
- `DiscussionPanel.tsx`：评论区（气泡、@U老师、附件、WS 实时、已读回执）。
- `TitleEllipsis.tsx`（标题折叠/展开）、`ImageLightbox.tsx`（图片灯箱）、`SafeHtml.tsx`（dompurify）、`RedispatchCandidateList.tsx`（重派候选列表）、`ProjectSelect/UserSelect/UserAvatarMenu/SubscriptionReminder/PullToRefresh/EmojiPicker` 等 31 个组件。
- Hooks：`useTaskCommentsWS`（评论 WS）、`useInertiaScroll`（类 GSAP 惯性滚动）、`usePointerDragToDrop`、`useSubscriptionCheck`、`useHorizontalScroll`。
- 工具：`time.ts`（后端时间解析统一入口：`parseBackendDate/parseBackendDayjs/formatBackendTime`，**禁止直接 `new Date(str)`**）、`deadline.ts`、`authGuard.tsx`（微信 OAuth 跳转 + state 编码回跳）、`wechatJsSdk.ts`、`imageCompress.ts`、`userIdentity.ts`、`ticketFilters.ts`、`projectLifecycle.ts`、`settlement.ts` 等。

### 4.7 工程约定

路径别名 `@/` → `src/`；页面 `export default function` + `React.lazy` 懒加载；`AuthGuard` 仅包裹 `/app`；lint 以 tsc 为准（`no-explicit-any` 为 error）；TDesign 变量已映射到马卡龙设计系统（oklch token + 蒂芙尼蓝主色）；构建 `manualChunks` 拆 echarts/tdesign/react。

---

## 五、AI 服务 `ai/`（FastAPI @8401，挂载 `/api/ai/*`）

### 5.1 服务总览

| 前缀 | 功能 | 说明 |
|------|------|------|
| `/api/ai/qa/*` | 诊断问答 Agent | 统一问答、SSE 流式、工单生成/确认/草稿、附件上传、健康检查 |
| `/api/ai/chat/*` | 纯 LLM 对话 | 非流式/流式 |
| `/api/ai/memory/*` | 会话记忆 | 对话历史、待派单列表、历史工单、清除会话 |
| `/api/ai/task/*` | 任务 Agent | 诊断报告（帮我分析）、@U老师 讨论、摘要、提交方案 |
| `/api/ai/wecom/*` | 企业微信集成 | 项目拉取/分页/更新（Smartsheet） |
| `/api/ai/analysis/*` | 数据分析平台 | 数据分析、快速对话、分析类型、日报/周报生成 |
| `/api/ai/assigner/*` | 派单配置 | `reload` 热更新模块树 + 失效画像缓存 |

统一返回 `{code, message, data}`；SSE 事件：`message_created / first_token / token / status / result / title / memory_written / file_saved / vision_* / error / done`（心跳 `: ping` 保活）。

### 5.2 三大 Agent（`ai/agents/`）

| Agent | 文件 | 职责 |
|---|---|---|
| **AiDiagnosisPlatform**（诊断） | `pipeline.py` / `tool_loop.py` / `search_tool.py` / `ticket_tool.py` / `assigner.py` | 对话→检索→诊断→补信息→生成工单草稿→确认入库 全流水线；工具循环（知识库检索 / 工单）；智能派单精排（候选召回 + LLM 打分 + 倾向人/对接人保底） |
| **AiTaskPlatform**（任务助手） | `pipeline.py` / `product_registry.py` | 系统任务侧 AI：诊断报告、讨论、摘要、提交方案；产品注册表 |
| **AiDataAnalysisPlatform**（数据分析） | `agent.py` / `analyzer.py` / `router.py` / `report_generator.py` / `llm_client.py` | 搬运效率等数据分析 + 日报/周报生成 |

### 5.3 核心组件（`ai/core/`）

| 文件 | 职责 |
|---|---|
| `llm.py` / `embed.py` | LLM 多提供商客户端（DeepSeek 等）、Embedding（bge-small-zh-v1.5） |
| `memory.py` / `conversation_store.py` | 会话记忆（Redis 短期 + MySQL conversations/messages 落库） |
| `retrieval.py` / `reranker.py` / `project_matcher.py` | 知识库 RAG 检索 + 重排 + 项目匹配 |
| `task_adapter.py` | AI ticket ↔ backend Task 适配层（字段映射、时间口径、meta 透传） |
| `log_cache.py` / `chat_snapshot.py` | 日志附件稳定缓存目录（根治重复下载解压）、对话快照 |
| `minio_client.py` / `database.py` | 独立 MinIO / 数据库连接（不依赖 backend） |

### 5.4 知识库与集成

- `ingestion/`：知识摄取（FAQ / 操作手册 / 故障排查），`parsers/kb_markdown.py`、`snapshot_manager.py`（快照）、`registry.py`、`ingest_all.py`。
- `kb/`：向量库封装（Qdrant）。
- `integrations/wecom/`：企业微信 Smartsheet 集成（`smartsheet.py` / `token.py` / `types.py` / `user_map`）——项目从企微表格同步，`ensure_user_project_role_by_name` 按角色名关联项目成员。

---

## 六、自动化测试平台 `automation/`

**数据驱动自动化测试框架：Excel 用例 + Mock 后端 + pytest** —— 新增接口测试只需在 Excel 加一行，无需写代码。

```
automation/
├── src/                       # 框架库：runner（数据驱动执行器）/ clients（ApiClient/MySQL/Redis/Qdrant）
│                              #  assertions / fixtures / logger（控制台+Allure）/ mocks（MockBackend httpx.MockTransport）
│                              #  ai_metrics（LLM judge / retrieval recall 等 AI 评估指标）
├── config/                    # 环境隔离：local/ sit/ uat/ 各含 config.yaml
├── tests/                     # 按业务模块：call / tasks / admin / auth / ai
├── testdata/cases/            # Excel 测试用例（数据驱动核心）
├── references/                # 原始文档库（PRD / 接口文档 / 用例）
├── scripts/ ci/ docker/ docs/ # CLI 工具 / CI 脚本 / 测试容器 / 文档
└── conftest.py                # 跑完自动生成并弹出 Allure 报告
```

另有 `automation/ci_ai_gen/`（AI 生成 CI 用例）。

---

## 七、DAG / 部署 / 脚本

### 7.1 Airflow DAG

| 文件 | 职责 |
|---|---|
| `dags/notification_dag.py` | 工单截止预警 + 逾期通知（每小时；临期 24~25h / 60~120min 两次预警模板 9；逾期按天升级通知受理人+上级模板 6；无状态整点窗口天然去重） |
| `backend/dags/ai_summarize_dag.py` | AI 日报/周报总结 |

### 7.2 部署 `deploy/`

- `deploy/nginx/conf/`：app_gateway 配置，按环境前缀分发——`/t/*`（测试）、`/p/*`（生产），`/api/ai/*` → AI(8401)、其余 `/api/*` → 业务后端(8400)。
- `backend/deploy_redispatch.py`：二次派单感知增强的数据库部署脚本（`_add_col` 幂等，information_schema 检测失效不中断）。

### 7.3 运维脚本 `scripts/`

| 脚本 | 用途 |
|---|---|
| `import_users_from_csv.py` / `delete_duplicate_user_accounts.py` | 用户导入 / 去重 |
| `migrate_task_assigned_to_user_id.py` / `migrate_task_created_by_user_id.py` / `migrate_tz_to_utc.py` | 字段与时区迁移（DB 统一存 naive UTC） |
| `setup_mysql.ps1` / `init_help_manuals.sh` | 环境初始化 / 帮助手册导入 |
| `check.py` / `update_ai_doc.py` | 健康检查 / AI 文档同步 |

---

## 八、文档中心 `docs/`

| 文档 | 内容 |
|---|---|
| `PRODUCT/` | 产品形态（PRODUCT.md）、架构设计蓝图（ARCHITECTURE.md）、搭建部署（SETUP.md）、微信配置（WECHAT.md）、团队分工（TEAM.md）、知识库版产品功能文档、服务号平台手册、兜底双工单方案、转工单统一确认弹窗方案、工单信息补全编辑方案、微信附件预览下载方案、需求流转与版本管理设计方案、usp 诊断知识库、工单确认后对话气泡概览方案 |
| `project_architecture.md` | 测试视角的架构说明 |
| `PRD.md` / `business_rules.md` / `prompt_library.md` / `troubleshooting.md` | 需求 / 业务规则 / 提示词库 / 故障排查 |
| `AiDiagnosisPlatform_agent_flow.md` / `ORS算法模块图.md` / `USP服务器日志自动拉取分析方案.md` | AI Agent 流程 / 算法模块 / USP 日志方案 |
| `实时评论WebSocket设计方案.md` / `讨论区消息转发到微信方案.md` | WS / 微信转发设计 |
| `.claude/SKILLS/代码修改约束/AI代码修改边界Skill.md` / `docs/agents/` | AI 协作规范 / Agent 设计 |
| `CODEBASE_OVERVIEW.md` | 本文档 |

---

## 九、请求流（一次 AI 摇人闭环）

```
微信菜单 → /p/app/call（nginx → frontend）
  → ChatPanel SSE 提问 /api/ai/qa/ask/stream（nginx /p/api/ai/* → AI 8401）
     → AiDiagnosisPlatform.pipeline：检索知识库(ingestion+kb) → LLM 诊断 → 工具循环
     → 生成工单草稿 → 前端「转工单」二次确认弹窗（/api/ai/qa/ticket/confirm）
     → 落库 tasks（AI 侧 task_adapter 写 backend MySQL）
     → 智能派单 assigner（模块树召回 + 画像精排 → task_dispatch_log）
     → 微信模板消息通知受理人 → 前端系统任务处理（讨论 WS 实时、上报升级）
     → 关闭/交付 → 经验回流知识库
```

---

## 十、一句话概括

这是一个**架构设计完整、底座（RBAC + 任务工单 + 微信外壳 + 交付管理 + 禅道集成）已落地、AI 能力（多提供商问答 + RAG 知识库 + 诊断/任务/数据分析三 Agent + 智能派单）持续演进**的多模块单体仓库：业务后端（FastAPI）+ AI 独立服务（FastAPI）+ React H5 前端三服务协作，配套数据驱动自动化测试平台、Airflow 定时任务与 nginx 多环境部署。
