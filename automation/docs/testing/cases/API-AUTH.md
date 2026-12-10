# 主流程接口用例 · 登录与鉴权

共 **12 条**，包括认证模块的 9 条和「我要摇人」模块的 3 条鉴权检查。均由 [Test Gate 主流程接口清单](../../../ci/flow-tests.txt)选中，默认使用 [Mock 后端](../../../tests/conftest.py#L127)模拟登录与鉴权响应。表中记录脚本实际检查的 HTTP 状态和响应字段，运行结果见对应的 Actions 报告。 [#252 对应的接口日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-AUTH-001` | 管理员登录 | 读取测试配置提供的管理员凭据。 | 向 `POST /api/auth/login` 提交用户名和密码。 | HTTP 200，响应字段 `token_type` 为 `bearer`。 | [test_login_admin](../../../tests/auth/test_auth_code.py#L29) |
| `API-AUTH-002` | 管理员输错密码 | Mock 管理员账号存在，使用错误密码。 | 向 `POST /api/auth/login` 提交该账号和错误密码。 | HTTP 401。 | [test_login_wrong_password](../../../tests/auth/test_auth_code.py#L39) |
| `API-AUTH-003` | 工程师登录 | 读取测试配置提供的工程师凭据。 | 向 `POST /api/auth/login` 提交用户名和密码。 | HTTP 200，响应字段 `token_type` 为 `bearer`。 | [test_login_engineer](../../../tests/auth/test_auth_code.py#L47) |
| `API-AUTH-004` | 客户登录 | 读取测试配置提供的客户凭据。 | 向 `POST /api/auth/login` 提交用户名和密码。 | HTTP 200，响应字段 `token_type` 为 `bearer`。 | [test_login_customer](../../../tests/auth/test_auth_code.py#L57) |
| `API-AUTH-005` | 登录时用户名为空 | 用户名为空字符串，密码字段有值。 | 向 `POST /api/auth/login` 提交这组数据。 | HTTP 422。 | [test_login_empty_username](../../../tests/auth/test_auth_code.py#L67) |
| `API-AUTH-006` | 登录时缺少用户名和密码 | 准备无请求体的登录请求。 | 调用 `POST /api/auth/login`。 | HTTP 422。 | [test_login_missing_fields](../../../tests/auth/test_auth_code.py#L75) |
| `API-AUTH-007` | 不存在的用户登录 | 使用 Mock 中不存在的用户 `nonexistent`，密码字段有值。 | 向 `POST /api/auth/login` 提交这组数据。 | HTTP 401。 | [test_login_user_not_found](../../../tests/auth/test_auth_code.py#L82) |
| `API-AUTH-008` | 未带登录凭证查当前用户 | 请求不携带 `Authorization`。 | 调用 `GET /api/auth/me`。 | HTTP 401。 | [test_me_unauthorized](../../../tests/auth/test_auth_code.py#L95) |
| `API-AUTH-009` | 管理员查当前用户 | 夹具已通过 Mock 登录取得管理员凭证。 | 携带凭证调用 `GET /api/auth/me`。 | HTTP 200，响应字段 `username` 为 `testadmin`。 | [test_me_admin](../../../tests/auth/test_auth_code.py#L102) |
| `API-AUTH-010` | 「我要摇人」用例中的错误密码检查 | Mock 管理员账号存在，使用错误密码。 | 向 `POST /api/auth/login` 提交该账号和错误密码。 | HTTP 401。 | [test_login_wrong_password](../../../tests/call/test_call_code.py#L322) |
| `API-AUTH-011` | 「我要摇人」用例中查当前用户 | 夹具已通过 Mock 登录取得管理员凭证。 | 携带凭证调用 `GET /api/auth/me`。 | HTTP 200，响应字段 `username` 为 `testadmin`。 | [test_me](../../../tests/call/test_call_code.py#L330) |
| `API-AUTH-012` | 「我要摇人」用例中无凭证查当前用户 | 请求不携带 `Authorization`。 | 调用 `GET /api/auth/me`。 | HTTP 401。 | [test_me_invalid_token](../../../tests/call/test_call_code.py#L338) |

`API-AUTH-012` 的脚本名写着 `invalid_token`，实际发送的是无 `Authorization` 的请求。因此这一条的实际覆盖是缺少凭证时返回 401。三个成功登录用例都断言 `token_type`，查询当前用户的用例断言 `username`。
