# 主流程接口用例 · 工单评论与阶段协商

共 **5 条**，覆盖评论、响应当前阶段以及完成阶段的正常与异常场景。用例通过 Mock 执行，阶段用例每次创建新工单并使用本轮编号。 [主流程清单](../../../ci/flow-tests.txt) · [#252 接口运行记录](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-TASK-COLLAB-001` | 添加工单评论 | 使用测试登录凭据，目标为 Mock 中预置的工单 1，输入评论 `Checking...`。 | 调用 `POST /api/tasks/1/comments` 提交评论。 | HTTP 201。 | [test_comment_create](../../../tests/tasks/test_tasks_code.py#L225) |
| `API-TASK-COLLAB-002` | 给不存在的工单评论 | 使用测试登录凭据，目标编号为不存在的 99999，输入评论 `x`。 | 调用 `POST /api/tasks/99999/comments` 提交评论。 | HTTP 404。 | [test_comment_task_not_found](../../../tests/tasks/test_tasks_code.py#L232) |
| `API-TASK-COLLAB-003` | 响应当前阶段 | 准备一张新建 Mock 工单，当前阶段编号为 1。 | 调用 `POST /api/tasks/{id}/respond`，提交 `curr_step_id=1`。 | HTTP 200，响应的当前阶段编号是 1，`curr_step_agreed=true`。 | [test_task_respond](../../../tests/tasks/test_tasks_documents_code.py#L105) |
| `API-TASK-COLLAB-004` | 未达成一致时完成阶段 | 准备一张新建 Mock 工单，当前阶段待协商。 | 直接调用 `POST /api/tasks/{id}/complete-step`，提交 `next_step_id=2`。 | HTTP 400。 | [test_complete_step_not_agreed](../../../tests/tasks/test_tasks_documents_code.py#L115) |
| `API-TASK-COLLAB-005` | 达成一致后推进下一阶段 | 准备一张新建 Mock 工单，当前阶段 1，目标阶段 2。 | 先调用 `POST /api/tasks/{id}/respond` 确认阶段 1，再调用 `POST /api/tasks/{id}/complete-step` 提交 `next_step_id=2`。 | 两次均为 HTTP 200。末次响应的当前阶段编号变为 2，`curr_step_agreed=false`，等待新一轮协商。 | [test_complete_step_ok](../../../tests/tasks/test_tasks_documents_code.py#L124) |
