# 主流程接口用例 · 工单状态与业务闭环

共 **6 条**，覆盖单次状态更新、提单接单和两条模拟闭环。用例通过 Mock 执行，表中结果是脚本的预期断言。真实测试站页面另有 [工单退回用例](UI-TICKET-RETURN-001.md)。 [主流程清单](../../../ci/flow-tests.txt) · [#252 接口运行记录](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-FLOW-001` | 工单进入处理中 | 使用测试登录凭据，目标为 Mock 中预置的工单 1。 | 向 `PATCH /api/tasks/1/status` 提交 `status=in_progress`。 | HTTP 200，响应中的状态为 `in_progress`。 | [test_status_transition_valid](../../../tests/tasks/test_tasks_code.py#L145) |
| `API-TASK-FLOW-002` | 直接关闭操作被拒绝 | 使用测试登录凭据，目标为 Mock 中预置的工单 1。 | 向 `PATCH /api/tasks/1/status` 提交 `status=closed`。 | HTTP 400。 | [test_status_transition_closed_invalid](../../../tests/tasks/test_tasks_code.py#L152) |
| `API-TASK-FLOW-003` | 关闭请求边界 | 使用测试登录凭据，目标仍为 Mock 中预置的工单 1。 | 向 `PATCH /api/tasks/1/status` 提交 `status=closed`。 | HTTP 400。该脚本执行的请求与上一条相同，实际覆盖直接提交关闭状态的行为。 | [test_status_transition_closed_reopen](../../../tests/tasks/test_tasks_code.py#L159) |
| `API-TASK-FLOW-004` | 提交 USP 使用问题后接单 | 提单人使用客户角色，接单人使用工程师角色。标题、描述使用同一条预设 USP 使用问题，类型为 `support`。 | 客户调用 `POST /api/tasks`，取得实际返回的工单号。工程师按该编号调用 `PATCH /api/tasks/{id}/assign`，将工单指给自己。 | 两次均为 HTTP 200。创建后标题、描述、创建人正确，状态为 `pending`，返回正整数编号。接单响应的编号一致、处理人为该工程师、状态为 `in_progress`。 | [test_submit_usp_usage_issue_and_engineer_accepts](../../../tests/tasks/test_tasks_code.py#L283) |
| `API-TASK-FLOW-005` | 建单到关闭 | 使用测试登录凭据。标题为「全链路验证任务」，描述为 `flow demo`，类型为 `bug`。 | 调用 `POST /api/tasks` 建单，沿用本次工单号，连续调用 `PATCH /api/tasks/{id}/status`，依次提交 `in_progress`、`resolved`、`closed`。 | 四次请求均为 HTTP 200。创建返回的标题一致，末次请求返回状态 `closed`。 | [test_full_flow_create_to_closed](../../../tests/tasks/test_tasks_code.py#L313) |
| `API-TASK-FLOW-006` | 从摇人咨询到提单人关闭 | 使用 Mock 提单人 U1、处理人 U2 和固定提问。草稿项目为 `Leo_test`，后续沿用本轮工单号。 | 创建会话、提问、准备草稿、确认提单、过滤与回查、接单、推进阶段、解决和关闭。具体检查见下表。 | 各请求返回 HTTP 200，业务断言逐步通过。同一张工单最终返回 `closed`，并有关闭时间。 | [test_call_qa_to_ticket_close](../../../tests/business_chain/test_call_to_ticket_close.py#L62) |

## 从摇人咨询到关闭的逐步检查

| 步骤 | 角色与操作 | 预期结果 |
| --- | --- | --- |
| 1 | U1 登录，创建摇人会话，再发送固定问题。 | 登录取得访问凭据。会话标题和发送的消息内容分别与输入一致。 |
| 2 | 调用模拟问答流，准备报障工单草稿，查询协商阶段。 | 响应流含 `draft_ready` 和指定处理人文字。草稿返回 `code=0`，类型为 `problem`，标题、项目和描述匹配。阶段列表依次为初步诊断、临时解决、最终解决。 |
| 3 | U1 确认提单并记下返回编号。 | 返回 `code=0`，工单状态为 `new`，创建人为 U1、处理人为 U2、项目为 `Leo_test`。 |
| 4 | U2 登录，筛选待接单，按工单号打开详情。 | 待处理列表包含该工单，详情的编号及处理人正确。 |
| 5 | U2 确认接单，完成初步诊断并提交下一阶段。 | 工单进入 `in_progress`，初步诊断已协商。阶段进入临时解决，协商标记为待确认。 |
| 6 | U1 确认临时解决，U2 完成该阶段，随后由 U1 确认最终解决。 | 临时解决确认后协商标记为真。推进到最终解决时先进入待确认，U1 确认后协商标记为真。 |
| 7 | U2 提交解决说明，U1 按号回查并关闭。 | U2 提交后状态为 `resolved` 且有解决时间，U1 回查仍为 `resolved`。关闭后返回 `closed` 且有关闭时间。 |
