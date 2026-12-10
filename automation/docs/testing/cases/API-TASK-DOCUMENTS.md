# 接口回归明细 · 工单文档、操作日志与关联

这 7 条用例使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，`mock_auth_header` 提供有效的模拟登录凭证。每条由 `_new_task` 调用 `POST /api/tasks` 创建工单，标题为 `文档链路测试任务`，描述为 `文档接口测试前置`。建单的断言为 HTTP 200，后续 `{id}` 使用该次返回的编号。 [建单准备步骤](../../../tests/tasks/test_tasks_documents_code.py#L23)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-DOCUMENTS-001` | 查新工单的默认规格文档 | 使用新建工单 `{id}`，文档为初始状态。 | 请求 `GET /api/tasks/{id}/spec-doc`。 | HTTP 200，`content` 为空字符串，`revision=1`。 | [test_spec_doc_get_default](../../../tests/tasks/test_tasks_documents_code.py#L37) |
| `API-TASK-DOCUMENTS-002` | 更新规格文档 | 使用新建工单 `{id}`，文档内容 `完整问题描述`。 | 向 `PUT /api/tasks/{id}/spec-doc` 发送 `content`。 | HTTP 200，`content` 为 `完整问题描述`，`revision=2`。 | [test_spec_doc_put_revision](../../../tests/tasks/test_tasks_documents_code.py#L46) |
| `API-TASK-DOCUMENTS-003` | 提交空规格文档 | 使用新建工单 `{id}`，`content` 为空字符串。 | 向 `PUT /api/tasks/{id}/spec-doc` 发送空内容字段。 | HTTP 422。 | [test_spec_doc_put_empty](../../../tests/tasks/test_tasks_documents_code.py#L56) |
| `API-TASK-DOCUMENTS-004` | 查新工单的操作日志 | 使用新建工单 `{id}`。 | 请求 `GET /api/tasks/{id}/operation-logs`。 | HTTP 200，`items=[]`、`total=0`。 | [test_operation_logs_empty](../../../tests/tasks/test_tasks_documents_code.py#L65) |
| `API-TASK-DOCUMENTS-005` | 创建工单关联 | 来源为新建工单 `{id}`，目标直接使用固定编号 `999`，关系类型为 `predecessor`。 | 向 `POST /api/tasks/{id}/relations` 发送 `target_task_id=999` 和 `relation_type=predecessor`。 | HTTP 200，`source_task_id` 为本轮 `{id}`，`target_task_id=999`。 | [test_relation_create](../../../tests/tasks/test_tasks_documents_code.py#L74) |
| `API-TASK-DOCUMENTS-006` | 创建关联缺少目标工单号 | 使用新建工单 `{id}`，关联请求体为 `{}`。 | 向 `POST /api/tasks/{id}/relations` 发送空对象，省略 `target_task_id`。 | HTTP 422。 | [test_relation_create_missing_target](../../../tests/tasks/test_tasks_documents_code.py#L85) |
| `API-TASK-DOCUMENTS-007` | 查新工单的关联列表及关系树 | 使用同一张新建工单 `{id}`。 | ① 请求 `GET /api/tasks/{id}/relations`。② 请求 `GET /api/tasks/{id}/relations/tree`。 | 两次均为 HTTP 200。列表返回 `total=0`，树的 `task_id` 等于本轮 `{id}`。 | [test_relation_list_and_tree](../../../tests/tasks/test_tasks_documents_code.py#L94) |

创建关联只核对来源和目标编号。查询关系树只核对树的工单编号。

本次运行的结果由技术日志记录。 [部署 #252 对应的 Test Gate 接口明细日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)
