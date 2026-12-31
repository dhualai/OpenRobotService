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
  - 每次调用完成一个轮询周期，返回可 JSON 序列化的摘要 dict（例如 `{"created": 1, "id": "..."}`）。
  - 导入 `plugin.py` 时不得产生网络请求或其他副作用。
  - 配置键：
    - `usp_base_url`（必填，冒烟时由 Runner 指向本地 Mock）；
    - `usp_token`（可选，Bearer Token 或模块约定的认证头来源）；
    - `http_timeout_seconds`（可选，默认 10）；
    - 其余业务配置自定（如资源 ID 列表、轮询间隔），并同步写入 `config_schema`。
- `UspClient.request(method, path, *, params=None, json_body=None)`：
  - 自动拼接 `usp_base_url` + `path`；
  - 返回响应信封中的 `data`；`code` 非 `"0"` / 0 抛出 `ApiError`；
  - 网络失败有限重试后抛 `ApiError`。

## 3. 服务插件冒烟场景（`smoke_test`）

Runner 启动本地 Mock USP（按当前 USP 版本目录的接口生成路由），读取 `config.example.json`，覆盖 `usp_base_url` 为 Mock 地址，
按 `cycles`（默认 2）连续调用 `run_once(config)`，然后检查：

- `documented_endpoints_only`：所有请求都命中当前目录已登记接口且方法正确；
- `usp_calls_succeeded`：所有响应 `code` 均为成功；
- `no_duplicate_active_tasks`：不出现重复在途任务（按任务的 pick/drop 节点判定）。

### 场景 `auto`（默认）

- 当前目录同时包含「库位查询」和「创建任务」能力（如 `storage.query` + `task.create` / `flow.*` 对应接口）时，自动使用 `full_empty_trigger`；
- 其他业务模块插件自动使用 `basic`，只做运行、接口白名单、返回码检查。

### 场景 `full_empty_trigger`

Mock 内置库位：`storage-01` 为 `FULL`，`storage-02/03/04` 为 `EMPTY`；创建的任务状态保持 `SCHEDULING`。
连续两轮（库位状态不变）要求：

1. 每轮 `run_once` 不抛异常；
2. **恰好创建 1 条任务**（幂等，不能重复下单；同一源库位已有在途任务时本轮应跳过该源库位）；
3. 该任务为 `pick(某个 FULL 库位) → drop(某个 EMPTY 库位)` 的合法搬运任务。

### Mock 能力说明

- 常用任务/库位接口（`/api/wcs/task`、`/api/tasks`、`/storagePlatform/storage/queryStorage`、`/TaskFlow/usp/...` 等若存在）保留有状态的内置 Mock 行为；
- 其余当前目录里的接口：若接口定义了 `response_example`，Mock 直接返回示例响应（兼容 `{code,data,message/msg,pagination}` 信封）；没有示例时返回成功信封并记录请求；
- 可选参数：`cycles`（默认 2）、`scenario`（`auto` / `full_empty_trigger` / `basic`）、`config_overrides`（对象，覆盖样例配置）。

## 3.5 验证环境验证（`verify_in_environment`）

`verify_in_environment` 使用配置好的 USP 验证环境（默认 `http://8.152.219.181:8100`，默认目标版本 `2.11.4`）：
- 登录验证环境（RSA 公钥加密密码）并读取 `.env` / 环境变量里的 `PLUGIN_CENTER_VERIFY_*`（兼容 `USP_VERIFY_*`）配置；
- 读取 `/monitorPlatform/admin/version`，与当前目标 USP 版本目录比对，返回 `env_version` / `target_version` / `version_match`；
- 必须在 `smoke_test` 通过后、`package_plugin` 之前调用且 `ok=true`；结果写入 `delivery_report.json` 的 `verification_env`；
- 目标版本与验证环境版本不一致时 `version_match=false`，仍可打包，但需在交付说明与 README 中注明。

## 4. 冒烟失败时怎么改

- `duplicate active tasks` → 写入前先查询在途状态（或维护本地状态）去重；不要删除测试来“通过”。
- `undocumented endpoint` → 路径不在当前目录里，回到 `search_interfaces` / `get_interface` 核对。
- `non-zero code` → 看 Mock 返回的消息与请求字段（必填、枚举、资源是否存在）。
- 非任务/库位模块的插件：确认 `smoke_test` 走到 `basic` 场景；若接口有 `response_example`，核对返回示例的数据结构是否与插件解析一致。

## 5. hook 插件（预留）

接收 USP 回调的插件提供 HTTP 回调端点，创建任务/资源时按目录里回调接口的字段把回调地址传给 USP；需校验回调签名/header 并保证幂等。字段见当前目录中 `direction=customer_provides` 的接口。
