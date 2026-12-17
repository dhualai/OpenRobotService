# USP / ORS 版本文档与 ORS 单表存储

## 功能

- 两套产品的版本文档均支持技术方案和测试文档的新建、上传、Markdown 编辑、正文预览、原件下载及会议纪要 AI 提炼。Bug 单仍在上方 Bug 单区域，不再另设 Bug 文档栏。产品文档的拓扑需求选择保持不变。
- 上传支持 DOCX、可提取文字的 PDF、Markdown、TXT，单文件最多 30MB。扫描 PDF 不做 OCR，无文字时明确报错。
- 上传内容先预览；AI 也只返回草稿。分别点击“采用上传内容”或“采用 AI 草稿”后更新编辑区，最后“保存文档”才修改当前版本正文；取消、失败不覆盖旧正文。
- AI 提炼结论、技术方案或测试范围/用例/结果、决策、影响及待办；不编造负责人或日期，未知项列为待确认。使用已有 LLM 配置，发送和返回经过脱敏；仍需人工检查源材料和草稿。
- 同产品访问权限控制阅读和原件下载；维护/AI 整理需要智库编辑或管理员权限。每份文档显示最后修改人和时间，编辑冲突保留草稿，先载入服务器版本比较再保存。
- 每版最多 30 份技术方案/测试文档、200 份上传来源；单份正文最多 65536 字符且不超过 128 KiB，AI 单次输入最多 50000 字符，版本 JSON 总量最多 4 MiB。超限报错，不静默截断。

## 拓扑技术方案与测试文档（2026-12-17）

- 技术方案和测试文档栏均提供“从拓扑平台选择”，可搜索标题或 ID、多选、移除关联，每类最多 200 份。候选来自当前产品的需求文档及各领域/子拓扑的功能文档，包括升为分组后仍绑定模块的功能，不跨 USP/ORS 回退；纯布局分组及 Release 等导航节点不作为文档候选。
- 只展示当前产品、当前版本已经保存的关联。选择后保存才生效，取消不修改；上传和本地编辑仍独立保留。点击文档打开拓扑原文，只保存来源类型与 ID，不复制正文，不向拓扑回写。
- 页面从当前用户有权访问的拓扑目录解析标题；已删除或不可访问的关联只显示 ID 提示，可在配置时移除。不保存源标题、外部 URL 或正文。绑定模块的分组还通过现有修订记录元数据接口校验可浏览权限，不读取正文；403/404 项不加入候选。目录加载或其他校验失败可重试，不把请求失败当作空目录或允许用残缺目录保存。
- 关联保存在原有 `version_meta.topology_document_links`，结构为 `{"technical":[{"type":"module","id":"..."}],"test":[{"type":"requirement","id":"..."}]}`。USP 与 ORS 仍分别使用各自已有的版本表。本次文档栏更新不新增表/列，不需要数据库迁移；下方迁移步骤仅适用于尚未完成的历史 ORS 独立存储改造。
- `GET /api/admin/{product}/versions/{version}/managed-documents` 增加 `topology_links` 与各类独立的 `topology_revisions`；`PUT .../managed-documents/topology-links` 接收 `kind`、`items`、`revision`。写入沿用文档编辑权限、事务和版本行锁，仅合并当前分类，不覆盖其他文档或 Release 信息。配置冲突返回 409，保留本次选择，先载入最新关联比较再保存。
- 历史 `kind="bug"` 文档在读取时显示为测试文档，保留原 ID、正文、来源和修订，不因读取修改数据库。旧客户端继续提交 `bug` 时归一为 `test`；新建和编辑后的文档保存为 `test`，无需批量重写旧 JSON。

## 只有一张 ORS 版本表

`ors_version_settings` 是历史 ORS 独立存储改造唯一新增的 ORS 业务表，其字段为：

| 字段 | 用途 |
|---|---|
| `version_id VARCHAR(100)` 主键 | 沿用内部 `ors:<人工版本号>`，页面只显示人工版本号 |
| `members JSON NULL` | 当前版本的角色、用户 ID、配置人 |
| `document_ids JSON NOT NULL` | 选中的 ORS 拓扑需求文档 ID |
| `members_configured BOOLEAN NOT NULL DEFAULT 0` | 人员配置状态 |
| `updated_by VARCHAR(64) NOT NULL` | 最后配置人 |
| `version_meta JSON NULL` | 当前/历史状态、旧版本号、Release/tip/审计链、技术方案/测试文档正文、上传来源绑定及拓扑文档关联 |

不建 `ors_version_members`、独立 ORS 文档表或附件表。USP 仍使用原 USP 表。接口读写、Release 行锁、知识库反查、同步恢复都按产品模型隔离，USP 周排期不处理 ORS 新表。

## 上传依赖与备份

产品后端鉴权后代理已有 AI 服务的 `/api/ai/kb/convert-document`，使用用户当前 Authorization，不新增解析依赖。AI 服务需已有 pandoc（DOCX）、pdfplumber（PDF）及原件桶访问能力；后端 `AI_SERVICE_URL` 应能访问该服务，两服务 `COMMENT_BUCKET` 应一致。原件留底失败时不接受该次导入。

原件保存在现有 MinIO 原件桶，产品接口只接受服务端绑定的来源 ID，不能提交任意对象路径。通过当前产品、版本重新授权后下载，不向页面返回原件对象路径。备份应覆盖两张产品版本设置表、MinIO 原件，以及原有知识库 Markdown 和 `.usp-release-history`。文档正文和来源绑定位于各自表的 `version_meta.managed_documents` / `document_sources`。

## 历史 ORS 存储改造上线顺序（未迁移环境必须先迁移后发布）

以下命令在服务端 `backend` 目录执行。**本次实现没有代为连接生产库或执行迁移。**

1. 备份原 `usp_version_settings`、知识库与原件桶，安排维护窗口，停止旧后端及写入/恢复任务，避免复制和清理期间继续写入旧表。
2. 将新 `scripts/migrate_ors_versions.py` 放到服务器，与已有 `schema_sync.py` 同目录。无需先启动新后端；脚本不导入应用或启动调度器。
3. 默认仅预览，不建表、不搬数据、不删除数据：

   ```sh
   python scripts/migrate_ors_versions.py --env-file .env
   ```

4. 核对预览后显式创建唯一 ORS 表并复制旧 ORS 行，保留内部 ID、JSON、Release 引用和历史链；无旧数据时仅建空表：

   ```sh
   python scripts/migrate_ors_versions.py --env-file .env --execute
   ```

5. 再次执行同一命令，预期 `copied=0`。工具对目标已有不同数据会拒绝覆盖；原表 USP 行完全不搬迁。确认后，在维护窗口内显式清理已逐字段核验一致的旧 ORS 行：

   ```sh
   python scripts/migrate_ors_versions.py --env-file .env --execute --cleanup-legacy
   python scripts/migrate_ors_versions.py --env-file .env
   ```

   最后预期 `legacy=0`、`to_copy=0`、`create_table=false`。清理只删除已经核验的旧 `ors:` 行，不删除任何表；不带该参数时保留旧行用于核对。MySQL 建表会隐式提交，不能把建表当作可自动回滚的事务操作；脚本先完成建表，再锁行复制/校验/可选清理，并用命名锁防止迁移并发。
6. 发布前后端，运行原 schema 门禁。缺少 `ors_version_settings` 会明确阻断，不依赖门禁自动建表，也不要全量执行 Alembic。缺列/长度不一致先人工核对。
7. 验收：ORS 版本、参与人员、需求文档、Release/tip 和旧审计正常；同号 USP/ORS 文档互不串；上传原件可下载，AI 草稿需采用和保存才出现；USP 周切换仍正常。

## 回滚边界

不要自动 DROP 新表，不要直接回滚到只读旧 USP 混存表的后端，否则看不到新表内的 ORS 数据。需要回滚时先进入维护窗口，以新表和备份为准对账、制定反向同步方案；有新写入时不得用旧备份直接覆盖。前端回滚与数据库数据回滚分开评估。

## 历史单表改造验证

相关后端（含迁移、schema 门禁、文档和 USP/ORS 回归）389 项通过；相关前端 145 项通过，新代码 ESLint 和 `npm run build:test` 通过。未执行生产 MySQL 迁移、真实 AI/MinIO/拓扑联调或真实浏览器交互；测试外部服务使用替身。

## 本次文档更新验证（2026-12-17）

- 后端产品文档及 USP 版本单定向回归 90 项通过，包含旧 Bug 文档、关联分类/产品/版本隔离、权限/冲突和保留其他版本信息；运行有现有依赖弃用警告。
- 前端文档/API/ORS 回归 36 项通过，另有 USP 页面文档、拓扑、版本单定向回归 18 项通过（该文件其余 36 项未选取）。改动文件 ESLint 和 `npm run build:test` 通过，构建仍有既有大分包提示。
- 外部服务使用替身，未连接生产库或真实拓扑/AI/MinIO，未做真实浏览器交互或部署验证；并非全仓测试通过声明。
