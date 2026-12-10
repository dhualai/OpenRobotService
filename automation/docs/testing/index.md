# OpenRobotService 自动化测试规范 · 总览

> 本文是测试规范的入口文档。所有新增自动化测试必须遵循本文引用的规范。
> 以此处定义的规范为准，统一后端/前端/AI 三模块的测试实践。

---

## 适用范围

| 模块 | 框架 | 目录 | 当前测试数 | 覆盖率 |
|------|------|------|-----------|--------|
| 后端 | pytest 9.1+ | `backend/tests/` | 58 用例 / 5 文件 | 待统计 |
| 前端 | Vitest 3.2+ | `frontend/src/**/__tests__/` + `frontend/src/test/` | 15 文件 | v8 provider |
| AI | pytest（独立脚本） | `ai/tests/` | 5 脚本（非正式测试） | 无 |

**核心原则**：不改变现有目录位置，只统一开发规范。

---

## 规范文档索引

| # | 文档 | 内容 |
|---|------|------|
| 1 | `directory-structure.md` | 三模块的 tests 目录结构标准 |
| 2 | `naming-conventions.md` | 测试文件、函数、类命名规范 |
| 3 | `fixture-and-mock.md` | Fixture 定义规范、Mock 策略 |
| 4 | `test-data.md` | 测试数据管理规范 |
| 5 | `utilities.md` | 公共测试工具函数集合 |
| 6 | `allure-report.md` | Allure 报告集成规范 |
| 7 | `review-checklist.md` | 测试代码 Review 清单 |
| 8 | `development-workflow.md` | 自动化开发工作流 + AGENT.md 引用 |
| 9 | `quick-reference.md` | 命令行速查表 |
| 10 | [测试用例模板](template-test-case.md) | Markdown 原始用例、脚本链接和逐步预期 |

---

## 技术栈速览

### 后端测试栈

| 组件 | 版本 | 用途 |
|------|------|------|
| pytest | ≥9.1 | 测试框架 |
| pytest-asyncio | ≥1.4 | 异步测试支持 |
| httpx | ≥0.27 | API 测试客户端 |
| allure-pytest | ≥2.13 | Allure 报告集成 |
| pytest-html | 可选 | HTML 报告备用 |
| unittest.mock | 内置 | Mock 工具 |

### 前端测试栈

| 组件 | 版本 | 用途 |
|------|------|------|
| vitest | ≥3.2 | 测试框架 |
| @testing-library/react | ≥16 | React 组件测试 |
| @testing-library/jest-dom | ≥6 | DOM 匹配器 |
| @testing-library/user-event | ≥14 | 用户交互模拟 |
| jsdom | ≥26 | 浏览器环境模拟 |
| @vitest/coverage-v8 | ≥3.2 | 覆盖率报告 |

---

## 快速导航

- **新增测试时** → 阅读 `directory-structure.md` + `naming-conventions.md`
- **查看原始用例时** → 打开 [部署后页面用例](#test-部署后页面验收原始用例) 或 [技术接口用例](#主流程接口原始用例)
- **需要 Mock 时** → 阅读 `fixture-and-mock.md`
- **需要测试数据时** → 阅读 `test-data.md`
- **需要生成报告时** → 阅读 `allure-report.md`
- **提交代码前** → 阅读 `review-checklist.md`
- **查看命令** → 阅读 `quick-reference.md`

## test 部署后页面验收原始用例

每条页面流程单独一份 Markdown，记录账号角色、前置条件、测试数据、逐步预期和脚本链接。文档中的实跑结果带有部署版本和运行链接，新一轮结果请查看当次《自动化验收报告》。

| 模块 | 页面流程 | 步骤数 |
| --- | --- | ---: |
| 我要摇人 | [提单、派单、处理到关闭](cases/UI-TICKET-LIFECYCLE-001.md) | 17 |
| 我要摇人 | [普通处理人退回，提单人关闭](cases/UI-TICKET-RETURN-001.md) | 6 |
| 我要摇人 | [转派后由新处理人完成，提单人关闭](cases/UI-TICKET-TRANSFER-001.md) | 8 |
| 我要摇人 | [验收打回后重新解决并关闭](cases/UI-TICKET-REWORK-001.md) | 7 |
| 服务号学习 | [学员答题、评分与进度回查](cases/UI-LEARNING-ANSWER-001.md) | 4 |

## 主流程接口原始用例

下面的分组覆盖 [主流程接口清单](../../ci/flow-tests.txt)中的 53 条用例。打开文档即可核对输入、预期和对应脚本，实跑结果在当次 Test Gate 技术日志中查看。

| 功能 | 用例数 |
| --- | ---: |
| [登录与鉴权](cases/API-AUTH.md) | 12 |
| [会话、问答与转工单](cases/API-CALL-CONVERSATION.md) | 6 |
| [我的任务、催办与升级选人](cases/API-CALL-TASKS.md) | 8 |
| [工单创建与查询](cases/API-TASK-CRUD.md) | 9 |
| [工单指派与接单](cases/API-TASK-ASSIGN.md) | 7 |
| [工单状态与业务闭环](cases/API-TASK-FLOW.md) | 6 |
| [工单评论与阶段协商](cases/API-TASK-COLLABORATION.md) | 5 |

## 接口明细与环境专项原始用例

技术接口用例共 162 条。上节的 53 条属于主流程，下表的 109 条覆盖 Mock 接口明细、真实后端、OpenAPI 契约及独立 UI Regression 的接口冒烟。每组文档列出了执行环境和触发条件，实际结果以当次执行的技术日志为准。

| 执行环境 | 功能 | 用例数 |
| --- | --- | ---: |
| Mock | [后台管理 · 项目与风险](cases/API-ADMIN-PROJECTS-RISKS.md) | 17 |
| Mock | [后台管理 · 用户与角色](cases/API-ADMIN-USERS-ROLES.md) | 19 |
| Mock | [后台管理 · 报表与资源](cases/API-ADMIN-REPORTS-RESOURCES.md) | 7 |
| Mock | [登录 · 微信入口与异常输入](cases/API-AUTH-EDGE.md) | 4 |
| Mock | [摇人 · 会话与问答明细](cases/API-CALL-CONVERSATION-DETAIL.md) | 10 |
| Mock | [摇人 · 消息与催办备注](cases/API-CALL-MESSAGES.md) | 10 |
| Mock | [工单 · 访问权限与异常输入](cases/API-TASK-ACCESS.md) | 8 |
| Mock | [工单 · 日常操作](cases/API-TASK-OPERATIONS.md) | 10 |
| Mock | [工单 · 文档、关联与 AI 缓存](cases/API-TASK-DOCUMENTS.md) | 7 |
| 临时后端与 MySQL | [真实后端与 OpenAPI 冒烟](cases/API-REAL-BACKEND-SMOKE.md) | 4 |
| 临时后端与 MySQL | [真实工单状态与协作](cases/API-REAL-TICKET-SCENARIOS.md) | 6 |
| 独立测试后端 | [真实工单提单到关闭](cases/API-REAL-TICKET-LIFECYCLE.md) | 1 |
| 真实测试后端 | [服务号接口冒烟](cases/API-SERVICE-SAFE-SMOKE.md) | 6 |

---

## 相关外部文档

| 文档 | 路径 |
|------|------|
| 项目架构 | `docs/project_architecture.md` |
| 业务规则 | `docs/business_rules.md` |
| 后端代码总览 | `docs/CODEBASE_OVERVIEW.md` |
| 集成设计文档 | `backend/INTEGRATION_DESIGN.md` |
| 产品需求文档 | `docs/PRD.md` |
| AI Agent 工作流 | `AGENT.md` |
