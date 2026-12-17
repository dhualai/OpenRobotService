# 技术回归接口用例 · 工单总览、项目、风险与看板

共 **17 条**，使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，属于 Test Gate 技术明细回归的 `api and not flow` 分组。表中预期结果对应脚本的 HTTP 和响应字段断言。实际运行结果见技术日志中的 **Run remaining API tests (advisory)**。[部署 #252 对应的 Test Gate 技术日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-ADMIN-PROJECTS-RISKS-001` | 工单列表 | 使用管理员请求头。 | 调用 `GET /api/admin/tickets`，请求不带筛选参数。 | HTTP 200。 | [test_tickets_list](../../../tests/admin/test_admin_code.py#L36) |
| `API-ADMIN-PROJECTS-RISKS-002` | 工单统计 | 使用管理员请求头。 | 调用 `GET /api/admin/tickets/stats`。 | HTTP 200。 | [test_tickets_stats](../../../tests/admin/test_admin_code.py#L45) |
| `API-ADMIN-PROJECTS-RISKS-003` | 项目列表 | 使用管理员请求头。 | 调用 `GET /api/admin/projects`，请求不带筛选参数。 | HTTP 200。 | [test_projects_list](../../../tests/admin/test_admin_code.py#L58) |
| `API-ADMIN-PROJECTS-RISKS-004` | 创建项目 | 使用管理员请求头，项目名为 `Test Project`。 | 调用 `POST /api/admin/projects`，提交 `name=Test Project`。 | HTTP 200，响应字段 `name` 为 `Test Project`。 | [test_projects_create](../../../tests/admin/test_admin_code.py#L67) |
| `API-ADMIN-PROJECTS-RISKS-005` | 查询不存在的项目 | Mock 中没有项目 `999`，使用管理员请求头。 | 调用 `GET /api/admin/projects/999`。 | HTTP 404。 | [test_projects_detail_not_found](../../../tests/admin/test_admin_code.py#L76) |
| `API-ADMIN-PROJECTS-RISKS-006` | 更新项目 | Mock 预置项目 `1`，使用管理员请求头，新名称为 `Updated Project`。 | 调用 `PUT /api/admin/projects/1`，提交 `name=Updated Project`。 | HTTP 200，`id` 为整数 `1`，`name` 为 `Updated Project`。 | [test_projects_update](../../../tests/admin/test_admin_code.py#L84) |
| `API-ADMIN-PROJECTS-RISKS-007` | 更新不存在的项目 | Mock 中没有项目 `999`，使用管理员请求头，新名称为 `x`。 | 调用 `PUT /api/admin/projects/999`，提交 `name=x`。 | HTTP 404。 | [test_projects_update_not_found](../../../tests/admin/test_admin_code.py#L93) |
| `API-ADMIN-PROJECTS-RISKS-008` | 删除项目 | Mock 预置项目 `1`，使用管理员请求头。 | 调用 `DELETE /api/admin/projects/1`。 | HTTP 204。 | [test_projects_delete](../../../tests/admin/test_admin_code.py#L101) |
| `API-ADMIN-PROJECTS-RISKS-009` | 删除不存在的项目 | Mock 中没有项目 `999`，使用管理员请求头。 | 调用 `DELETE /api/admin/projects/999`。 | HTTP 404。 | [test_projects_delete_not_found](../../../tests/admin/test_admin_code.py#L109) |
| `API-ADMIN-PROJECTS-RISKS-010` | 风险列表 | 使用管理员请求头。 | 调用 `GET /api/admin/projects/risks`，请求不带筛选参数。 | HTTP 200。 | [test_risks_list](../../../tests/admin/test_admin_code.py#L122) |
| `API-ADMIN-PROJECTS-RISKS-011` | 创建风险 | 使用管理员请求头，风险名为 `Risk A`，等级为 `high`。 | 调用 `POST /api/admin/projects/risks`，提交 `name=Risk A`、`level=high`。 | HTTP 200，响应字段 `name` 为 `Risk A`。 | [test_risks_create](../../../tests/admin/test_admin_code.py#L131) |
| `API-ADMIN-PROJECTS-RISKS-012` | 缺少名称时创建风险 | 使用管理员请求头，请求不带请求体。 | 调用 `POST /api/admin/projects/risks`。 | HTTP 422。 | [test_risks_create_missing_name](../../../tests/admin/test_admin_code.py#L140) |
| `API-ADMIN-PROJECTS-RISKS-013` | 更新风险等级 | Mock 预置风险 `R1`，使用管理员请求头，新等级为 `low`。 | 调用 `PUT /api/admin/projects/risks/R1`，提交 `level=low`。 | HTTP 200，`risk_code` 为 `R1`，`level` 为 `low`。 | [test_risks_update](../../../tests/admin/test_admin_code.py#L148) |
| `API-ADMIN-PROJECTS-RISKS-014` | 更新不存在的风险 | Mock 中没有风险 `R999`，使用管理员请求头，新等级为 `low`。 | 调用 `PUT /api/admin/projects/risks/R999`，提交 `level=low`。 | HTTP 404。 | [test_risks_update_not_found](../../../tests/admin/test_admin_code.py#L157) |
| `API-ADMIN-PROJECTS-RISKS-015` | 删除风险 | Mock 预置风险 `R1`，使用管理员请求头。 | 调用 `DELETE /api/admin/projects/risks/R1`。 | HTTP 204。 | [test_risks_delete](../../../tests/admin/test_admin_code.py#L165) |
| `API-ADMIN-PROJECTS-RISKS-016` | 删除不存在的风险 | Mock 中没有风险 `R999`，使用管理员请求头。 | 调用 `DELETE /api/admin/projects/risks/R999`。 | HTTP 404。 | [test_risks_delete_not_found](../../../tests/admin/test_admin_code.py#L173) |
| `API-ADMIN-PROJECTS-RISKS-017` | 工单看板汇总 | 使用管理员请求头。 | 调用 `GET /api/admin/dashboard/tickets/summary`。 | HTTP 200。 | [test_dashboard_summary](../../../tests/admin/test_admin_code.py#L186) |

列表、统计和看板用例的断言范围为 HTTP 状态码。风险列表使用夹具预置的数据，脚本只检查状态码。创建风险只断言名称，更新风险同时断言编号和等级。
