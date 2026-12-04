# 题目审核工单奖金 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 提交整篇题目审核时配置奖金，通过审核后为最终接单人生成唯一奖励记录。

**Architecture:** 工单 metadata 保存不可变的整数分金额；审核通过与奖励记账在同一数据库事务完成。复用奖励管理、财务审核策略和提现流程，不直接调用支付；专用转派接口沿用文章→工单锁顺序和审核版本校验。

**Tech Stack:** FastAPI / SQLAlchemy / Pydantic / React / TypeScript / pytest / Vitest。

**Spec:** 用户已确认：奖金发给最终接单人，允许转派，仅通过发奖，驳回或取消不发奖。

## Global Constraints

- 默认金额为 0，单位分，非负整数且不超数据库 Integer 上限；UI 单位元，最多两位小数。
- 追加题目保留原工单奖金，旧工单默认 0，不追溯发奖。
- 正数奖金审批前要求有效的最终接单人；后台审批同样适用。
- 奖励使用 learning_review / 工单 ID / assignee 唯一来源，遵循现有财务规则。
- 不修改真实数据库，不提交或推送，不切分支，不引入依赖。

### Task 1: 后端奖金和转派

**Files:** `backend/tests/test_learning_review_bonus.py`, `backend/app/services/learning_reviews.py`, `backend/app/modules/admin/api/learning.py`, `backend/app/modules/tasks/api/learning.py`。

**Interfaces:** 提交 body 新增 `reward_amount: int = 0`（分）；工单响应返回 `reward_amount`；转派 body 为 `revision`、`reviewer_id`，响应工单摘要。共享审核服务调用 `RewardService.grant_batch(auto_commit=False)`。

- [x] 先添加金额验证、追加保留、零金额、转派、审批、驳回、取消、幂等与事务失败测试，运行确认预期失败。
- [x] 实现提交存储、通过记账、带锁转派和安全人员目录，运行后端测试。

### Task 2: 页面联动

**Files:** `frontend/src/api/learning.ts`, `frontend/src/api/learningReviews.ts`, `frontend/src/pages/admin/learning/QuestionList.tsx`, `frontend/src/pages/admin/learning/ReviewAssignment.tsx`, `frontend/src/pages/learning/LearningReviewDetail.tsx`, `frontend/src/pages/admin/WxpayRewardManage.tsx` 及对应测试。

**Interfaces:** 提交金额分传入 API；转派使用当前工单专用人员目录，避免要求接单人拥有后台权限；奖励管理显示题目审核来源及工单号。

- [x] 添加页面/API 回归测试，运行确认预期失败。
- [x] 增加金额输入、奖金展示、转派对话框与来源筛选，运行前端测试及构建。

### Task 3: 验证和文档

**Files:** `docs/business_rules.md`。

- [x] 运行相关 learning / wxpay 后端回归、前端测试、TypeScript/Vite 构建及 diff 检查。
- [x] 补充业务规则，交付未提交改动；绑定后领取、防重复支付及重复工单状态同步旁路补充回归。

## 验证结果

- 后端相关回归 244 passed、1 deselected；新增审核奖金回归共38项。所有数据库和支付调用均隔离或mock，不操作真实数据。
- 扩大回归首次发现既有 `test_monthly_snapshot_risk_gate_and_grant_idempotency` 失败：真实日期为2026-12-04，已允许冻结2026年11月，原用例却在冻结时间前未mock日期并期待拒绝。原产品文档已记载同一问题，本轮未修改月结代码或该测试；后续仅排除此一用例。
- 前端7个相关测试文件75项通过，`npm --prefix frontend run build:test` 通过（保留既有大包提示），`git diff --check` 通过。
- 只读代码检视发现的重复工单状态同步旁路已补保护及两项回归，复核无剩余阻断项。
- 保留在当前 `test` 分支，不创建分支、不提交、不推送、不部署，无数据库迁移。
