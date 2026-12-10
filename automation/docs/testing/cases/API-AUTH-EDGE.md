# 接口明细用例 · 登录边界与微信

共 **4 条**。Test Gate 的 **Run remaining API tests (advisory)** 使用 [Mock 后端](../../../tests/conftest.py#L127)执行这些用例。每次执行的通过、失败和跳过状态见技术日志。 [#252 对应的接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-AUTH-EDGE-001` | 查询微信健康状态 | 使用 Mock 的微信健康路由。 | 调用 `GET /api/wechat/health`。 | HTTP 200，响应字段 `code` 为数字 `200`。 | [test_wechat_health](../../../tests/auth/test_auth_code.py#L115) |
| `API-AUTH-EDGE-002` | 查询空微信标签列表 | Mock 初始标签集合为空。 | 调用 `GET /api/wechat`。 | HTTP 200，响应字段 `tags` 为 `[]`。 | [test_wechat_tags](../../../tests/auth/test_auth_code.py#L123) |
| `API-AUTH-EDGE-003` | 提交微信回调样例 | JSON 请求体中的 `xml` 为 `<xml/>`。 | 向 `POST /api/wechat` 发送样例请求。 | HTTP 200，响应中的 `tag.name` 为空字符串。 | [test_wechat_callback](../../../tests/auth/test_auth_code.py#L131) |
| `API-AUTH-EDGE-004` | 登录时密码为空 | 使用已有 Mock 管理员账号，`password` 为空字符串。 | 向 `POST /api/auth/login` 提交这组数据。 | HTTP 422。 | [test_login_empty_password](../../../tests/call/test_call_code.py#L345) |

微信回调样例在 Mock 中实际进入标签创建分支，省略标签名时返回空名称。本用例的断言范围是该模拟响应。 [Mock 微信路由](../../../src/mocks/backend_mock.py#L547)
