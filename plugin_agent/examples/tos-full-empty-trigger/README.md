# TOS 空满触发搬运插件（`tos-full-empty-trigger`）

韩国 TOS 项目现场定制 Service 插件：**任一起点输送线有货（库位状态 `FULL`）且至少有一个终点输送线有空位
（库位状态 `EMPTY`）时，自动创建一条搬运任务（从有货起点 `pick` → 有空位终点 `drop`），并且不重复下单。**

## 1. 现场场景

- 2 条接任务输送线 = **起点**（PLC 光电检测空满，USP 库位状态 `FULL` 表示有货）；
- 2 条承接搬运输送线 = **终点**（USP 库位状态 `EMPTY` 表示有空位）；
- 起终点库位 id 通过配置指定（必须与 USP 平台上的库位 id 一致）。

## 2. 每轮逻辑（`run_once(config)`）

1. 调 `storage.query`（`POST /storagePlatform/storage/queryStorage`）分别查
   `occupyState = FULL` 与 `occupyState = EMPTY` 的库位，取得库位 id 集合；
2. 与配置的 `source_storage_ids` / `destination_storage_ids` 求交集，得到
   「本轮有货起点」`full_sources` 与「本轮有空位终点」`empty_destinations`；
   - 任一为空 → 本轮不下单（返回摘要，不抛异常）；
3. 调 `task.query`（`GET /api/tasks`）按 `active_task_statuses`
   （默认 `CREATED / SCHEDULING / PROCESSING / PAUSED`，`status` 为单值故逐个状态查询）取在途任务，
   解析每个任务的 `taskNodeList` 得到 `(pick 库位, drop 库位)`：
   - **在途任务已 `pick` 的起点库位 → 本轮跳过该起点**（核心幂等规则，避免同一搬运需求重复下单）；
   - 在途任务已 `drop` 的终点库位 → 视为已被预定，本轮不再作为目标终点
     （如需允许一个终点被多条在途任务占用，设 `allow_multiple_tasks_per_destination = true`）；
4. 按配置顺序把「未占用起点」与「未被预定终点」配对，调 `task.create`（`POST /api/wcs/task`）
   下发任务；每轮最多创建 `max_tasks_per_cycle` 条（默认 1 条）；
5. 返回可 JSON 序列化摘要，例如：

```json
{
  "created": 1,
  "task_ids": ["task-01"],
  "pairs": [{"from": "storage-01", "to": "storage-03", "task_id": "task-01"}],
  "full_sources": ["storage-01"],
  "empty_destinations": ["storage-03", "storage-04"],
  "busy_sources": [],
  "busy_destinations": [],
  "skipped": []
}
```

### 创建的任务结构

```json
{
  "name": "TOS-TRANSFER-storage-01-storage-03",
  "priority": 0,
  "taskNodeList": [
    {"id": "1", "action": "pick", "storageLocationId": "storage-01", "precondition": false, "postcondition": false},
    {"id": "2", "action": "drop", "storageLocationId": "storage-03", "precondition": false, "postcondition": false}
  ],
  "extra": {"from": "tos-full-empty-trigger", "sourceStorageId": "storage-01", "destinationStorageId": "storage-03"}
}
```

- 节点 `precondition` / `postcondition` 固定为 `false`：若设为 `true`，按文档需另行调用
  `POST /api/task/precondition` / `POST /api/task/postcondition` 放行，本插件不使用该闸门（避免任务被卡住）。
- `robotId` 不填，由 USP 自动分车。

## 3. 幂等性说明

- **主去重**：下单前查询在途任务，按 `(pick 库位, drop 库位)` 判定占位；同一源库位已有在途任务时本轮直接跳过该源库位。
- **兜底**：库位查询失败、或在途任务查询失败时，本轮**不下单**（宁可等下一轮，也不重复下单）。
- 同一轮内已下过单的库位不会再次被复用。
- 说明：本插件不缓存本地状态，完全以 USP 的在途任务为准，因此进程重启后依然不会重复下单。

## 4. 配置项（见 `config.example.json`）

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `usp_base_url` | string | 必填 | USP 服务地址，如 `http://127.0.0.1:8080` |
| `usp_token` | string | `""` | Bearer Token（可选） |
| `http_timeout_seconds` | number | `10` | HTTP 超时（秒） |
| `poll_interval_seconds` | number | `5` | 常驻模式轮询间隔（秒） |
| `source_storage_ids` | string[] | 必填 | 起点输送线库位 id 列表（如 `["storage-01","storage-02"]`） |
| `destination_storage_ids` | string[] | 必填 | 终点输送线库位 id 列表（如 `["storage-03","storage-04"]`） |
| `max_tasks_per_cycle` | integer | `1` | 每轮最多创建任务条数 |
| `task_priority` | integer | `0` | 任务优先级，数值越大越高 |
| `task_name_prefix` | string | `TOS-TRANSFER` | 任务名前缀，便于在 USP 侧检索 |
| `storage_query_page_size` | integer | `100` | 库位查询每页数量 |
| `active_task_page_size` | integer | `100` | 在途任务查询每页数量 |
| `active_task_statuses` | string[] | `["CREATED","SCHEDULING","PROCESSING","PAUSED"]` | 视为在途的任务状态 |
| `allow_multiple_tasks_per_destination` | boolean | `false` | 是否允许同一终点被多条在途任务占用 |
| `notification_url` | string | `""` | 可选，非空时写入 `task.create` 的 `notificationUrl`（对应 2.1 任务回调） |

## 5. 使用的接口（《USP 产品接口文档》V2.5，均为非危险接口）

| 目录 id | 章节 | Method | Path | 用途 |
|---|---|---|---|---|
| `storage.query` | 1.12 | POST | `/storagePlatform/storage/queryStorage` | 按 `occupyState` 查询 FULL/EMPTY 库位 |
| `task.query` | 1.3 | GET | `/api/tasks` | 按在途状态查询在途任务，解析 pick/drop 库位做幂等去重 |
| `task.create` | 1.1 | POST | `/api/wcs/task` | 创建 pick(FULL 起点) → drop(EMPTY 终点) 搬运任务 |

未使用任何 `danger=true` 接口，因此 `acknowledged_danger = false`。

## 6. 运行

```bash
cp config.example.json config.json     # 修改 usp_base_url / 库位 id
python plugin.py --config config.json --once        # 跑一轮
python plugin.py --config config.json --cycles 5    # 跑 5 轮
python plugin.py --config config.json               # 常驻轮询
```

测试：

```bash
python -m pytest -q       # 单测不发起任何网络请求（使用假 UspClient）
```

## 7. 假设与注意事项

1. 配置里的起点/终点库位 id 就是 USP 平台库位 id（`storage.query` 响应中的 `id` 字段，
   也是 `task.create` 的 `taskNodeList[].storageLocationId`）。若现场只有 `businessId`（库位编号）或
   `pointId`，需先按 USP 平台实际库位 id 更新配置。
2. `storage.query` 的 `filters` 按接口目录 `notes` 采用请求示例结构
   `{"field":"occupyState","op":"eq","value":"FULL"}`（字段表写法与示例不一致，以示例为准）；
   代码同时对响应里 `occupyState` 做了二次过滤，兼容服务端不过滤的情况。
3. `task.query` 的 `status` 只支持单值，因此对 `active_task_statuses` 逐个状态查询；
   分页仅取第一页（`active_task_page_size` 默认 100）。若现场在途任务可能超过 100 条，
   请调大 `active_task_page_size`。
4. 库位状态以 USP 平台查询结果为准；插件不直连 PLC/数据库，也不做任何未授权的写操作，
   仅调用上表 3 个接口。
5. 需求提法「任一起点有货且至少一个终点有空位时触发一条搬运任务」按**每轮最多 1 条**实现
   （`max_tasks_per_cycle = 1`）；如需一次把多个有货起点全部搬走，可调大该配置（上限受可用终点数量约束）。
