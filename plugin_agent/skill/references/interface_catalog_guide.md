# 接口目录使用指南

## 1. 目录按「USP 版本快照 + 业务模块」组织

- 目录文件按 USP 版本存放在 `plugin_agent/catalog/versions/<usp_version>/catalog.json`，同目录 `diff.json` 记录与上一版本相比的新增/修改/废弃/删除。
- 每个版本快照是不可变的：旧版本快照不回改；新版本只导入增量清单，由导入器合并上一版本并生成 diff。
- 每个接口都带有：
  - `module`：所属业务模块（如任务调度、机器人、库位、地图/交通、实时数据、回调等，以实际导入的模块为准）；
  - `since_version`：首次引入版本，跨版本保持不变；
  - `status`：`active` / `deprecated` / `removed`（removed 接口不会进入检索与校验）；
  - `replaced_by`：废弃/删除后的替代接口（可能为空）；
  - `danger` / `danger_note`：危险操作标记；
  - `notes`：已知坑、枚举/字段表与示例不一致等注意事项；
  - `params` / `response_fields` / `request_example` / `response_example`。
- 运行时 Catalog 按目标 USP 版本加载对应快照，可再按模块过滤；Agent 只能看到当前版本可用接口。

## 2. 怎么选接口

- 先按需求关键词 `search_interfaces(query)`，必要时加 `module` 缩小范围；
- 对候选逐个 `get_interface(id)` 确认 method/path、请求字段、响应字段、示例、`notes`；
- 同一能力存在多个模块接口时，按模块职责、字段完整度、`status` 和 `notes` 选择，并在 README 说明选择理由；
- 不要跨 USP 版本臆造接口；当前版本没有的能力应在 README 写明假设/缺口，不要硬拼路径。

## 3. 响应信封

不同模块/接口的信封可能不同（成功码可能是字符串 `"0"` 或整型 `0`，消息字段可能是 `message`/`msg` 等）。
以接口目录中该接口的 `response_example` 与 `notes` 为准；`usp_client.UspClient` 已兼容常见的 `{code, data, message/msg}` 信封，返回 `data`，`code` 非 0 时抛 `ApiError`。

## 4. 工具用法

- `search_interfaces(query, module?, limit?)`：返回精简列表（`id`、`name`、`module`、`method`、`path`、`since_version`、`status`、`summary`、`danger`）。
- `get_interface(id)`：取完整定义（`params`、`request_example`、`response_fields`、`response_example`、`notes`、`error_codes`、`danger`、`module`、`since_version`、`status`、`replaced_by`）。`id` 也可传路径或中文名。

## 5. 版本与危险接口

- 生成插件时把当前目录版本写入 `manifest.usp_compat.usp_version`；`min_usp_version` 取所用接口 `since_version` 的最大值。
- 危险接口（`danger=true`）默认禁用：通常包括控车/急停/路径规划、锁区/消防区、强制完成/取消等；确需使用必须在 `manifest.json` 写 `"acknowledged_danger": true` 并在 README 说明风险。
- 接口的 `notes` 与 `response_example` 是使用说明的一部分；示例响应也可用于本地 Mock 冒烟。

## 6. 维护者：导入各模块接口清单

各模块按模板（Excel `.xlsx` / CSV / JSON）提交接口清单后，用 CLI 生成版本快照：

```bash
# 第一版基线（或没有更早版本时自动按基线）
python -m plugin_agent.agent.cli catalog-import \
  --usp-version 2.12.0 --files 任务调度.xlsx 机器人.xlsx --diff

# 后续版本增量：只交新增/修改/废弃/删除的接口（未提及接口沿用上一版本）
python -m plugin_agent.agent.cli catalog-import \
  --usp-version 2.13.0 --files 任务调度-2.13.0.xlsx --diff

# 查看某个版本/模块
python -m plugin_agent.agent.cli catalog --version 2.13.0 --module 任务调度 --list
```

当前内置目录：
- `2.11.4`：由 USP 各模块现有代码静态扫描生成的**模块接口目录**（588 个接口 / 9 个模块：调度基础、外设平台、仓储平台、任务编排平台、监控平台、地图平台、机器人适配、仿真平台、许可证管理），默认使用；
- `2.11.2`：早期由上游开放接口（产品接口 V2.5 + 编排版）转换的示例模块目录，仅保留用于旧示例回归。
