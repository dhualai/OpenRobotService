# Article Question Review Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking. Work locally; no delegation, branches or commits without user instruction.

**Goal:** 按已确认设计落地文章级审核、存量处理和前后台题目维护。

**Architecture:** 共享 learning_reviews 服务管理文章级工单与审核快照，沿用现有模型和事务。后台和审核页复用展示与编辑组件；显式迁移工具默认预演。

**Tech Stack:** FastAPI, SQLAlchemy, Pydantic, React, TypeScript, Ant Design, pytest, Vitest.

**Spec:** docs/superpowers/specs/2026-12-02-article-question-review-design.md

## Global Constraints

- 所有旧版待处理工单不分派单状态统一驳回，不合并或复用；修改后按文章重提创建新单，已完成历史不动（2026-12-03最终确认）。
- 新流程派单不触发存量驳回；整单审核，通过不自动启用。
- 仅五项文章必填；核心知识点可增删；题目逻辑删除不破坏历史。
- 不新增依赖或测试框架；真实数据库操作需确认目标库和审计操作人，Git提交需用户授权。

### Task 1: 后端行为测试

**Files:** backend/tests/test_learning_review.py, backend/tests/test_learning.py

- [x] 补文章聚合、整单审核、知识点增删、题目增删改、权限和修订冲突测试。
- [x] 补已派单及未派单统一驳回、不复用旧单、预演、幂等和回滚测试。
- [x] 定向运行新增 `test_learning_article_review.py`，确认文章聚合等新用例在旧实现失败。

### Task 2: 共享审核与内容服务

**Files:** backend/app/services/learning_reviews.py, backend/app/modules/admin/services/learning_service.py, backend/app/modules/admin/services/learning_content.py, backend/app/modules/admin/api/learning.py, backend/app/modules/tasks/api/learning.py

**Interfaces:** 保留旧单题客户端字段兼容，详情增加 questions 集合；文章提交、题目创建/逻辑删除接口调用共享服务。

- [x] 按文章锁聚合待审题目，受限审计表保存集合快照，元数据只保存标识和修订号。
- [x] 实现整单决定、集合编辑、文章版本更新及历史兼容。
- [x] 实现后台题目新增、修改、逻辑删除和同步，查询排除删除项。
- [x] 统一文章必填和可选证据校验，运行相关后端回归。

### Task 3: 显式存量工具

**Files:** backend/app/services/learning_review_migration.py, backend/scripts/migrate_learning_reviews.py

**Interfaces:** `migrate_reviews(db, actor, apply=False)` 返回预演/处理报告，默认不写入。

- [x] 以文章为事务边界统一驳回所有旧待处理工单，不合并或复用，保留历史快照及真实日志。
- [x] CLI 默认预演，明确 `--apply` 才写入；测试幂等与回滚，不连接线上。

### Task 4: 前端共享展示与编辑

**Files:** frontend/src/api/learning.ts, frontend/src/api/learningReviews.ts, frontend/src/pages/admin/learning/ArticleEditor.tsx, QuestionList.tsx, QuestionEditor.tsx, LearningPreview.tsx; frontend/src/pages/learning/LearningReviewDetail.tsx, ReviewContentEditor.tsx; shared learning components and existing tests.

- [x] 补集合展示、入口顺序、必填、知识点增删及题目新增/删除组件/API测试，先验证失败。
- [x] 共用文章阅读、题目展示及表单，审核编辑支持完整集合增删改。
- [x] 后台按文章提交和审核，提供题目新增/删除入口，修订冲突时保留输入。
- [x] 运行相关 Vitest 文件并修复此次变更的回归。

### Task 5: 验证与文档

**Files:** docs/PRODUCT/出题功能.md, docs/business_rules.md, docs/CODEBASE_OVERVIEW.md

- [x] 同步新规则、接口和迁移命令。
- [x] 执行学习模块后端测试、前端相关测试和 TypeScript/Vite 构建。
- [x] 使用合成数据浏览器验证桌面、390px布局及知识点/题目增删，临时页面已移除。
- [x] 检查 diff 和空白错误，只报告实际验证结果，不提交或执行线上数据操作。

## Final Verification — 2026-12-02

- `.venv/Scripts/python.exe -m pytest backend/tests/test_learning_article_review.py backend/tests/test_learning_review.py backend/tests/test_learning.py backend/tests/test_learning_review_migration_cli.py -q --disable-warnings --tb=short`：117 passed。
- 前端9个相关Vitest文件（审核、后台、学习者、API、专用跳转、路由、MainLayout）：83 passed；`npm.cmd --prefix frontend run build`：通过，保留既有大包警告。
- `backend/tests/test_knowledge.py` 额外回归：51 passed、1 failed；旧月结用例使用真实日期导致2026-12-02不再抛出“11月尚未结束”，相关业务和测试未修改。
- 追加回归捕获并修复：同秒快照须按集合修订选择、已派单旧文章中无活动单待审题目也需驳回、多选转单选答案同步、CLI导入期DDL/预演写入保护。
- 浏览器仅合成数据，无真实端到端保存；未连接MySQL做真实并发压测，未执行真实数据库预演或迁移，未提交Git。

## 存量规则修订验证 — 2026-12-03

- 已派单、未派单旧待处理工单均驳回并关闭，不合并、不保留活动主单、不复用；待审题目退回待修改，重提创建新的文章级工单。
- 保留原工单、审核人、内容快照及审计日志，已完成历史、新版审核和正常草稿不受影响。
- `.venv/Scripts/python.exe -m pytest backend/tests/test_learning_article_review.py backend/tests/test_learning_review.py backend/tests/test_learning.py backend/tests/test_learning_review_migration_cli.py -q --disable-warnings --tb=short`：121 passed。
- 迁移CLI的 `--help` 验证通过，明确默认预演、显式 `--apply` 才写入；`git diff --check` 通过。
- 本次仅修改后端、测试和规则文档；用户已授权本次代码提交，目标数据库和真实审计操作人尚未确认，未执行真实数据库预演或清理。
