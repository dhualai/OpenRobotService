# 接口回归明细 · 工单操作、统计与 AI

这 10 条用例使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，`mock_auth_header` 提供有效的模拟登录凭证。使用工单编号 `1` 的用例从各自夹具取得预置工单。预期结果按脚本的实际断言填写。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-OPERATIONS-001` | 用非法类型创建工单 | 标题 `非法类型任务`，描述 `描述`，工单类型 `invalid`。 | 向 `POST /api/tasks` 发送 `title`、`description` 和 `ticket_type=invalid`。 | HTTP 400。 | [test_create_task_type_invalid](../../../tests/tasks/test_tasks_code.py#L81) |
| `API-TASK-OPERATIONS-002` | 查询工单列表 | 使用 Mock 的默认分页条件。 | 请求 `GET /api/tasks`。 | HTTP 200，响应中 `page=1`、`size=10`。 | [test_list_tasks](../../../tests/tasks/test_tasks_code.py#L88) |
| `API-TASK-OPERATIONS-003` | 核对默认分页 | 使用默认分页条件，请求省略 `page` 和 `size`。 | 请求 `GET /api/tasks`，核对分页字段。 | HTTP 200，响应中 `page=1`、`size=10`。 | [test_list_tasks_pagination](../../../tests/tasks/test_tasks_code.py#L96) |
| `API-TASK-OPERATIONS-004` | 按每页 200 条查询 | 分页参数 `size=200`。 | 请求 `GET /api/tasks?size=200`。 | HTTP 200，响应中 `size=200`。 | [test_list_tasks_size_200](../../../tests/tasks/test_tasks_code.py#L105) |
| `API-TASK-OPERATIONS-005` | 更新工单标题 | 工单编号 `1`，新标题 `Updated`。 | 向 `PUT /api/tasks/1` 发送 `title=Updated`。 | HTTP 200，响应中 `title` 为 `Updated`。 | [test_update_task](../../../tests/tasks/test_tasks_code.py#L127) |
| `API-TASK-OPERATIONS-006` | 删除现有工单 | 工单编号 `1`。 | 请求 `DELETE /api/tasks/1`。 | HTTP 204。 | [test_delete_task](../../../tests/tasks/test_tasks_code.py#L134) |
| `API-TASK-OPERATIONS-007` | 按关键词筛选 | 搜索词 `error`。 | 向 `POST /api/tasks/filter` 发送 `keyword=error`。 | HTTP 200。 | [test_filter_keyword](../../../tests/tasks/test_tasks_code.py#L243) |
| `API-TASK-OPERATIONS-008` | 查询工单状态统计 | 使用 Mock 的默认测试数据。 | 请求 `GET /api/tasks/stats/overview`。 | HTTP 200。 | [test_stats_overview](../../../tests/tasks/test_tasks_code.py#L251) |
| `API-TASK-OPERATIONS-009` | 请求 AI 自动指派 | 工单编号 `1`，Mock 的指派结果为 `engineer-01`。 | 调用 `POST /api/tasks/1/ai-assign`。 | HTTP 200，响应中 `task_id=1`、`assigned_to=engineer-01`、`method=auto`。 | [test_ai_assign](../../../tests/tasks/test_tasks_code.py#L263) |
| `API-TASK-OPERATIONS-010` | 请求 AI 工单分析 | 工单编号 `1`。 | 向 `POST /api/ai/task/analyze` 发送 `task_id=1`。 | HTTP 200，响应中 `task_id=1`。 | [test_ai_analyze_cache](../../../tests/tasks/test_tasks_code.py#L271) |

`002` 和 `003` 发出相同的请求，均检查默认分页。`004` 的断言只覆盖分页字段。筛选、统计和删除的断言只覆盖状态码。AI 分析用例虽然以缓存命名，脚本只发出一次模拟请求，断言范围是状态码和工单编号。

本次运行的结果由技术日志记录。 [部署 #252 对应的 Test Gate 接口明细日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)
