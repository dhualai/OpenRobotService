# 主流程接口用例 · 工单指派与接单

共 **7 条**，由 [主流程接口清单](../../../ci/flow-tests.txt#L40)选中，默认使用 [Mock 接口夹具](../../../tests/conftest.py#L127)。每条用例从 [Mock 预置工单 1](../../../src/mocks/backend_mock.py#L1026)开始，初始状态为 `pending`，处理人为 `null`。表中实际覆盖为接口状态码和返回字段。[部署 #252 对应的 Test Gate 接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-ASSIGN-001` | 管理员将工单派给工程师 | 工单 `1` 未指派，使用管理员请求头，目标为 `engineer-01`。 | 调用 `PATCH /api/tasks/1/assign`，提交 `assigned_to=engineer-01`。 | HTTP 200，响应字段 `assigned_to` 为 `engineer-01`。 | [test_assign_engineer](../../../tests/tasks/test_tasks_code.py#L170) |
| `API-TASK-ASSIGN-002` | 指派后工单进入处理中 | 工单 `1` 待处理且未指派，使用管理员请求头，目标为 `engineer`。 | 调用 `PATCH /api/tasks/1/assign`，提交 `assigned_to=engineer`。 | HTTP 200，`assigned_to` 为 `engineer`，`status` 为 `in_progress`。 | [test_assign_status_in_progress](../../../tests/tasks/test_tasks_code.py#L177) |
| `API-TASK-ASSIGN-003` | 管理员指派给 `engineer-02` | 工单 `1` 未指派，使用管理员请求头。 | 调用 `PATCH /api/tasks/1/assign`，直接提交 `assigned_to=engineer-02`。 | HTTP 200，响应字段 `assigned_to` 为 `engineer-02`。 | [test_assign_admin_transfer](../../../tests/tasks/test_tasks_code.py#L184) |
| `API-TASK-ASSIGN-004` | 对未指派工单提交空处理人 | 工单 `1` 的处理人为 `null`，使用管理员请求头，请求中的处理人为空字符串。 | 调用 `PATCH /api/tasks/1/assign`，提交 `{"assigned_to": ""}`。 | HTTP 200，响应字段 `assigned_to` 为 `null`。 | [test_assign_clear](../../../tests/tasks/test_tasks_code.py#L191) |
| `API-TASK-ASSIGN-005` | 无既有处理人时指派 | 工单 `1` 未指派，使用管理员请求头，目标为 `engineer`。 | 调用 `PATCH /api/tasks/1/assign`，提交 `assigned_to=engineer`。 | HTTP 200，响应字段 `status` 为 `in_progress`。 | [test_assign_engineer_no_conflict](../../../tests/tasks/test_tasks_code.py#L198) |
| `API-TASK-ASSIGN-006` | 客户角色在 Mock 中接单 | 工单 `1` 未指派。使用测试配置中的 `customer` 角色凭据。 | 调用 `POST /api/auth/login` 取得客户角色令牌，再携该令牌调用 `PATCH /api/tasks/1/assign`，提交 `assigned_to=customer`。 | 指派接口返回 HTTP 200，`assigned_to` 为 `customer`，`status` 为 `in_progress`。 | [test_assign_customer_role](../../../tests/tasks/test_tasks_code.py#L205) |
| `API-TASK-ASSIGN-007` | 工程师角色在 Mock 中接单 | 工单 `1` 未指派。使用测试配置中的 `engineer` 角色凭据。 | 调用 `POST /api/auth/login` 取得工程师角色令牌，再携该令牌调用 `PATCH /api/tasks/1/assign`，提交 `assigned_to=engineer`。 | 指派接口返回 HTTP 200，`assigned_to` 为 `engineer`，`status` 为 `in_progress`。 | [test_assign_engineer_role](../../../tests/tasks/test_tasks_code.py#L213) |

`API-TASK-ASSIGN-003` 的脚本名包含 `transfer`，执行前工单仍未指派。第 4 条从空处理人开始，第 5 条从单个管理员请求开始。这三条的结果分别覆盖初次指派、空输入、无既有处理人时的状态流转。第 6、7 条的角色权限结论以 Mock 响应为准。
