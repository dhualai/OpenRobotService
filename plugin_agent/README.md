# plugin_agent — USP 插件开发 Agent（独立 demo）

> USP 插件中心分工第 4 项「插件开发 Agent」的独立原型。**不**挂在摇人吧现有
> 「我要摇人 / 系统任务」Agent 链路里；本目录自带接口目录、Skill、模板、工具环和 Mock USP，
> 可以独立运行，后续再接入平台（插件库 / 插件管理模块 / 验证环境）。

## 一条命令看效果

```bash
# 需要仓库 ai/.env 里有 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL
python -m plugin_agent.agent.cli demo                 # 产品接口版 TOS 案例
python -m plugin_agent.agent.cli demo --case flow     # 编排版（TaskFlow 上游接口）TOS 案例
```

`demo` 用《USP 产品接口文档》V2.5 里的韩国 TOS 案例做需求，真实调用 LLM 完成：
查接口 → 套模板写插件 → 校验 → Mock 冒烟 → 打包 → 交付报告。
已跑通并固化的产物：

- [`examples/tos-full-empty-trigger/`](examples/tos-full-empty-trigger/)：用 V2.5 产品接口（`storage.query` / `task.query` / `task.create`）实现，18/15 步生成；
- [`examples/tos-full-empty-trigger-orch/`](examples/tos-full-empty-trigger-orch/)：用编排版 `flow.*`（`flow.storage.query` / `flow.task.query` / `flow.task.create`，业务单号 `id` 幂等 + `sourceTaskId` 区分）实现，19 步生成。

运行 trace 在 [`runs/`](runs/)。

## 它由什么组成

| 路径 | 作用 |
|---|---|
| `catalog/curated_interfaces.json` | 《USP 产品接口文档》V2.5 的结构化接口元数据（25 个接口：23 USP 提供 + 2 客户回调） |
| `catalog/curated_interfaces_orchestration.json` | 《USP 对外接口文档·编排版》2026-12-16 的结构化接口元数据（22 个接口：20 USP 提供 + 2 客户回调，`flow.*`） |
| `catalog/build_catalog.py` | 用两份 PDF 原文做**机械校验**（method/path 逐项核对、扫描漏登记路径、解析修订历史），输出 `usp_interface_catalog.json` |
| `catalog/usp_interface_catalog.json` | 最终接口目录（47 个接口，Agent 唯一接口事实源，`verified_against_pdf: true`） |
| `skill/VERSION`、`skill/SKILL.md`、`skill/references/` | 统一插件开发 Skill（云端 Agent 与开发者本地 Agent 用同一份；版本 0.2.0，对应产品接口 V2.5 + 编排版 2026-12-16） |
| `templates/PluginTemplate/` | 服务插件模板：`manifest.json` / `plugin.py` / `usp_client.py` / `config.example.json` / `README.md` / `tests/` |
| `agent/catalog.py` | 接口目录检索（`search_interfaces` / `get_interface`，支持按路径/名称与同路径多来源候选匹配） |
| `agent/workspace.py` | 插件工作区（脚手架 + 沙箱内文件读写，禁止越界） |
| `agent/validator.py` | 插件校验：目录/manifest/接口声明与代码字面量一致/危险接口红线/编排版 `orchestration_doc`/语法/pytest |
| `agent/mock_usp.py`、`agent/smoke.py`、`agent/smoke_runner.py` | 本地 Mock USP（产品接口 + 编排版 TaskFlow 接口）+ 子进程冒烟（多轮 `run_once`、幂等与搬运合法性断言） |
| `agent/llm.py` | OpenAI 兼容（DeepSeek）Chat Completions + function calling 客户端 |
| `agent/tools.py`、`agent/agent.py` | 工具集、状态机与工具循环（`finish` 前强制 validate + smoke + package） |
| `agent/cli.py` | 命令行入口（`catalog` / `validate` / `smoke` / `run` / `demo [--case tos|flow]`） |
| `examples/` | 两个真实跑通的示例插件（含 `dist/` zip 与 `delivery_report.json`） |
| `runs/` | 每次 Agent 运行的 trace（工具调用轨迹、校验/冒烟结果） |
| `tests/` | 本 demo 的 pytest 单测 |

## 快速验证（不调 LLM）

```bash
python -m plugin_agent.agent.cli catalog --list
python -m plugin_agent.agent.cli validate --dir plugin_agent/examples/tos-full-empty-trigger
python -m plugin_agent.agent.cli smoke --dir plugin_agent/examples/tos-full-empty-trigger
python -m plugin_agent.agent.cli validate --dir plugin_agent/examples/tos-full-empty-trigger-orch
python -m plugin_agent.agent.cli smoke --dir plugin_agent/examples/tos-full-empty-trigger-orch
```

重建接口目录（需要两份 PDF）：

```bash
python plugin_agent/catalog/build_catalog.py \
  --pdf "<USP 产品接口文档.pdf>" \
  --pdf-orchestration "<USP接口文档-编排版.pdf>"
```

跑自定义需求：

```bash
python -m plugin_agent.agent.cli run --requirement "……" --out plugin_agent/examples/<plugin-id>
```

## Agent 工具环（11 个工具）

`search_interfaces` / `get_interface` / `read_skill_reference` / `scaffold_plugin` /
`list_files` / `read_file` / `write_file` / `validate_plugin` / `smoke_test` /
`package_plugin` / `finish`。

硬约束（由工具而非 prompt 兜底）：
- 文件读写限定在插件工作区目录内；
- `validate_plugin` 拦截：未登记接口、manifest 接口声明与代码不一致、`danger=true` 接口未确认、使用 `flow.*` 未填 `orchestration_doc`、manifest/配置/schema 缺陷、pytest 失败；
- `smoke_test` 启动本地 Mock USP（同时实现产品接口 V2.5 与编排版 `/TaskFlow/usp/*`：`id` 幂等、`sourceTaskId` 查询、`release`、`resetScan` 等），
  默认场景 `full_empty_trigger`（`storage-01` FULL，`storage-02/03/04` EMPTY）连续跑 2 轮，断言恰好创建 1 条 `pick(FULL)→drop(EMPTY)` 任务、
  无重复在途任务、仅调用接口目录内接口、返回码全成功；
- `finish` 拒绝提前结束：必须 validate + smoke 都通过且已 `package_plugin`；任何 `write_file` 都会使旧校验结果失效。

## 与正式版平台的边界（待对接）

本 demo 只覆盖 #4 插件开发 Agent 本体；以下按分工由其他同事产出，demo 中先用本地实现占位：

| 依赖 | 负责人 | demo 占位 |
|---|---|---|
| 开放接口信息列表（#1） | 吴佳秀 + 模块负责人 | 由两份 PDF 生成的 `catalog/usp_interface_catalog.json` |
| USP 插件管理模块 / 验证环境（#2） | 王卓 | 本地 `mock_usp.py` |
| 服务号云端插件库 / MCP（#3） | 张文星 | 本地 `dist/` 打包 + `delivery_report.json` |
| 插件代码规范和模板（#5） | 王卓 | `templates/PluginTemplate/`（待对齐后可替换） |

统一 Skill 的机制：`skill/SKILL.md` + `references/` 是唯一事实源，版本号在 `skill/VERSION`、
manifest `generated_by.skill_version` 与 `package` 交付报告中贯穿；云端 Agent 与本地 Agent 必须用同版本同 hash。

## 后续 TODO

- 接入正式接口目录（#1）与云端插件库/模板（#3/#5），替换本地占位；
- Hook / Adapter / UI 类型插件与对应的校验/冒烟场景；
- 接入云端 USP 验证环境（真实 USP 沙箱）与审批/配额；
- Skill 分发（服务号 MCP 拉取 + 本地 `.agents/skills` hash 锁）；
- 多需求回归集（12 个典型案例）与成功率/步数指标。
