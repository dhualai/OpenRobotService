# 我要摇人接口用例 · 我的任务、催办与升级选人

这 8 条用例是 [主流程清单](../../../ci/flow-tests.txt#L14) 中的任务、催办和升级选人检查。Test Gate 使用 `mock_api_client` 请求模拟后端，认证由 `mock_auth_header` 提供。表中的预期结果仅列脚本实际断言的状态码和响应字段。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-CALL-TASKS-001` | 查询我的任务列表 | 带有效模拟登录凭证，Mock 列表返回空集合。 | 请求 `GET /api/call/my-tasks/`。 | HTTP 200，响应中的 `total` 为 `0`。 | [test_my_tasks_list](../../../tests/call/test_call_code.py#L234) |
| `API-CALL-TASKS-002` | 创建我的任务 | 带有效模拟登录凭证，标题为 `My task`。 | 向 `POST /api/call/my-tasks/` 发送 `title`。 | HTTP 200，响应中的 `title` 为 `My task`。 | [test_my_tasks_create](../../../tests/call/test_call_code.py#L242) |
| `API-CALL-TASKS-003` | 查询我的任务详情 | 带有效模拟登录凭证，Mock 预置任务 `1`。 | 请求 `GET /api/call/my-tasks/1`。 | HTTP 200，响应中的 `id` 为 `1`。 | [test_my_tasks_detail](../../../tests/call/test_call_code.py#L251) |
| `API-CALL-TASKS-004` | 催办现有工单 | 带有效模拟登录凭证，Mock 预置工单 `1`。 | 向 `POST /api/tasks/cuiban-notification` 发送 `task_id=1`。 | HTTP 200，响应中的 `success` 为 `true`。 | [test_cuiban](../../../tests/call/test_call_code.py#L264) |
| `API-CALL-TASKS-005` | 催办请求缺少工单号 | 带有效模拟登录凭证，请求体为空。 | 调用 `POST /api/tasks/cuiban-notification`，省略 `task_id`。 | HTTP 422。 | [test_cuiban_missing_task_id](../../../tests/call/test_call_code.py#L272) |
| `API-CALL-TASKS-006` | 催办不存在的工单 | 带有效模拟登录凭证，Mock 中没有工单 `999`。 | 向 `POST /api/tasks/cuiban-notification` 发送 `task_id=999`。 | HTTP 404。 | [test_cuiban_task_not_found](../../../tests/call/test_call_code.py#L280) |
| `API-CALL-TASKS-007` | 查询可指派人员 | 带有效模拟登录凭证，使用默认查询条件。 | 请求 `GET /api/tasks/assignable-users`。 | HTTP 200。 | [test_assignable_users](../../../tests/call/test_call_code.py#L301) |
| `API-CALL-TASKS-008` | 用非法项目编号查询可指派人员 | 带有效模拟登录凭证，`project_id` 使用非数字值 `abc`。 | 请求 `GET /api/tasks/assignable-users?project_id=abc`。 | HTTP 400。 | [test_assignable_users_invalid_project](../../../tests/call/test_call_code.py#L310) |

创建我的任务只断言响应标题，任务详情使用独立预置数据。催办成功项只断言模拟接口返回成功，选人成功项只检查状态码。

各次的通过、失败和跳过结果见 Test Gate 对应运行的 **Run main-flow API tests**。 [部署 #252 对应的 Test Gate 接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)
