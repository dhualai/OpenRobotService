# 主流程接口用例 · 工单创建与查询

共 **9 条**，由 [主流程接口清单](../../../ci/flow-tests.txt#L28)选中。默认使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，每条用例通过夹具取得管理员请求头。表中预期结果对应脚本的 HTTP 和响应字段断言。[部署 #252 对应的 Test Gate 接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-CRUD-001` | 仅使用基础字段创建工单 | 标题 `Error E1001`，描述 `Robot fault`。 | 携带管理员请求头调用 `POST /api/tasks`，请求体仅包含 `title` 和 `description`。 | HTTP 200，响应字段 `status` 为 `pending`。 | [test_create_task_basic](../../../tests/tasks/test_tasks_code.py#L32) |
| `API-TASK-CRUD-002` | 带优先级和标签创建工单 | 标题 `Full task`，描述 `Full`，优先级 `high`，标签 `["urgent"]`。 | 携带管理员请求头调用 `POST /api/tasks`，提交 `title`、`description`、`priority` 和 `tags`。 | HTTP 200，响应字段 `priority` 为 `high`。 | [test_create_task_full_fields](../../../tests/tasks/test_tasks_code.py#L39) |
| `API-TASK-CRUD-003` | 空请求体创建工单 | 请求体为 `{}`，未提供标题或描述。 | 携带管理员请求头调用 `POST /api/tasks`，提交空对象。 | HTTP 422。 | [test_create_task_missing_title](../../../tests/tasks/test_tasks_code.py#L46) |
| `API-TASK-CRUD-004` | 标题为空时创建工单 | 标题为空字符串，未提供描述。 | 携带管理员请求头调用 `POST /api/tasks`，提交 `{"title": ""}`。 | HTTP 422。 | [test_create_task_empty_title](../../../tests/tasks/test_tasks_code.py#L53) |
| `API-TASK-CRUD-005` | 创建缺陷工单 | 标题 `Bug 任务`，描述 `Bug 描述`，类型 `bug`。 | 携带管理员请求头调用 `POST /api/tasks`，提交标题、描述和 `ticket_type=bug`。 | HTTP 200，响应字段 `ticket_type` 为 `bug`。 | [test_create_task_type_bug](../../../tests/tasks/test_tasks_code.py#L60) |
| `API-TASK-CRUD-006` | 用历史类型值创建需求工单 | 标题 `需求任务`，描述 `需求描述`，Mock 兼容历史类型 `requirement`。 | 携带管理员请求头调用 `POST /api/tasks`，提交标题、描述和 `ticket_type=requirement`。 | HTTP 200，响应字段 `ticket_type` 为 `requirement`。 | [test_create_task_type_requirement](../../../tests/tasks/test_tasks_code.py#L67) |
| `API-TASK-CRUD-007` | 创建支持工单 | 标题 `支持任务`，描述 `支持描述`，类型 `support`。 | 携带管理员请求头调用 `POST /api/tasks`，提交标题、描述和 `ticket_type=support`。 | HTTP 200，响应字段 `ticket_type` 为 `support`。 | [test_create_task_type_support](../../../tests/tasks/test_tasks_code.py#L74) |
| `API-TASK-CRUD-008` | 查询已存在的工单详情 | Mock 预置工单 `1`。 | 携带管理员请求头调用 `GET /api/tasks/1`。 | HTTP 200，响应字段 `id` 为整数 `1`。 | [test_get_task_detail](../../../tests/tasks/test_tasks_code.py#L113) |
| `API-TASK-CRUD-009` | 查询不存在的工单 | Mock 中没有工单 `99999`。 | 携带管理员请求头调用 `GET /api/tasks/99999`。 | HTTP 404。 | [test_get_task_not_found](../../../tests/tasks/test_tasks_code.py#L120) |

`API-TASK-CRUD-003` 和 `API-TASK-CRUD-004` 的 422 断言仅检查状态码，请求均同时缺少描述。`API-TASK-CRUD-002` 的字段断言只检查响应中的优先级。
