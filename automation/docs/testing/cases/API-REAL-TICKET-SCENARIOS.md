# 真实后端 · 工单状态与协作

CI 在临时后端和 MySQL 中运行这 6 条工单场景。U1 是测试管理员兼提单人，U3 是普通处理人。每条都创建自己的测试工单并使用返回的 ID。文中的 `{id}` 均指本条用例创建的工单。

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-REAL-TICKET-001` | 普通处理人不能撤回，提单人可以撤回 | U1 新建工单并指派给普通处理人 U3。 | U3 调用 `PATCH /api/tasks/{id}/status` 提交 `canceled`，再由 U1 提交相同请求。 | U3 收到 HTTP 403，U1 收到 HTTP 200 且状态为 `canceled`。 | [test_cancel_only_creator](../../../tests/real/test_ticket_scenarios.py#L164) |
| `API-REAL-TICKET-002` | 处理人申请暂停，提单人确认 | U1 新建工单并指派 U3，读取第一个阶段的 ID。 | U3 调用 `respond` 接单，通过状态接口带原因申请暂停。U1 确认暂停。 | 三步均返回 HTTP 200，状态依次为 `in_progress`、`pending_requested`、`pending`。 | [test_pause_request_then_confirm](../../../tests/real/test_ticket_scenarios.py#L185) |
| `API-REAL-TICKET-003` | 未接单时申请暂停被拒绝 | U1 新建工单并指派 U3，保持 `new`。 | U3 直接向状态接口提交 `pending_requested`。 | HTTP 400。 | [test_pause_rejected_when_not_in_progress](../../../tests/real/test_ticket_scenarios.py#L227) |
| `API-REAL-TICKET-004` | 确认无法解决后，处理人恢复处理 | U1 新建工单并指派 U3，读取阶段 ID，准备一条无法解决原因。 | U3 接单，带原因提交 `unsolvable_requested`。U1 确认 `unsolvable`，U3 再提交 `in_progress`。 | 四步均返回 HTTP 200。确认后的状态为 `unsolvable`，恢复后的状态为 `in_progress`。 | [test_unsolvable_then_restore](../../../tests/real/test_ticket_scenarios.py#L241) |
| `API-REAL-TICKET-005` | 只有已解决工单能打回 | 将新工单指派给 U3，读取阶段 ID，准备阶段截止时间。 | U1 对新工单调用 `reopen-step`。随后由 U3 接单、推进阶段，U1 逐段确认。U3 提交已解决后，U1 再打回到首个阶段。 | 第一次打回返回 HTTP 400。接单、阶段推进和确认、提交已解决均返回 HTTP 200。第二次打回返回 HTTP 200 且状态为 `in_progress`。 | [test_reopen_only_from_resolved](../../../tests/real/test_ticket_scenarios.py#L282) |
| `API-REAL-TICKET-006` | 评论可查且可提交已读 | U1 新建工单并指派 U3，准备一条公开的纯文字评论。 | U1 创建评论并记录评论 ID。U3 查询评论列表，再提交已读。U1 按该评论 ID 查询已读回执。 | 四个接口均返回 HTTP 200。U3 的评论列表包含新评论 ID，回执查询验证 HTTP 状态。 | [test_comment_and_read_receipt](../../../tests/real/test_ticket_scenarios.py#L362) |

脚本在收尾阶段会尝试作废本条用例创建的工单。本次运行的结果由技术日志记录。 [部署 #252 对应的真实后端工单场景日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880314)
