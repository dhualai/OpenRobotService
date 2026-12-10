# 我要摇人接口明细用例 · 会话和问答

共 **10 条**。Test Gate 的 **Run remaining API tests (advisory)** 使用 [Mock 后端](../../../tests/conftest.py#L127)运行。下表各请求使用有效的模拟登录凭证，会话编号 `1` 由 Mock 预置。实际结果见技术日志。 [#252 对应的接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-CALL-CONVERSATION-DETAIL-001` | 查询会话列表 | 使用默认列表条件。 | 调用 `GET /api/call/conversations`。 | HTTP 200。 | [test_list_conversations](../../../tests/call/test_call_code.py#L44) |
| `API-CALL-CONVERSATION-DETAIL-002` | 查询已有会话详情 | 使用预置会话 `1`。 | 调用 `GET /api/call/conversations/1`。 | HTTP 200，响应字段 `id` 为 `1`。 | [test_get_conversation_detail](../../../tests/call/test_call_code.py#L53) |
| `API-CALL-CONVERSATION-DETAIL-003` | 查询不存在的会话 | 使用 Mock 中不存在的会话编号 `99999`。 | 调用 `GET /api/call/conversations/99999`。 | HTTP 404。 | [test_get_conversation_not_found](../../../tests/call/test_call_code.py#L61) |
| `API-CALL-CONVERSATION-DETAIL-004` | 更新已有会话标题 | 使用预置会话 `1`，新标题为 `Updated conv`。 | 向 `PUT /api/call/conversations/1` 发送 `title`。 | HTTP 200，响应字段 `id` 为 `1`，`title` 为 `Updated conv`。 | [test_update_conversation](../../../tests/call/test_call_code.py#L69) |
| `API-CALL-CONVERSATION-DETAIL-005` | 更新不存在的会话 | 使用 Mock 中不存在的会话编号 `99999`，标题为 `x`。 | 向 `PUT /api/call/conversations/99999` 发送 `title`。 | HTTP 404。 | [test_update_conversation_not_found](../../../tests/call/test_call_code.py#L78) |
| `API-CALL-CONVERSATION-DETAIL-006` | 将会话标题改为空 | 使用预置会话 `1`，`title` 为空字符串。 | 向 `PUT /api/call/conversations/1` 发送空标题。 | HTTP 422。 | [test_update_conversation_empty_title](../../../tests/call/test_call_code.py#L86) |
| `API-CALL-CONVERSATION-DETAIL-007` | 删除已有会话 | 使用预置会话 `1`。 | 调用 `DELETE /api/call/conversations/1`。 | HTTP 204。 | [test_delete_conversation](../../../tests/call/test_call_code.py#L94) |
| `API-CALL-CONVERSATION-DETAIL-008` | 删除不存在的会话 | 使用 Mock 中不存在的会话编号 `99999`。 | 调用 `DELETE /api/call/conversations/99999`。 | HTTP 404。 | [test_delete_conversation_not_found](../../../tests/call/test_call_code.py#L102) |
| `API-CALL-CONVERSATION-DETAIL-009` | 调用流式问答入口 | 问题为 `Tell me`。 | 向 `POST /api/call/qa/ask/stream` 发送 `question`。 | HTTP 200。 | [test_ask_stream](../../../tests/call/test_call_code.py#L132) |
| `API-CALL-CONVERSATION-DETAIL-010` | 提交超时降级样例问题 | 问题为 `AI超时测试`。 | 向 `POST /api/call/qa/ask` 发送 `question`。 | HTTP 200，响应字段 `success` 为 `true`。 | [test_ask_ai_timeout_fallback](../../../tests/call/test_call_code.py#L141) |

会话列表和流式问答入口只检查状态码。超时降级样例走 Mock 的通用问答分支，即时返回成功，断言覆盖模拟响应的状态码和 `success` 字段。 [Mock 问答路由](../../../src/mocks/backend_mock.py#L611)
