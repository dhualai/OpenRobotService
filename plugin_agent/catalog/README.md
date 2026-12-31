# 接口目录（按 USP 版本快照 + 业务模块）

## 目录结构

```
catalog/
├─ versions/
│  ├─ 2.11.4/             # 最新发版：从 USP 各模块现有代码静态扫描的模块接口目录（588 个 / 9 模块）
│  │  ├─ catalog.json
│  │  └─ diff.json
│  └─ 2.11.2/             # 早期上游接口示例目录（仅旧示例回归用）
│     ├─ catalog.json
│     └─ diff.json
├─ submissions/
│  └─ USP-2.11.4-接口清单.csv   # 2.11.4 扫描出的简单接口清单（导入源文件）
├─ scan_usp_routes.py            # 静态扫描器：FastAPI 装饰器 + Flask 蓝图 → 接口清单 CSV
├─ curated_interfaces.json               # 历史：上游产品接口文档 V2.5 原始整理数据
├─ curated_interfaces_orchestration.json # 历史：上游编排版文档原始整理数据
├─ build_catalog.py                      # 历史：两份 PDF 机械校验生成旧目录
└─ usp_interface_catalog.json            # 历史：旧两族目录（供 build_catalog / 生成示例快照）
```

- `versions/2.11.4/catalog.json`（默认最新）：用 `scan_usp_routes.py` 从 `D:/Code/USP` 现有代码静态扫描生成的**简版模块接口目录**：
  9 个模块共 588 个 HTTP 端点（调度基础 152 / 外设平台 128 / 仓储平台 79 / 任务编排平台 46 / 监控平台 64 / 地图平台 70 / 机器人适配 14 / 仿真平台 33 / 许可证管理 2）。
  方法/路径/说明来自路由装饰器与函数 docstring，来源文件写在每条 `notes`；同路径能匹配早期示例目录的接口自动带入参数/示例，外设平台门控 6 个接口有人工整理的详细字段与示例。
- `versions/2.11.2/catalog.json`：早期由两份上游文档（V2.5 + 编排版）转换的示例目录，保留用于旧示例回归。
- 每个接口带 `module`、`since_version`、`status`（active/deprecated/removed）、`replaced_by`。

重新扫描 2.11.4 接口清单（代码变更后可重跑）：

```bash
python plugin_agent/catalog/scan_usp_routes.py \
  --usp-root "D:/Code/USP" --out plugin_agent/catalog/submissions/USP-2.11.4-接口清单.csv
```

## 导入各模块接口清单

各模块按接口清单模板（Excel `.xlsx` / CSV / JSON）提交，列名支持：
`接口ID`、`接口名称`、`所属模块`（或 `模块/负责人`）、`接口负责人`、`方法`、`路径`、`危险接口（是/否）`、
`入参（一行一个字段）`、`出参（一行一个字段）`、`请求示例`、`响应示例`、`首次引入版本`、`状态（正常/废弃/删除）`、
`备注（已知坑/文档不一致）`、`本版本变化（第一版留空）`。

```bash
# 第一版基线（没有更早版本时自动按基线；快照已存在默认不覆盖）
python -m plugin_agent.agent.cli catalog-import \
  --usp-version 2.11.2 --files 任务调度.xlsx 机器人.xlsx --diff

# 后续版本增量：只交新增/修改/废弃/删除的接口，未提及接口自动沿用上一版本
python -m plugin_agent.agent.cli catalog-import \
  --usp-version 2.12.0 --files 任务调度-2.12.0.xlsx --diff

# 查看某版本 / 某模块
python -m plugin_agent.agent.cli catalog --version 2.12.0 --module 任务调度 --list
```

导入规则：
- 接口 `id` 全局唯一且跨版本不变；`since_version` 首次出现后不能再改（修改接口时自动保留上一版本的值）；
- 加版本只做增量合并：未提及接口沿用上一版；`状态=废弃` 标 `deprecated`、`状态=删除` 标 `removed`（removed 不进入检索）；
- 自动生成 `diff.json`（added / modified / deprecated / removed / unchanged）；
- 校验失败（缺字段、重复 ID、非法状态/版本、版本倒退等）不写盘；
- 已存在同名版本快照默认拒绝覆盖，仅开发期可加 `--force`；旧版本快照不要回改。

## 历史：从两份上游 PDF 重建旧目录

```bash
python plugin_agent/catalog/build_catalog.py \
  --pdf "<USP 产品接口文档.pdf>" \
  --pdf-orchestration "<USP接口文档-编排版.pdf>"
```

如需从旧目录重新生成示例模块版本快照：

```bash
python -m plugin_agent.agent.cli catalog-import --from-legacy --usp-version 2.11.2 --force
```
