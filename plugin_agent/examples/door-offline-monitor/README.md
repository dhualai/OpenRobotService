# 自动门离线巡检插件（door-offline-monitor）

## 用途

定时（默认 60s）调用 USP 外设平台的**查询外设门**接口，分页拉取全部自动门，
筛出「**已启用（`enable=true`）但连接状态 `connectionState=OFFLINE`**」的门，
返回离线门数量与门 `id` / 名称清单。

**本插件是只读巡检插件**：只调用查询类接口，不创建任务、不修改/启用/禁用任何门配置。

## 使用的接口（当前 USP 版本目录 2.11.4 / catalog 3.0）

| 接口 id | 方法 | 路径 | 用途 |
|---|---|---|---|
| `devicePlatform.door.queryDoors` | GET | `/peripheralPlatform/door/queryDoors` | 分页查询外设门列表（`page` / `size`），读取 `enable`、`connectionState`、`id`、`name` |

- `since_version=2.11.4`，`status=active`，`danger=false`。
- 目录 `notes` 说明该路径同时声明了 GET 与 POST 且等价；本插件按 `request_example` 使用 **GET + query 参数**（`devicePlatform.door.queryDoors`）。
- 全程只读，`manifest.permissions` 仅声明 `http:usp:read`。

## 配置

配置示例见 `config.example.json`（复制为 `config.json` 后按环境修改）：

| 配置项 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `usp_base_url` | string | — | **必填**，USP 服务地址，如 `http://127.0.0.1:8080` |
| `usp_token` | string | `""` | 可选，Bearer Token；为空则不带 `Authorization` 头 |
| `page_size` | integer | `50` | 分页拉取每页条数（1–500） |
| `max_pages` | integer | `50` | 单轮巡检最多翻页数（防异常数据无限翻页），超限会打 WARNING 日志 |
| `http_timeout_seconds` | number | `10` | 单次 HTTP 请求超时（秒） |
| `poll_interval_seconds` | number | `60` | 常驻循环模式下的巡检间隔（秒） |

## 运行

```bash
# 单轮巡检（冒烟/排查用）
python plugin.py --config config.json --once

# 跑 N 轮后退出
python plugin.py --config config.json --cycles 3

# 常驻循环（按 poll_interval_seconds 间隔巡检）
python plugin.py --config config.json
```

作为服务插件被调度时，入口为 `plugin:run_once`，即 `run_once(config: dict) -> dict`，每次调用完成一个巡检周期。

## 返回摘要

```json
{
  "checked_at": "2025-01-01T00:00:00+00:00",
  "pages_fetched": 2,
  "door_total": 12,
  "enabled_total": 10,
  "offline_count": 1,
  "offline_doors": [{"id": "door-0007", "name": "7号自动门"}]
}
```

- `door_total`：本轮拉取到的门总数（按 `id` 去重）。
- `enabled_total`：其中 `enable=true` 的门数量。
- `offline_count` / `offline_doors`：**已启用且 `connectionState=OFFLINE`** 的离线门数量与 `id`/`name` 清单（按 `id` 排序）。
- 存在离线门时同时输出 WARNING 级别日志。

## 巡检规则说明

1. **分页拉全量**：从 `page=1` 开始按 `page_size` 翻页，直到出现以下任一终止条件：
   - 响应中带有分页信息（`pagination.pages` 或 `pagination.total`）时，翻到最后一页即止；
   - 无分页信息时，当某页返回条数小于 `page_size` 或空页即止；
   - 达到 `max_pages` 上限时强制终止并告警。
2. **去重**：翻页期间数据变动可能造成同一门重复出现，按门 `id` 去重，避免重复统计。
3. **筛选**：仅统计 `enable` 为真（兼容 bool / 数字 / `"true"` 字符串）且 `connectionState` 忽略大小写与空白后等于 `OFFLINE` 的门。`enable=false` 的门即使离线也不计入（符合需求）。
4. **只读**：不调用任何写接口，不修改门配置、不创建任务；因此不存在重复创建资源的幂等问题（每轮只做查询）。

## 假设与说明

- 需求中的「已启用但离线」按接口字段 `enable=true && connectionState=OFFLINE` 判定；`connectionState` 目录枚举值为 `ONLINE` / `OFFLINE`，判定时做了大小写与空白归一化，避免后端返回小写导致漏报。
- 目录响应示例中 `pagination` 与 `data` 同级（响应信封层），而插件通过 `UspClient` 只拿 `data`，因此分页同时兼容「`data` 为数组（无分页信息）」与「`data` 为含 `list/items/records/pagination` 的对象」两种形态，并用「本页不足一页即止」作为通用兜底。
- 巡检结果以 `run_once` 返回值为准，同时输出日志；如需上报（钉钉/Webhook 等），可由调用方基于返回摘要二次开发（本插件按需求不引入额外外部集成）。
- 未使用任何 `danger=true` 接口，`acknowledged_danger=false`。

## 测试

```bash
pytest -q
```

`tests/test_plugin.py` 使用 FakeClient 覆盖：`enable/connectionState` 筛选、分页（含带/不带分页信息）、跨页去重、`max_pages` 保护、无离线门、入口函数调用路径与「只发 GET 查询请求」的只读断言。
