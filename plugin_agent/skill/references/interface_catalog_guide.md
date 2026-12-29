# 接口目录使用指南

## 1. 目录来源（两份文档，已分别与 PDF 机械校验）

| 来源 `source_doc` | 文档 | 版本 | 页数 | 接口数 | id 前缀 |
|---|---|---|---|---|---|
| `product_v2.5` | 《USP 产品接口文档》 | V2.5 | 47 | 25（23 USP 提供 + 2 客户回调） | 无前缀（如 `task.create`） |
| `orchestration` | 《USP 对外接口文档·编排版》（面向上游 WCS/MES） | 2026-12-16 | 38 | 22（20 USP 提供 + 2 客户回调） | `flow.`（如 `flow.task.create`） |

- 生成：`plugin_agent/catalog/build_catalog.py` 把两份人工整理的 curated JSON 与对应的 PDF 原文逐项核对
  （method/path 在对应页出现、扫描漏登记路径），输出 `usp_interface_catalog.json`（`verification.verified_against_pdf=true`）。
- 接口方向：
  - `usp_provides`：USP 提供，插件调用（`base_url + path` 经 USP 网关）。
  - `customer_provides`：客户/插件提供回调地址，USP 主动 POST 过来（任务回调 / 节点回调，两族各 2 个）。

## 2. 两族怎么选

- **上游 WCS/MES 对接、编排开单/放行/扫描** → 编排版 `flow.*`（`/TaskFlow/usp/...`）。
- **直连调度基础 `/api/wcs/*`、需要机器人电量/坐标/是否载货等完整字段、历史插件** → V2.5 产品接口（无 `flow.` 前缀）。
- 同一能力两族都有时，按需求选一族并全程保持一致，不要混用枚举/ID 语义。

### 常见能力对照

| 能力 | V2.5（product_v2.5） | 编排版（orchestration） | 差异要点 |
|---|---|---|---|
| 创建任务 | `task.create` POST `/api/wcs/task` | `flow.task.create` POST `/TaskFlow/usp/task` | 编排版支持业务单号 `id` 幂等（响应 `sourceTaskId`）、`areaId` 自动选库、`releasePoints`、`needNotification`、`source`；V2.5 字段更少、无 releasePoints |
| 查询任务 | `task.query` GET `/api/tasks` | `flow.task.query` GET `/TaskFlow/usp/tasks` | 编排版有 `sourceTaskId` 过滤；状态 `CANCELLED`（V2.5 是 `CANCELED`）；节点状态枚举不同 |
| 批量取消 | `task.cancel_batch` POST `/api/tasks/cancel/batch` | `flow.task.cancel_batch` POST `/TaskFlow/usp/task/cancel/batch` | 编排版要求元素为数字字符串、只取消非终态 |
| 查询机器人 | `robot.query` GET `/api/robots`（字段全） | `flow.robot.query` GET `/TaskFlow/usp/robots`（精简 8 字段，含字符串 `paused/existError`，无电量坐标） | 要电量/坐标用 V2.5 |
| 前置/后置条件 | `task.precondition` / `task.postcondition` POST `/api/task/...` | `flow.task.precondition` / `flow.task.postcondition` POST `/TaskFlow/usp/task/...` | 编排版校验更严（数字 ID、RUNNING 等），错误码详细 |
| 流程级放行 | 无 | `flow.task.release` POST `/TaskFlow/usp/task/release` | 按 `releasePoints` 放行前置/后置/人工等待，`kind` 必填 |
| 重置库区扫描标志 | 无 | `flow.area.reset_scan` POST `/TaskFlow/areaTemplateBindings/resetScan` | 装卸业务结束后重新扫描库区 |
| 任务/节点回调 | `callback.task` / `callback.task_node` | `flow.callback.task` / `flow.callback.task_node` | 编排版有 `sourceTaskId`、重试 5 次、`needNotification`；节点回调时间不带 Z |
| 机器人命令 | `robot.command` POST `/api/robot/command` | `flow.robot.command` + `flow.robot.command_batch` POST `/api/robots/command` | 编排版命令类型更全（急停/路径重规划/货叉等），批量接口仅一句话说明 |
| 库位状态查询 | `storage.query` POST `/storagePlatform/storage/queryStorage` | `flow.storage.query` 同路径（亦支持 GET） | 编排版明确 `businessId` 为库位业务编号、filters 示例结构 |
| 更新锁区 | `traffic_lock.update` POST `/mapPlatform/trafficLock/update` | `flow.traffic_lock.update` POST `/api/uspAlgorithm/updateTrafficLockStatus` | **路径不同**，按所选族调用 |
| 消防锁区 | `fire_region.active/deactivate`（解除路径原文 `/api/fireRregion/deactivate`，疑似笔误） | `flow.fire_region.active/deactivate`（解除路径 `/api/fireRegion/deactivate`） | 编排版更正了拼写 |
| 机器人异常/诊断 | `robot.errors.query` / `robot.analysis.query` | `flow.robot.errors.query` / `flow.robot.analysis.query` | 同路径；V2.5 字段更全 |
| 一键休息/充电 | `robot.quick_rest` / `robot.quick_charge` | `flow.robot.quick_rest` / `flow.robot.quick_charge` | 编排版可带 `mapId/preferredPointId`（body 可空 {}） |
| 数字孪生 WebSocket | `socket.twin`（无细节） | `flow.ws.monitor` `ws://{host}:6040/socket/monitor/{mapId}`、`flow.ws.robots` `ws://{host}:6040/socket/robots` | 编排版给出完整地址与端口（6040 ≠ HTTP 6030） |

## 3. 两族响应信封

- 产品接口（`/api/...`、`/storagePlatform/...` 等）常见：`{"code": "0", "data": ..., "message": "操作成功", "pagination": {...}}`
- 编排版 `/TaskFlow/...` 常见：`{"code": 0, "data": ..., "msg": "操作成功", "error": null, "pagination": {...}}`（code 为整型；失败时 `error: {key, params}`）
- `UspClient.request()` 已兼容两种（`str(code) == "0"` 成功，错误消息取 `message`/`msg` + `error`）。

## 4. 工具用法

- `search_interfaces(query)`：按名称/描述/路径/字段检索，返回精简列表（`id`、`name`、`method`、`path`、`source_doc`、`summary`、`danger`）。
  - 例：`"编排 创建任务"`、`"TaskFlow 放行 flow.task.release"`、`"sourceTaskId 查询任务"`、`"库位 空满 状态"`、`"任务回调"`、`"机器人 电量 坐标"`。
- `get_interface(id)`：取完整定义（`params`、`request_example`、`response_fields`、`response_example`、`notes`、`error_codes`、`danger`、`source_doc`）。
  - `id` 也可传路径或名称（如 `/TaskFlow/usp/task`、`库位状态查询`）。

## 5. 文档中已知的不一致 / 注意事项（照目录 `notes` 执行）

| 接口 | 注意点 |
|---|---|
| `storage.query` / `flow.storage.query` | `filters` 请求示例为 `{"field":"occupyState","op":"eq","value":"FULL"}`（V2.5 字段表写 occupyState/op/value，按示例带 `field`）；`value`：`FULL`/`EMPTY`/`RESERVED` |
| `robot.query`（V2.5） | 响应示例 `runningState` 是数组（如 `["LOW_BATTERY"]`），字段表写字符串；解析兼容两种 |
| `robot.analysis.query`（V2.5） | 响应示例 `source`/`solution` 为数组，字段表写字符串；解析兼容 |
| `robot.command`（V2.5） | 示例里出现 `"type":"PAUSE"`、`"param":{}`，与字段表枚举/`parameters` 不一致；编排版 `flow.robot.command` 已更规范 |
| `fire_region.deactivate`（V2.5） | 原文 `/api/fireRregion/deactivate`（多一个 r），疑似笔误；编排版更正为 `/api/fireRegion/deactivate` |
| `task.cancel_batch` / `task.force_finish`（V2.5） | 请求体是任务Id字符串数组，文档无字段表/说明列有笔误 |
| `task.update_priority`（V2.5） | 需调度基础配置 `task_sorting_strategy=robot_group_priority_time` |
| `flow.task.create` | 请求体 `id` 是上游业务单号（响应/回调为 `sourceTaskId`）；条件/取消/放行用 USP 任务 ID（数字）；同单号未终态幂等；同源/目标库区补满互斥会拒绝（110557） |
| `flow.task.cancel_batch` | 元素须为数字字符串（USP 任务 ID），不能传 sourceTaskId；非数字返回 110402 |
| `flow.robot.query` | `paused`/`existError` 是字符串 `"true"/"false"`；**不含电量/坐标/载货**，需要时用 V2.5 `robot.query` |
| `flow.robot.command_batch` | 文档只在第 9 节一句话说明（`POST /api/robots/command`，命令对象数组），无独立示例/响应 |
| `flow.task.query` / `flow.callback.*` | 状态用 `CANCELLED`（双 L）；节点回调的 `startTime/endTime` 原样字符串不保证带 Z |

## 6. 危险接口（`danger=true`，默认禁用）

- V2.5：`robot.command`、`traffic_lock.update`、`fire_region.active`、`fire_region.deactivate`、`robot.quick_rest`、`robot.quick_charge`、`task.force_finish`、`task.force_finish_node`
- 编排版：`flow.robot.command`、`flow.robot.command_batch`、`flow.traffic_lock.update`、`flow.fire_region.active`、`flow.fire_region.deactivate`、`flow.robot.quick_rest`、`flow.robot.quick_charge`

确需使用必须在 `manifest.json` 设置 `"acknowledged_danger": true` 并在 README 说明风险。

## 7. 常用组合（供设计参考）

- 空满触发搬运（V2.5）：`storage.query`（查 FULL/EMPTY） + `task.create`（pick→drop） + `task.query`（在途去重）。
- 空满触发搬运（编排版）：`flow.storage.query`（FULL/EMPTY） + `flow.task.query`（按 sourceTaskId/状态查在途） + `flow.task.create`（业务单号 `id` 幂等）。
- 编排闸门：创建任务节点设 `precondition`/`postcondition=true` → 响应 `releasePoints` → 上游调用 `flow.task.release`（或 `flow.task.precondition/postcondition`）。
- 车辆状态上报：`robot.query`（坐标/速度/电量，V2.5）或 `flow.robot.query`（状态精简）+ `robot.errors.query`（故障）+ `task.query`（队列）。
- 回调驱动：创建任务时带 `notificationUrl` / `taskNodeList[].notificationUrl`，插件侧收 `callback.*` / `flow.callback.*`。
- 快速查在途：编排放行前用 `flow.robot.query`、`flow.task.query?sourceTaskId=...`；需要位置/电量时配合 V2.5 `robot.query`。
