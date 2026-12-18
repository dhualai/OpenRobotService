# Product Topology Documents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 USP/ORS 的 Bug 文档栏改为测试文档，并为技术方案、测试文档提供按产品版本配置的拓扑原文关联。

**Architecture:** 复用已有拓扑需求与各分图接口发现可选文档，只在现有版本行 JSON 中存储类型和 ID。文档栏保留本地上传、编辑、AI 草稿；旧 Bug 文档只读兼容，关联写入使用分类修订与版本行锁。

**Tech Stack:** FastAPI、Pydantic、SQLAlchemy、React、TypeScript、Vitest、pytest。

**Spec:** `docs/product-version-documents.md` 的“拓扑技术方案与测试文档”一节，以及本任务中用户确认的范围。

## Global Constraints

- 不新增表/列、不执行生产迁移、不连接生产服务。
- USP/ORS 数据和候选目录严格隔离；关联不复制正文、不修改拓扑原文。
- 保留旧文档 ID、正文、来源、修订和其他版本 JSON 信息。
- 编辑权限沿用文档维护权限；读取文档标题仍受拓扑当前访问权限约束。
- 当前任务不提交或推送，待用户明确要求。

### Task 1: 后端兼容与关联存储

**Files:** `backend/app/modules/admin/api/product_documents.py`、`backend/app/modules/admin/services/product_documents.py`、`backend/tests/test_product_documents.py`。

**Interfaces:** GET 文档增加 `topology_links`/`topology_revisions`；PUT `topology-links` 接受 `kind`、`items`、`revision`，只合并该类引用。

- [x] 补测试并观察 `test` 类型、旧 `bug` 兼容、拓扑关联接口缺失导致失败。
- [x] 实现归一化、引用校验、分类修订、行锁与元数据合并。
- [x] 验证产品/版本隔离、拒绝伪造字段/重复/越权/过期配置、保留原文和 Release 元数据。

### Task 2: 前端选择与原文展示

**Files:** `frontend/src/api/productDocuments.ts`、`frontend/src/pages/admin/components/ProductManagedDocuments.tsx`、`ProductDocumentEditor.tsx`、新建 `ProductTopologyDocumentPicker.tsx` 及现有 API/组件测试。

**Interfaces:** `fetchTopologyDocuments` 合并需求与功能目录，`saveProductTopologyLinks` 保存纯引用，`topologyDocumentUrl` 生成拓扑原文链接。

- [x] 补测试并观察缺少新 API、测试文档栏、选择入口导致失败。
- [x] 实现分图去重/循环保护、显式错误、搜索多选、按需加载、只展示所选关联。
- [x] 保留取消与失败时的选择，409 先对比最新配置；保存期间禁止重复提交与关闭。
- [x] 保留上传/编辑/AI 行为，并验证只读用户权限。

### Task 3: 回归与交付

**Files:** `docs/product-version-documents.md`、`docs/ors-product.md`。

- [x] 更新功能、兼容与 JSON 存储说明，区分当前无迁移更新和历史 ORS 迁移。
- [x] 跑产品文档测试、相关版本单/ORS 回归、前端构建和改动文件 ESLint：后端 90 项、前端 36 + 18 项通过。
- [x] 审查实际 diff 与并发/权限风险；补齐升组模块兼容及分组可浏览权限校验的红/绿测试。真实服务/浏览器联调与部署未执行。
