# Manifest Schema（`manifest.json`）

每个插件目录根下必须有 `manifest.json`。最小示例（service 插件）：

```json
{
  "id": "demo-transfer-trigger",
  "name": "演示搬运触发插件",
  "version": "0.1.0",
  "type": "service",
  "entry": "plugin:run_once",
  "description": "满足条件时调用 USP 创建搬运任务。",
  "usp_compat": {
    "interface_doc": "V2.5",
    "orchestration_doc": null,
    "min_usp_version": null
  },
  "interfaces": [
    {
      "id": "storage.query",
      "method": "POST",
      "path": "/storagePlatform/storage/queryStorage",
      "usage": "轮询库位空满状态"
    },
    {
      "id": "task.create",
      "method": "POST",
      "path": "/api/wcs/task",
      "usage": "创建 pick→drop 搬运任务"
    }
  ],
  "config_schema": {
    "type": "object",
    "properties": {
      "usp_base_url": {"type": "string"},
      "poll_interval_seconds": {"type": "integer", "minimum": 1}
    },
    "required": ["usp_base_url"]
  },
  "permissions": ["http:usp:read", "http:usp:write:task"],
  "acknowledged_danger": false,
  "generated_by": {
    "agent": "usp-plugin-dev-agent",
    "skill_version": "0.2.0",
    "model": "deepseek-flash"
  }
}
```

## 必填字段

| 字段 | 说明 |
|---|---|
| `id` | 插件唯一标识，小写字母/数字/`-`/`_`，3–40 位，与插件目录名一致 |
| `name` | 中文展示名 |
| `version` | 语义化版本 `x.y.z` |
| `type` | `service`（当前 MVP）；预留 `hook` / `adapter` / `ui` |
| `entry` | 入口约定，service 固定 `plugin:run_once` |
| `description` | 一句话说明 |
| `usp_compat` | `{"interface_doc": "V2.5", "orchestration_doc": null, "min_usp_version": null}`；使用编排版 `flow.*` 接口时 `orchestration_doc` 必须为 `"2026-12-16"` |
| `interfaces` | 用到的接口列表：`id` 必须在接口目录中存在；`method`/`path` 若填写必须与目录一致；`usage` 说明用途 |
| `config_schema` | 配置字段的 JSON Schema；应覆盖 `config.example.json` 的全部字段 |
| `permissions` | 权限声明，如 `http:usp:read`、`http:usp:write:task` |
| `generated_by` | `agent` / `skill_version`（必须等于当前 Skill 版本）/ `model` |

## 可选字段

- `acknowledged_danger`（bool，默认 false）：使用了 `danger=true` 的接口时必须设为 `true`，并在 README 写明风险。
- `notes`（string）：给运维/交付人员的补充说明。

## 校验规则（validate_plugin）

1. `interfaces[].id` 都在接口目录中，method/path 与目录一致；`interfaces` 非空。
2. 代码（`.py` 字符串字面量）中出现的 USP 路径（`/api/...`、`/storagePlatform/...`、`/mapPlatform/...`、`/monitorPlatform/...`、`/TaskFlow/...`）
   必须已登记在接口目录，并且已声明在 `manifest.interfaces` 中（同路径有多条目录项时，声明其中一条即可）。
3. 使用 `danger=true` 接口时必须 `acknowledged_danger=true`。
4. 使用编排版 `flow.*` 接口时，`usp_compat.orchestration_doc` 必须等于 `"2026-12-16"`。
5. 代码可被 `ast.parse`；插件自带 `tests/` 且 `pytest` 通过。
6. `generated_by.skill_version` 等于当前 Skill 版本。
