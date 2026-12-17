# 我要摇人接口用例 · 会话、问答与转工单

这 6 条用例是 [主流程清单](../../../ci/flow-tests.txt#L11) 中的会话、问答和转工单检查。`mock_api_client` 在 Test Gate 中请求模拟后端。表中的预期结果仅列脚本实际断言的状态码和响应字段。需要认证时，由 `mock_auth_header` 提供有效的模拟登录凭证。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-CALL-CONVERSATION-001` | 创建会话 | 带有效模拟登录凭证，标题为 `New conversation`。 | 向 `POST /api/call/conversations` 发送 `title`。 | HTTP 200，响应中的 `title` 为 `New conversation`。 | [test_create_conversation](../../../tests/call/test_call_code.py#L35) |
| `API-CALL-CONVERSATION-002` | 提交正常问题 | 带有效模拟登录凭证，问题为 `How to reset?`。 | 向 `POST /api/call/qa/ask` 发送 `question`。 | HTTP 200，响应中的 `success` 为 `true`。 | [test_ask_question](../../../tests/call/test_call_code.py#L115) |
| `API-CALL-CONVERSATION-003` | 提交空问题 | 带有效模拟登录凭证，`question` 为空字符串。 | 向 `POST /api/call/qa/ask` 发送空问题。 | HTTP 422。 | [test_ask_empty_question](../../../tests/call/test_call_code.py#L124) |
| `API-CALL-CONVERSATION-004` | 从已有会话转工单 | 带有效模拟登录凭证，Mock 预置 `conversation_id=1`。 | 向 `POST /api/ai/qa/submit` 发送 `conversation_id=1`。 | HTTP 200，响应中的 `status` 为 `created`。 | [test_submit_ticket](../../../tests/call/test_call_code.py#L358) |
| `API-CALL-CONVERSATION-005` | 未登录转工单 | 使用 Mock 预置会话 `1`，请求不带认证头。 | 向 `POST /api/ai/qa/submit` 发送 `conversation_id=1`。 | HTTP 401。 | [test_submit_ticket_unauthorized](../../../tests/call/test_call_code.py#L367) |
| `API-CALL-CONVERSATION-006` | 提问、转工单与确认派单 | 带有效模拟登录凭证，使用固定问题 `help`、预置会话 `1` 和预置工单 `1`。 | ① 调用 `POST /api/call/qa/ask` 提问。② 调用 `POST /api/ai/qa/submit`，传 `conversation_id=1`。③ 调用 `POST /api/ai/qa/ticket/ack`，传 `ticket_id=1`。 | 三次请求均为 HTTP 200。按顺序断言 `success=true`、`status=created`、`status=acknowledged`。 | [test_full_flow_ask_submit_ack](../../../tests/call/test_call_code.py#L380) |

问答用例检查模拟接口是否接收请求。三步场景用 Mock 固定编号检查接口顺序和状态，真实站的工单闭环及模型回答质量各有独立的验收证据。

各次的通过、失败和跳过结果见 Test Gate 对应运行的 **Run main-flow API tests**。 [部署 #252 对应的 Test Gate 接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)
