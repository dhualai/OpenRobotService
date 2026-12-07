# USP Product Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task. No delegation, commits or branch changes are authorized.

**Goal:** 将跨项目看板连接到使用真实接口的 USP 产品页，并持久化版本人员配置。

**Architecture:** 在现有工作区原地修改，保留原型目录及用户已有改动。前端通过既有认证客户端调用 doc-service；后端保存成员关系并验证部门及智库写权限。

**Tech Stack:** React 19, TypeScript, Vitest, FastAPI, SQLAlchemy, Alembic, pytest.

**Spec:** `docs/superpowers/specs/2026-12-07-usp-product-design.md`

## Global Constraints

- 不增加 ORS、定制分支或版本 tip 接口，不使用原型 Supabase。
- 不展示示例工单、进度、测试数量、通知及文档。
- 候选人为智能规划研究院在职用户，服务端必须再次验证。
- 不连接真实数据库，不提交或创建分支，不修改原型工程。

## Task 1: Regression tests

**Files:** `frontend/src/pages/__tests__/UspProduct.test.tsx`, `frontend/src/pages/__tests__/Dashboard.entries.test.tsx`, `frontend/src/router/__tests__/router.test.tsx`, `backend/tests/test_usp_version_members.py`.

- [x] 先写入口、路由、页面与人员接口的失败测试并运行。

## Task 2: Version member API

**Files:** `backend/app/models/usp_version.py`, `backend/app/models/__init__.py`, `backend/app/modules/admin/api/usp.py`, `backend/app/modules/admin/__init__.py`, `backend/alembic/versions/b7d4f0a91c62_usp_version_members.py`.

**Interfaces:** GET `/usp/member-options`; GET/PUT `/usp/versions/{version_id}/members`; payload `{items: [{role, user_id}]}`.

- [x] 实现模型、迁移、轻量人员选项、读写接口及部门/权限验证。
- [x] 运行 pytest，验证版本隔离、非法选择、只读、原子保存。

## Task 3: Product page

**Files:** `frontend/src/api/usp.ts`, `frontend/src/pages/admin/UspProduct.tsx`, `frontend/src/pages/admin/components/UspTopology.tsx`, `frontend/src/pages/admin/components/UspMembers.tsx`, `frontend/src/shared/styles/usp-product.css`, `frontend/src/main.tsx`, `frontend/src/pages/admin/Dashboard.tsx`.

**Interfaces:** doc-service `/api/v1/products/usp/releases`, `/releases/{id}`, `/requirements`, `/graph` 及 Task 2 的人员接口。

- [x] 完成页面、真实数据、空态、异常重试、版本切换与保存。
- [x] 排除参考原型工程的测试及 TypeScript 编译，不引入其另一套依赖。
- [x] 运行页面和相邻测试。

## Task 4: Verification and docs

**Files:** `docs/CODEBASE_OVERVIEW.md`, `docs/database-erd.md`, `docs/business_rules.md`.

- [x] 记录新表、接口、部署迁移及版本文档范围。
- [x] 运行前端相关测试、类型检查和构建；审阅 diff，不修改无关问题。

### Verification results

- 前端相关回归：7 个测试文件、77 项通过；新增后端人员接口：14 项通过。
- `npm run build`（含 TypeScript 检查）、新增前端文件 ESLint、`git diff --check` 均通过；构建保留已有的大包体积警告。
- MySQL 方言离线生成新表迁移 SQL 并验证联合主键，未创建数据库连接或执行真实迁移。
- 使用隔离测试数据完成移动端页面、版本切换、选人保存、拓扑缩放及领域切换检查，无页面横向溢出或控制台错误；临时预览文件及服务已清理。
- 扩展回归发现两个未修改范围内的既有失败：`test_kb_portal_permission.py` 的权限注册顺序断言、`AdminEntries.test.tsx` 的“重置”文本重复匹配；独立复现后未进行无关修复。
- 发布前须执行迁移 `b7d4f0a91c62`，并在实际部署环境验证 doc-service 和登录态联通。
