# 技术回归接口用例 · 后台报告、导出与资源

共 **7 条**，使用 [Mock 接口夹具](../../../tests/conftest.py#L127)，属于 Test Gate 技术明细回归的 `api and not flow` 分组。表中预期结果对应脚本的 HTTP 和响应字段断言。实际运行结果见技术日志中的 **Run remaining API tests (advisory)**。[部署 #252 对应的 Test Gate 技术日志](https://github.com/dhualai/OpenRobotService/actions/runs/48271326973/job/148189880530)

| 用例编号 | 场景 | 前置条件与测试数据 | 执行步骤 | 预期结果 | 自动化脚本 |
| --- | --- | --- | --- | --- | --- |
| `API-ADMIN-REPORTS-RESOURCES-001` | 请求生成日报 | 使用管理员请求头，报告类型为 `daily`。 | 调用 `POST /api/admin/daily-reports`，提交 `type=daily`。 | HTTP 200，响应字段 `status` 为 `generated`。 | [test_daily_report](../../../tests/admin/test_admin_code.py#L372) |
| `API-ADMIN-REPORTS-RESOURCES-002` | 请求生成周报 | 使用管理员请求头，报告类型为 `weekly`。 | 调用 `POST /api/admin/daily-reports`，提交 `type=weekly`。 | HTTP 200，响应字段 `type` 为 `weekly`。 | [test_weekly_report](../../../tests/admin/test_admin_code.py#L381) |
| `API-ADMIN-REPORTS-RESOURCES-003` | 提交项目数据导出请求 | 使用管理员请求头，项目路径参数为 `P001`，格式为 `xlsx`。 | 调用 `POST /api/admin/export/project/P001`，提交 `format=xlsx`。 | HTTP 200，响应字段 `status` 为 `processing`。 | [test_export](../../../tests/admin/test_admin_code.py#L394) |
| `API-ADMIN-REPORTS-RESOURCES-004` | 提交报表导出请求 | 使用管理员请求头，项目路径参数为 `P001`，格式为 `xlsx`。 | 调用 `POST /api/admin/export/project/P001`，提交 `format=xlsx`。 | HTTP 200，响应字段 `status` 为 `processing`。 | [test_export_report](../../../tests/admin/test_admin_code.py#L403) |
| `API-ADMIN-REPORTS-RESOURCES-005` | 查询资源列表 | 使用管理员请求头，Mock 返回空列表。 | 调用 `GET /api/admin/resource-manager/resources`。 | HTTP 200，响应字段 `total` 为整数 `0`。 | [test_resources_list](../../../tests/admin/test_admin_code.py#L417) |
| `API-ADMIN-REPORTS-RESOURCES-006` | 创建文件类型资源 | 使用管理员请求头，资源名为 `file.docx`，类型为 `file`。 | 调用 `POST /api/admin/resource-manager/resources`，提交 `name=file.docx`、`type=file`。 | HTTP 200，响应字段 `name` 为 `file.docx`。 | [test_resources_create](../../../tests/admin/test_admin_code.py#L425) |
| `API-ADMIN-REPORTS-RESOURCES-007` | 查询编号 1 的资源响应 | 使用管理员请求头，请求资源编号 `1`，Mock 按路径返回对应编号。 | 调用 `GET /api/admin/resource-manager/resources/1`。 | HTTP 200，响应字段 `id` 为整数 `1`。 | [test_resources_detail](../../../tests/admin/test_admin_code.py#L434) |

两条导出用例采用相同请求和断言，覆盖提交后返回 `processing`。报告用例检查 Mock 的状态或类型字段。资源详情用例独立发出 GET 请求，检查路径编号的响应。
