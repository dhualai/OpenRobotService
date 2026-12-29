# 韩国 TOS 输送线空满触发搬运插件（编排版）

`id`: `tos-full-empty-trigger-orch` ・ `version`: `0.1.0` ・ `type`: `service` ・ `entry`: `plugin:run_once`

## 1. 业务场景

韩国 TOS 项目，上游（WCS/MES 侧）对接 USP **对外接口文档·编排版（2026-12-16）**：

- 现场有 **2 个输送线接任务的起点**（源库位）与 **2 个输送线搬运的目标终点**（目标库位），
  两者都由 PLC 光电检测空满，并同步为 USP 库位的 `occupyState`。
- 触发规则：**任一起点库位为 `FULL`（有货）且至少一个终点库位为 `EMPTY`（有空位）** 时，
  调用编排版创建任务接口创建一条 `pick(有货起点) → drop(有空位终点)` 的搬运任务。
- 同一搬运需求 **不重复下单**（见第 3 节）。

轮询周期由 `run_once(config)` 完成，返回摘要 dict。

## 2. 使用的接口（全部为编排版 `flow.*`，无危险接口）

| 接口目录 id | Method | Path | 用途 |
|---|---|---|---|
| `flow.storage.query` | POST | `/storagePlatform/storage/queryStorage` | 分页查询库位空满状态（`businessId` + `occupyState`），本地按配置的起点/终点库位筛选 |
| `flow.task.query` | GET | `/TaskFlow/usp/tasks` | 下单前查询在途任务（状态 `CREATED` / `SCHEDULING`），用于去重 |
| `flow.task.create` | POST | `/TaskFlow/usp/task` | 以确定性上游业务单号 `id` 创建 `pick → drop` 搬运任务 |

> 信封格式：编排版为 `{"code":0,"data":...,"msg":"...","error":null,"pagination":{...}}`，
> `UspClient.request()` 已兼容拆包；`code != 0` 抛 `ApiError`。
> 任务状态枚举使用 **`CANCELLED`（双 L）**，与产品接口 V2.5 的 `CANCELED` 不同。

## 3. 幂等（不重复下单）规则

1. **确定性上游业务单号**：请求体 `id` = `<order_id_prefix><order_id_separator><起点库位业务编号><order_id_separator><终点库位业务编号>`
   （例：`TOS-TRANSFER-storage-01-storage-02`）。同一 `(起点, 终点)` 组合永远得到同一个单号；
   编排版对 **同一 `id` 且已有未终态任务** 时不再新建、直接返回已有任务（`id` 与 `taskNodeList[].id` 与首次一致）。
2. **下单前查在途任务**：先 `GET /TaskFlow/usp/tasks`，本地保留 `status ∈ {CREATED, SCHEDULING}` 的任务：
   - 起点库位已被在途任务作为 `pick` 节点占用 → 本轮跳过该起点；
   - 候选业务单号已出现在在途任务的 `sourceTaskId` 中 → 本轮跳过该起点；
   - 终点库位已被在途任务作为 `drop` 节点占用（或节点动作缺失，保守处理）→ 本轮不选该终点。
3. **业务单号 ≠ USP 任务 ID**：
   - 上游业务单号（请求体 `id`，响应/回调里叫 `sourceTaskId`，字符串）只用于幂等与去重；
   - USP 任务 ID（创建响应 `data.id`，数字）才是取消 / 前置后置条件 / `release` 等接口里要用的 `taskId`。
     本插件只把 `data.id` 记入摘要 `created_tasks[].usp_task_id`，**不会**把 `sourceTaskId` 当 `taskId` 使用。
4. 每轮最多创建 `max_tasks_per_cycle` 条任务（默认 1），避免瞬时批量下单。

## 4. 配置项（`config.example.json`）

| 字段 | 说明 | 默认示例 |
|---|---|---|
| `usp_base_url` | USP 服务地址（必填） | `http://127.0.0.1:8080` |
| `usp_token` | 可选 Bearer Token | `""` |
| `http_timeout_seconds` | 单请求超时 | `10` |
| `poll_interval_seconds` | 常驻轮询间隔（`main()` 用） | `5` |
| `start_storages` | **起点库位业务编号列表**（配置 2 个现场输送线接任务库位） | `["storage-01","storage-04"]` |
| `end_storages` | **终点库位业务编号列表**（配置 2 个现场输送线目标库位） | `["storage-02","storage-03"]` |
| `order_id_prefix` | 上游业务单号前缀 | `TOS-TRANSFER` |
| `order_id_separator` | 单号分隔符 | `-` |
| `task_name` | 任务名称 | `tos_conveyor_transfer` |
| `source_tag` | 请求体 `source` 来源标识 | `TOS` |
| `priority` | 请求体 `priority`（0 表示不传） | `5` |
| `load_type` | 载具类型 `loadType`；留空则不传（USP 按 DEFAULT），传错会报 `110212` | `""` |
| `notification_url` | 任务级回调地址；留空则 `needNotification=false`（不回调） | `""` |
| `precondition` / `postcondition` | 节点是否启用前置 / 后置等待 | `false` |
| `max_tasks_per_cycle` | 单轮最多创建任务数 | `1` |
| `storage_query_page_size` / `storage_query_max_pages` | 库位查询分页控制 | `200` / `5` |
| `in_flight_page_size` / `in_flight_max_pages` | 在途任务查询分页控制 | `100` / `3` |

配置样例直接可用；现场只需把 `start_storages` / `end_storages` 换成现场库位的业务编号（`businessId`）。

运行方式：

```bash
cp config.example.json config.json   # 按现场修改
python plugin.py --config config.json --once        # 跑一轮
python plugin.py --config config.json --cycles 3    # 跑三轮
python plugin.py --config config.json               # 常驻轮询（poll_interval_seconds）
```

## 5. 假设与说明

1. **空满语义**：只认 `occupyState == FULL`（起点可搬）与 `occupyState == EMPTY`（终点有空位）；
   `RESERVED` 等其它状态一律不参与触发。
2. **库位匹配**：库位查询返回的 `businessId`（库位业务编号）与配置中的库位编号逐字符匹配；
   创建任务的节点也使用 `storageLocationId`（库位业务编号），不使用 `areaId` 自动选库。
3. **目标选择顺序**：按 `end_storages` 配置顺序取第一个空位且未被在途任务占用的终点；
   起点按 `start_storages` 顺序取第一个有货且未被占用的起点，保证确定性、便于复现。
4. **示例配置的库位编号与冒烟 Mock 对齐**（Mock：`storage-01` 为 FULL，`storage-02/03/04` 为 EMPTY），
   因此冒烟时第一轮会创建 `TOS-TRANSFER-storage-01-storage-02`，第二轮因起点已被在途任务占用而不再下单，
   两轮合计恰好 1 条任务。
5. **回调**：未配置 `notification_url` 时请求体显式传 `needNotification=false`，避免 USP 无处回调；
   若需要整单完成回调，把回调地址填入 `notification_url`（插件本身不实现回调端点，属于 hook 插件职责）。
6. **错误处理**：创建任务返回非 0 码（如 `110557 FLOW_FILL_MUTEX_CONFLICT` 同源/目标库区已有补满/卸空任务、
   `110220 FLOW_AREA_NO_AVAILABLE_STORAGE` 库区无满足条件库位）时，本插件记录到摘要 `errors` 并在本轮跳过该起点，
   下一轮重新评估；不抛出异常、不中断常驻循环。
7. 未使用任何 `danger=true` 接口，`acknowledged_danger=false`。

## 6. 测试

```bash
pytest -q
```

- `tests/test_plugin.py`：模板基础检查（manifest、入口可调用）。
- `tests/test_rules.py`：空满触发、确定性业务单号、在途任务去重（起点占用 / 终点占用 / `sourceTaskId` 命中）、
  终态任务不阻塞新单、接口白名单等规则单测（用 FakeClient 模拟 USP，无网络）。
