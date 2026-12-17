# 接口回归明细 · 工单权限与异常输入

这 8 条用例使用 [Mock 接口夹具](../../../tests/conftest.py#L127)。权限检查的输入是省略认证头，异常请求由 `mock_auth_header` 提供有效的模拟登录凭证。预期结果均为脚本断言的 HTTP 状态码。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-ACCESS-001` | 未登录创建工单 | 省略认证头，标题 `无权建单`，描述 `test`。 | 向 `POST /api/tasks` 发送 `title` 和 `description`。 | HTTP 401。 | [test_create_task_without_token](../../../tests/tasks/test_tasks_auth_code.py#L30) |
| `API-TASK-ACCESS-002` | 未登录筛选工单 | 省略认证头，筛选请求体为 `{}`。 | 调用 `POST /api/tasks/filter`。 | HTTP 401。 | [test_filter_without_token](../../../tests/tasks/test_tasks_auth_code.py#L38) |
| `API-TASK-ACCESS-003` | 未登录催办工单 | 省略认证头，工单编号 `1`。 | 向 `POST /api/tasks/cuiban-notification` 发送 `task_id=1`。 | HTTP 401。 | [test_cuiban_without_token](../../../tests/tasks/test_tasks_auth_code.py#L45) |
| `API-TASK-ACCESS-004` | 未登录查询可指派人员 | 省略认证头，使用默认查询条件。 | 请求 `GET /api/tasks/assignable-users`。 | HTTP 401。 | [test_assignable_users_without_token](../../../tests/tasks/test_tasks_auth_code.py#L53) |
| `API-TASK-ACCESS-005` | 更新不存在的工单 | 带有效模拟登录凭证，使用 Mock 中不存在的编号 `99999` 和新标题 `x`。 | 向 `PUT /api/tasks/99999` 发送 `title=x`。 | HTTP 404。 | [test_update_task_not_found](../../../tests/tasks/test_tasks_negative_code.py#L28) |
| `API-TASK-ACCESS-006` | 删除不存在的工单 | 带有效模拟登录凭证，使用 Mock 中不存在的编号 `99999`。 | 请求 `DELETE /api/tasks/99999`。 | HTTP 404。 | [test_delete_task_not_found](../../../tests/tasks/test_tasks_negative_code.py#L36) |
| `API-TASK-ACCESS-007` | 指派不存在的工单 | 带有效模拟登录凭证，使用 Mock 中不存在的编号 `99999`。 | 向 `PATCH /api/tasks/99999/assign` 发送 `assigned_to=engineer`。 | HTTP 404。 | [test_assign_task_not_found](../../../tests/tasks/test_tasks_negative_code.py#L44) |
| `API-TASK-ACCESS-008` | 创建工单缺少描述 | 带有效模拟登录凭证，请求体仅包含标题 `只有标题`。 | 向 `POST /api/tasks` 提交标题，省略 `description`。 | HTTP 422。 | [test_create_task_missing_description](../../../tests/tasks/test_tasks_negative_code.py#L52) |

这组认证用例检查省略认证头时的响应。具体角色的操作权限通过真实后端场景进行验收。

本次运行的结果由技术日志记录。 [部署 #252 对应的 Test Gate 接口明细日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)
