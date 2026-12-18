# 接口目录使用指南

## 1. 目录来源

- 来源：《USP 产品接口文档》V2.5（47 页 PDF）。
- 生成：`plugin_agent/catalog/build_catalog.py` 把人工整理的 `curated_interfaces.json` 与 PDF 原文机械校验后输出
  `usp_interface_catalog.json`（`verification.verified_against_pdf=true` 表示 25 个接口路径与文档逐项核对通过）。
- 接口方向：
  - `usp_provides`（23 个）：USP 提供，插件调用（`base_url + path` 经 USP 网关）。
  - `customer_provides`（2 个）：客户/插件提供回调地址，USP 主动 POST 过来（2.1 任务回调、2.2 任务节点回调）。

## 2. 工具用法

- `search_interfaces(query)`：按名称/描述/路径/字段检索，返回精简列表（`id`、`name`、`method`、`path`、`summary`、`danger`）。
  - 例：`"库位 空满 状态"`、`"创建任务"`、`"查询任务"`、`"机器人 电量 坐标"`、`"任务回调"`、`"异常"`。
- `get_interface(id)`：取完整定义（`params`、`request_example`、`response_fields`、`response_example`、`notes`、`danger`）。
  - `id` 也可传路径或名称（如 `/api/wcs/task`、`库位状态查询`）。

## 3. 统一响应信封

```json
{"code": "0", "data": {}, "message": "操作成功", "pagination": {"page": 1, "pages": 1, "size": 10, "total": 1}}
```

- `code == "0"` 成功；否则异常，提示在 `message`（`data` 中也可能带细节）。
- `UspClient.request()` 已统一判断并返回 `data`。

## 4. 文档中已知的不一致 / 注意事项（照目录 `notes` 执行）

| 接口 | 注意点 |
|---|---|
| `storage.query` | `filters` 请求示例为 `{"field":"occupyState","op":"eq","value":"FULL"}`；字段表写 `occupyState/op/value`，**按请求示例结构（带 `field`）**。`value` 枚举：`FULL`/`EMPTY`/`RESERVED` |
| `robot.query` | 响应示例 `runningState` 是数组（如 `["LOW_BATTERY"]`），字段表写字符串；解析兼容两种 |
| `robot.analysis.query` | 响应示例 `source`/`solution` 为数组，字段表写字符串；解析兼容 |
| `robot.command` | 示例里出现 `"type":"PAUSE"`、`"param":{}`，与字段表枚举/`parameters` 不一致；非必要不用 |
| `fire_region.deactivate` | 文档 url 原文拼写 `/api/fireRregion/deactivate`（多一个 r），疑似笔误；按原文登记，使用前与 USP 确认 |
| `socket.twin` | 文档只有标题，无地址与消息协议，禁止臆造 |
| `task.cancel_batch` / `task.force_finish` | 请求体是任务Id字符串数组（示例 `["1","2"]`），文档无字段表或说明列有笔误 |
| `task.update_priority` | 需调度基础配置 `task_sorting_strategy=robot_group_priority_time` |

## 5. 危险接口（`danger=true`，默认禁用）

- `robot.command`（1.11）
- `traffic_lock.update`（1.15）
- `fire_region.active`（1.16）、`fire_region.deactivate`（1.17）
- `robot.quick_rest`（1.20）、`robot.quick_charge`（1.21）
- `task.force_finish`（1.22）、`task.force_finish_node`（1.23）

确需使用必须在 `manifest.json` 设置 `"acknowledged_danger": true` 并在 README 说明风险。

## 6. 常用组合（供设计参考）

- 空满触发搬运：`storage.query`（查 FULL/EMPTY） + `task.create`（pick→drop） + `task.query`（在途去重）。
- 车辆状态上报：`robot.query`（坐标/速度/电量/状态） + `robot.errors.query`（故障） + `task.query`（队列）。
- 回调驱动：创建任务时带 `notificationUrl`（任务回调）或在 `taskNodeList[].notificationUrl`（节点回调），插件侧收 2.1 / 2.2 回调。
- 任务闸门：创建任务节点设 `precondition`/`postcondition=true`，上游按需调 `task.precondition` / `task.postcondition`。
