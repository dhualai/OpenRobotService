# 真实后端与 OpenAPI 冒烟

真实后端冒烟启用 `USE_MOCK=0`，以 CI 启动的临时 FastAPI 后端和 MySQL 为例。管理员账号由测试环境准备，建单数据留在临时库内。OpenAPI 契约检查另外需要安装 Schemathesis 并设置 `CONTRACT_TEST_ENABLED=1`。下表的契约检查范围按 Test Gate 配置填写。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-REAL-SMOKE-001` | 检查后端健康 | 已启动临时后端。 | 请求 `GET /api/health`。 | HTTP 200，`status=healthy`。 | [test_health](../../../tests/real/test_real_backend_smoke.py#L38) |
| `API-REAL-SMOKE-002` | 管理员登录并查询自己的资料 | 已准备测试管理员账号。 | 请求 `POST /api/auth/login`，用响应中的 `access_token` 请求 `GET /api/auth/me`。 | 两次请求均返回 HTTP 200，`/me` 的 `username` 与登录账号一致。 | [test_admin_login_and_me](../../../tests/real/test_real_backend_smoke.py#L44) |
| `API-REAL-SMOKE-003` | 建单并按真实 ID 回查 | 测试管理员账号可用，标题为 `real-smoke-task`，描述为 `real backend smoke`。 | 登录后向 `POST /api/tasks/` 提交数据，取响应中的工单 ID 请求 `GET /api/tasks/{id}`。 | 登录、创建和查询均返回 HTTP 200。详情的 ID 与创建响应一致，标题与提交值一致。 | [test_task_create_and_get](../../../tests/real/test_real_backend_smoke.py#L57) |
| `API-REAL-SMOKE-004` | 健康接口符合 OpenAPI 契约 | 后端可访问，契约测试已启用。Test Gate 仅选中 `/api/health`，配置正向模式和最多 5 个示例。 | 读取 `/api/openapi.json`，用 Schemathesis 执行符合规范的请求和响应校验。 | Schemathesis 返回通过，脚本检查 `result["passed"]`。 | [test_openapi_contract_smoke](../../../tests/contract/test_openapi_contract.py#L21) |

本次运行的结果由技术日志记录。 [部署 #252 对应的冒烟与契约日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880256)
