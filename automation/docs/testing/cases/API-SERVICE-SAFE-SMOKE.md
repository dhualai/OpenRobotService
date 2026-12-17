# 真实测试后端 · 服务号接口冒烟

下面 6 条是独立 UI Regression 支持的接口检查，需要设置 `UI_REGRESSION_E2E=1` 并提供测试环境配置。工作流在使用临时前端、连接真实测试后端的常规回归模式时选取这组用例。登录之后的业务操作均为查询，脚本不创建工单。页面验收套件使用自己的用例选择。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-SERVICE-SMOKE-001` | 检查测试后端健康 | UI 运行环境已配置测试后端。 | 请求 `GET /api/health`。 | HTTP 200，`status=healthy`。 | [test_health_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L176) |
| `API-SERVICE-SMOKE-002` | U1 能登录测试后端 | 已配置有效 U1 测试账号。 | 请求 `POST /api/auth/login`，检查登录会话。 | HTTP 200，有访问令牌，令牌类型为 `bearer`。 | [test_u1_login_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L193) |
| `API-SERVICE-SMOKE-003` | U1 查询自己的用户资料 | 已取得 U1 登录会话。 | 带会话凭证请求 `GET /api/auth/me`。 | HTTP 200，用户名等于配置的 U1 账号。 | [test_u1_me_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L205) |
| `API-SERVICE-SMOKE-004` | U1 查询摇人会话列表 | 已取得 U1 登录会话，场景为 `chat`，查询上限为 10。 | 请求 `GET /api/call/conversations?scene_type=chat&limit=10`。 | HTTP 200，响应为列表。 | [test_call_conversations_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L231) |
| `API-SERVICE-SMOKE-005` | U1 筛选可访问工单 | 已取得 U1 登录会话，请求第 1 页，每页 10 条。 | 向 `POST /api/tasks/filter` 提交 `page=1` 和 `size=10`。 | HTTP 200，`items` 为列表，`total` 为整数。 | [test_task_filter_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L255) |
| `API-SERVICE-SMOKE-006` | U1 查询可指派人员 | 已取得 U1 登录会话，从第 0 条开始，查询上限为 10。 | 请求 `GET /api/tasks/assignable-users?skip=0&limit=10`。 | HTTP 200，响应为列表。 | [test_assignable_users_smoke](../../../tests/ui/test_real_safe_api_smoke.py#L292) |
