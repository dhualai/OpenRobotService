# 我要摇人接口明细用例 · 消息和催办备注

共 **10 条**。Test Gate 的 **Run remaining API tests (advisory)** 使用 [Mock 后端](../../../tests/conftest.py#L127)运行。下表各请求使用有效的模拟登录凭证，消息编号 `1` 和工单编号 `1` 由 Mock 预置。实际结果见技术日志。 [#252 对应的接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-CALL-MESSAGES-001` | 发送消息 | 消息内容为 `Test message`。 | 向 `POST /api/call/messages` 发送 `content`。 | HTTP 200，响应字段 `content` 为 `Test message`。 | [test_send_message](../../../tests/call/test_call_code.py#L155) |
| `API-CALL-MESSAGES-002` | 查询消息列表 | 查询参数 `conversation_id=1`，Mock 初始消息数为 `1`。 | 调用 `GET /api/call/messages?conversation_id=1`。 | HTTP 200，响应字段 `total` 为 `1`。 | [test_list_messages](../../../tests/call/test_call_code.py#L164) |
| `API-CALL-MESSAGES-003` | 查询消息列表缺少会话编号 | 省略查询参数 `conversation_id`。 | 调用 `GET /api/call/messages`。 | HTTP 422。 | [test_list_messages_missing_conv](../../../tests/call/test_call_code.py#L172) |
| `API-CALL-MESSAGES-004` | 查询已有消息详情 | 使用预置消息 `1`。 | 调用 `GET /api/call/messages/1`。 | HTTP 200，响应字段 `id` 为 `1`。 | [test_get_message_detail](../../../tests/call/test_call_code.py#L180) |
| `API-CALL-MESSAGES-005` | 查询不存在的消息 | 使用 Mock 中不存在的消息编号 `99999`。 | 调用 `GET /api/call/messages/99999`。 | HTTP 404。 | [test_get_message_not_found](../../../tests/call/test_call_code.py#L188) |
| `API-CALL-MESSAGES-006` | 更新已有消息 | 使用预置消息 `1`，新内容为 `Updated`。 | 向 `PUT /api/call/messages/1` 发送 `content`。 | HTTP 200，响应字段 `id` 为 `1`，`content` 为 `Updated`。 | [test_update_message](../../../tests/call/test_call_code.py#L196) |
| `API-CALL-MESSAGES-007` | 更新不存在的消息 | 使用 Mock 中不存在的消息编号 `99999`，内容为 `x`。 | 向 `PUT /api/call/messages/99999` 发送 `content`。 | HTTP 404。 | [test_update_message_not_found](../../../tests/call/test_call_code.py#L205) |
| `API-CALL-MESSAGES-008` | 删除已有消息 | 使用预置消息 `1`。 | 调用 `DELETE /api/call/messages/1`。 | HTTP 204。 | [test_delete_message](../../../tests/call/test_call_code.py#L213) |
| `API-CALL-MESSAGES-009` | 删除不存在的消息 | 使用 Mock 中不存在的消息编号 `99999`。 | 调用 `DELETE /api/call/messages/99999`。 | HTTP 404。 | [test_delete_message_not_found](../../../tests/call/test_call_code.py#L221) |
| `API-CALL-MESSAGES-010` | 催办备注超过 10,000 字符 | 使用预置工单 `1`，备注由 10,001 个「催」字组成。 | 向 `POST /api/tasks/cuiban-notification` 发送 `task_id=1` 和超长 `note`。 | HTTP 422。 | [test_cuiban_long_note](../../../tests/call/test_call_code.py#L288) |

消息列表脚本只检查 `total`，Mock 路由检查是否传入会话查询参数后返回其消息集合。催办明细只检查超长备注时的响应状态。 [Mock 消息路由](../../../src/mocks/backend_mock.py#L620)
