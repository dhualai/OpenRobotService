# 技术回归接口用例 · 后台用户与角色

共 **19 条**，使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，属于 Test Gate 技术明细回归的 `api and not flow` 分组。表中预期结果对应脚本的 HTTP 和响应字段断言。实际运行结果见技术日志中的 **Run remaining API tests (advisory)**。[部署 #252 对应的 Test Gate 技术日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-ADMIN-USERS-ROLES-001` | 用户列表 | 使用管理员请求头。 | 调用 `GET /api/admin/users/`。 | HTTP 200。 | [test_users_list](../../../tests/admin/test_admin_code.py#L200) |
| `API-ADMIN-USERS-ROLES-002` | 无尾斜杠的用户列表入口 | 使用管理员请求头。 | 调用 `GET /api/admin/users` 一次。 | HTTP 200。 | [test_users_list_cache](../../../tests/admin/test_admin_code.py#L209) |
| `API-ADMIN-USERS-ROLES-003` | 删除预置管理员用户 | Mock 预置用户 `testadmin`，使用管理员请求头。 | 调用 `DELETE /api/admin/users/testadmin`。 | HTTP 204。 | [test_users_delete_cascade](../../../tests/admin/test_admin_code.py#L218) |
| `API-ADMIN-USERS-ROLES-004` | 工程师访问后台用户列表 | Mock 提供工程师角色凭据。 | 先调用 `POST /api/auth/login` 取得工程师令牌，再携此令牌调用 `GET /api/admin/users`。 | 用户列表接口返回 HTTP 403。 | [test_users_forbidden](../../../tests/admin/test_admin_code.py#L227) |
| `API-ADMIN-USERS-ROLES-005` | 未认证访问用户列表 | 请求不携带 `Authorization`。 | 调用 `GET /api/admin/users`。 | HTTP 401。 | [test_users_unauthorized](../../../tests/admin/test_admin_code.py#L237) |
| `API-ADMIN-USERS-ROLES-006` | 创建工程师用户 | 使用管理员请求头。新用户名 `newuser`，显示名 `New User`，角色 `engineer`，密码字段由用例提供。 | 调用 `POST /api/admin/users`，提交 `username`、`password`、`name` 和 `role`。 | HTTP 201，响应字段 `username` 为 `newuser`。 | [test_users_create](../../../tests/admin/test_admin_code.py#L244) |
| `API-ADMIN-USERS-ROLES-007` | 缺少用户名时创建用户 | 使用管理员请求头，请求不带请求体。 | 调用 `POST /api/admin/users`。 | HTTP 422。 | [test_users_create_missing_username](../../../tests/admin/test_admin_code.py#L253) |
| `API-ADMIN-USERS-ROLES-008` | 创建已存在的用户 | Mock 已有用户名 `testadmin`，使用管理员请求头。 | 调用 `POST /api/admin/users`，仅提交 `username=testadmin`。 | HTTP 409。 | [test_users_create_duplicate](../../../tests/admin/test_admin_code.py#L261) |
| `API-ADMIN-USERS-ROLES-009` | 更新预置管理员显示名 | Mock 预置用户 `testadmin`，使用管理员请求头，新显示名 `Admin Renamed`。 | 调用 `PUT /api/admin/users/testadmin`，提交 `name=Admin Renamed`。 | HTTP 200，响应字段 `username` 仍为 `testadmin`。 | [test_users_update](../../../tests/admin/test_admin_code.py#L269) |
| `API-ADMIN-USERS-ROLES-010` | 更新不存在的用户 | Mock 中没有用户 `nobody`，使用管理员请求头，新显示名 `x`。 | 调用 `PUT /api/admin/users/nobody`，提交 `name=x`。 | HTTP 404。 | [test_users_update_not_found](../../../tests/admin/test_admin_code.py#L278) |
| `API-ADMIN-USERS-ROLES-011` | 未认证创建用户 | 请求不携带 `Authorization`，用户名为 `x`。 | 调用 `POST /api/admin/users`，仅提交 `username=x`。 | HTTP 401。 | [test_users_create_unauthorized](../../../tests/admin/test_admin_code.py#L286) |
| `API-ADMIN-USERS-ROLES-012` | 角色列表 | 使用管理员请求头。 | 调用 `GET /api/admin/roles/`。 | HTTP 200。 | [test_roles_list](../../../tests/admin/test_admin_code.py#L299) |
| `API-ADMIN-USERS-ROLES-013` | 无尾斜杠的角色列表入口 | 使用管理员请求头。 | 调用 `GET /api/admin/roles` 一次。 | HTTP 200。 | [test_roles_list_cache](../../../tests/admin/test_admin_code.py#L308) |
| `API-ADMIN-USERS-ROLES-014` | 删除预置角色 | Mock 预置角色 `1`，使用管理员请求头。 | 调用 `DELETE /api/admin/roles/1`。 | HTTP 204。 | [test_roles_delete](../../../tests/admin/test_admin_code.py#L317) |
| `API-ADMIN-USERS-ROLES-015` | 创建角色 | 使用管理员请求头，新角色名为 `viewer`。 | 调用 `POST /api/admin/roles`，提交 `name=viewer`。 | HTTP 201，响应字段 `name` 为 `viewer`。 | [test_roles_create](../../../tests/admin/test_admin_code.py#L325) |
| `API-ADMIN-USERS-ROLES-016` | 缺少名称时创建角色 | 使用管理员请求头，请求不带请求体。 | 调用 `POST /api/admin/roles`。 | HTTP 422。 | [test_roles_create_missing_name](../../../tests/admin/test_admin_code.py#L334) |
| `API-ADMIN-USERS-ROLES-017` | 创建已存在的角色 | Mock 已有角色 `admin`，使用管理员请求头。 | 调用 `POST /api/admin/roles`，提交 `name=admin`。 | HTTP 409。 | [test_roles_create_duplicate](../../../tests/admin/test_admin_code.py#L342) |
| `API-ADMIN-USERS-ROLES-018` | 更新角色名称 | Mock 预置角色 `1`，使用管理员请求头，新角色名为 `superadmin`。 | 调用 `PUT /api/admin/roles/1`，提交 `name=superadmin`。 | HTTP 200，响应字段 `name` 为 `superadmin`。 | [test_roles_update](../../../tests/admin/test_admin_code.py#L350) |
| `API-ADMIN-USERS-ROLES-019` | 更新不存在的角色 | Mock 中没有角色 `999`，使用管理员请求头，新角色名为 `x`。 | 调用 `PUT /api/admin/roles/999`，提交 `name=x`。 | HTTP 404。 | [test_roles_update_not_found](../../../tests/admin/test_admin_code.py#L359) |

名称含 `cache` 的两条脚本均只发一次列表请求并断言 HTTP 200，覆盖列表入口的 Mock 响应。名称含 `cascade` 的用户删除用例只断言 HTTP 204，覆盖删除请求的 Mock 响应。更新用户的字段断言只检查 `username`。
