# 接口目录（按 USP 版本快照 + 业务模块）

## 目录结构

```
catalog/
├─ versions/
│  └─ 2.11.2/
│     ├─ catalog.json     # 该 USP 版本的不可变接口快照（schema 3.0，按 module 组织）
│     └─ diff.json        # 与上一版本相比的新增/修改/废弃/删除
├─ curated_interfaces.json               # 历史：上游产品接口文档 V2.5 原始整理数据
├─ curated_interfaces_orchestration.json # 历史：上游编排版文档原始整理数据
├─ build_catalog.py                      # 历史：两份 PDF 机械校验生成旧目录
└─ usp_interface_catalog.json            # 历史：旧两族目录（供 build_catalog / 生成示例快照）
```

`versions/2.11.2/catalog.json` 目前是**示例模块目录**：由原有两份上游开放接口文档（产品接口 V2.5 + 编排版）
转换而来（按业务模块分为 任务调度 19 / 机器人 13 / 库位 2 / 地图/交通 6 / 实时数据 3 / 回调 4），用于回归测试；
各模块正式接口清单导入后可替换。每个接口新增字段：`module`、`since_version`、`status`（active/deprecated/removed）、`replaced_by`。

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
