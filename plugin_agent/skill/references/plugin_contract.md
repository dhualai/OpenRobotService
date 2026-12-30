# 插件契约与冒烟场景

## 1. 目录结构（service 插件）

```
<plugin_id>/
├─ manifest.json         # 必填，见 manifest_schema.md
├─ plugin.py             # 必填，暴露 run_once(config: dict) -> dict
├─ usp_client.py         # 模板自带：UspClient；通常无需修改
├─ config.example.json   # 必填：配置样例（冒烟/交付默认用它）
├─ README.md             # 必填：用途、配置项、规则说明、接口清单、假设
└─ tests/
   └─ test_*.py          # 必填：pytest 单测（至少 1 个测试函数）
```

## 2. 运行契约

- `plugin.py` 暴露 `def run_once(config: dict) -> dict`：
  - 每次调用完成一个轮询周期，返回可 JSON 序列化的摘要 dict（例如 `{"created": 1, "task_id": "..."}`）。
  - 导入 `plugin.py` 时不得产生网络请求或其他副作用。
  - 配置键：
    - `usp_base_url`（必填，冒烟时由 Runner 指向本地 Mock）；
    - `usp_token`（可选，Bearer Token）；
    - `http_timeout_seconds`（可选，默认 10）；
    - 其余业务配置自定（如库位列表、轮询间隔），并同步写入 `config_schema`。
- `UspClient.request(method, path, *, params=None, json_body=None)`：
  - 自动拼接 `usp_base_url` + `path`；
  - 返回响应信封中的 `data`；`code != "0"` 抛出 `ApiError`；
  - 网络失败有限重试后抛 `ApiError`。

## 3. 服务插件冒烟场景（`smoke_test`）

Runner 启动本地 Mock USP（实现接口目录里的文档化接口），读取 `config.example.json`，覆盖 `usp_base_url` 为 Mock 地址，
按 `cycles`（默认 2）连续调用 `run_once(config)`，然后检查：

| Mock 库位 | occupyState |
|---|---|
| `storage-01` | `FULL` |
| `storage-02` | `EMPTY` |
| `storage-03` | `EMPTY` |
| `storage-04` | `EMPTY` |

- Mock 的 `POST /api/wcs/task` 会校验 `taskNodeList`、`storageLocationId` 存在、`action ∈ {pick, drop}`，创建后的任务状态固定为 `SCHEDULING`（两轮之间不会自动完成）。
- Mock 支持产品接口（`storage.query`、`task.create`、`task.query`、`wcs/tasks`、`robots`、`robotErrors`、`robotAnalysis` 等）
  与编排版接口（`POST /TaskFlow/usp/task`（支持 `id` 幂等：同业务单号未终态返回已有任务）、`GET /TaskFlow/usp/tasks`、
  `POST /TaskFlow/usp/task/cancel/batch`、`POST /TaskFlow/usp/task/precondition|postcondition|release`、
  `POST /TaskFlow/areaTemplateBindings/resetScan`、`GET /TaskFlow/usp/robots` 等）；其余目录内接口返回成功信封并记录日志。
- 响应信封：产品接口常见 `{"code": "0", "data": ..., "message": ...}`；编排版 `/TaskFlow/...` 常见 `{"code": 0, "data": ..., "msg": "...", "error": null}`。
  `UspClient.request()` 两种都兼容（`str(code)` 为 `"0"` 即成功，错误信息取 `message` 或 `msg`），并返回 `data`。
- 默认场景 `full_empty_trigger` 的通过条件（产品接口与编排版接口实现均适用）：
  1. 每一轮 `run_once` 不抛异常，请求都打到已登记接口，USP 返回码均为成功；
  2. 连续两轮（库位状态不变）**恰好创建 1 条任务**（幂等，不能重复下单；同一源库位已有在途任务时本轮跳过该源库位）；
  3. 该任务为 `pick(某个 FULL 库位) → drop(某个 EMPTY 库位)` 的合法搬运任务。
- 通用场景 `basic`：只做 1/异常/接口白名单检查，不要求创建数量。
- 可选参数：`cycles`（默认 2）、`scenario`（默认 `full_empty_trigger`）、`config_overrides`（对象，覆盖样例配置）。

## 4. 冒烟失败时怎么改

- `duplicate active tasks` → 下单前先 `GET /api/tasks` 查在途任务（`CREATED/SCHEDULING/PROCESSING/PAUSED`），
  按任务节点的 `(pick 库位, drop 库位)` 去重；或维护本地状态；不要删除测试来“通过”。
- `undocumented endpoint` → 路径不在接口目录里，回到 `search_interfaces` / `get_interface` 核对。
- `non-zero code` → 看 Mock 返回的 `message` 与请求字段（必填、枚举、库位 ID 是否存在）。

## 5. hook 插件（预留）

接收 USP 回调（2.1 `callback.task` / 2.2 `callback.task_node`）：插件提供 HTTP 回调端点，创建任务时把
`notificationUrl` / `taskNode.notificationUrl` 指向该地址；需校验 `notificationHeader` 并保证幂等。字段见接口目录。
