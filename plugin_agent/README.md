# plugin_agent — USP 插件开发 Agent（独立 demo）

> USP 插件中心分工第 4 项「插件开发 Agent」的独立原型。**不**挂在摇人吧现有
> 「我要摇人 / 系统任务」Agent 链路里；本目录自带接口目录、Skill、模板、工具环和 Mock USP，
> 可以独立运行，后续再接入平台（插件库 / 插件管理模块 / 验证环境）。

## 一条命令看效果

```bash
# 需要仓库 ai/.env 里有 DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL
python -m plugin_agent.agent.cli demo                 # 示例模块目录的 TOS 案例（产品接口）
python -m plugin_agent.agent.cli demo --case flow     # 示例模块目录的 TOS 案例（编排版）
```

`demo` 用示例接口目录里的韩国 TOS 案例做需求，真实调用 LLM 完成：
查接口 → 套模板写插件 → 校验 → Mock 冒烟 → 打包 → 交付报告。
已跑通并固化的产物（示例目录 `2.11.2` 由原上游两份文档转换，待正式各模块接口清单导入后替换）：

- [`examples/tos-full-empty-trigger/`](examples/tos-full-empty-trigger/)：用 `storage.query` / `task.query` / `task.create` 实现；
- [`examples/tos-full-empty-trigger-orch/`](examples/tos-full-empty-trigger-orch/)：用 `flow.storage.query` / `flow.task.query` / `flow.task.create` 实现（业务单号 `id` 幂等 + `sourceTaskId` 区分）；
- [`examples/door-offline-monitor/`](examples/door-offline-monitor/)：基于 2.11.4 扫描目录的只读自动门离线巡检插件（`devicePlatform.door.queryDoors`），验证 2.11.4 目录 → Agent 生成 → 校验 → Mock 冒烟全链路。

运行 trace 在 [`runs/`](runs/)。

## 它由什么组成

| 路径 | 作用 |
|---|---|
| `catalog/versions/<usp_version>/` | **按 USP 版本不可变快照 + diff**（`catalog.json` / `diff.json`），接口按 `module` 组织并带 `since_version` / `status`；当前默认 `2.11.4` 由 USP 现有代码扫描（588 接口 / 9 模块），`2.11.2` 为旧上游示例目录 |
| `catalog/scan_usp_routes.py`、`catalog/submissions/` | 静态扫描 USP 各模块 FastAPI/Flask 路由生成接口清单 CSV（2.11.4 导入源） |
| `catalog/curated_interfaces*.json`、`build_catalog.py`、`usp_interface_catalog.json` | 历史：由上游两份 PDF 整理/校验的旧两族目录，用于生成示例版本快照 |
| `agent/catalog_store.py` | 版本快照存储、版本号比较、Excel/CSV/JSON 接口清单导入、版本 diff、示例快照转换 |
| `skill/VERSION`、`skill/SKILL.md`、`skill/references/` | 统一插件开发 Skill（云端 Agent 与开发者本地 Agent 用同一份；版本 0.4.0，按版本快照 + 模块目录，含验证环境强制验证） |
| `templates/PluginTemplate/` | 服务插件模板：`manifest.json` / `plugin.py` / `usp_client.py` / `config.example.json` / `README.md` / `tests/` |
| `agent/catalog.py` | 接口目录加载/检索（按版本与模块过滤，`search_interfaces` / `get_interface`，支持路径/名称与同路径多候选） |
| `agent/workspace.py` | 插件工作区（脚手架 + 沙箱内文件读写，禁止越界；注入 `usp_compat` 版本占位符） |
| `agent/validator.py` | 插件校验：目录/manifest/接口声明与代码字面量一致（动态前缀）/危险接口红线/`usp_compat` 版本/废弃提醒/语法/pytest |
| `agent/mock_usp.py`、`agent/smoke.py`、`agent/smoke_runner.py` | 本地 Mock USP（常用任务/库位有状态 mock + 其余接口按目录 `response_example` 返回）+ 子进程冒烟（`auto` 自动选场景） |
| `agent/llm.py` | OpenAI 兼容（DeepSeek）Chat Completions + function calling 客户端 |
| `agent/tools.py`、`agent/agent.py` | 工具集、状态机与工具循环（`finish` 前强制 validate + smoke + package） |
| `agent/cli.py` | 命令行入口（`catalog` / `catalog-import` / `validate` / `smoke` / `run` / `demo`） |
| `examples/` | 两个真实跑通的示例插件（含 `dist/` zip 与 `delivery_report.json`） |
| `runs/` | 每次 Agent 运行的 trace（工具调用轨迹、校验/冒烟结果） |
| `tests/` | 本 demo 的 pytest 单测 |

## 快速验证（不调 LLM）

```bash
python -m plugin_agent.agent.cli catalog --list
python -m plugin_agent.agent.cli catalog --version 2.11.2 --module 任务调度 --list
python -m plugin_agent.agent.cli validate --dir plugin_agent/examples/door-offline-monitor
python -m plugin_agent.agent.cli smoke --dir plugin_agent/examples/door-offline-monitor
python -m plugin_agent.agent.cli validate --usp-version 2.11.2 --dir plugin_agent/examples/tos-full-empty-trigger
python -m plugin_agent.agent.cli smoke --usp-version 2.11.2 --dir plugin_agent/examples/tos-full-empty-trigger
python -m plugin_agent.agent.cli validate --usp-version 2.11.2 --dir plugin_agent/examples/tos-full-empty-trigger-orch
python -m plugin_agent.agent.cli smoke --usp-version 2.11.2 --dir plugin_agent/examples/tos-full-empty-trigger-orch
```

导入各模块接口清单（Excel/CSV/JSON）生成 USP 版本快照（列名与导入规则见 `catalog/README.md`）：

```bash
python -m plugin_agent.agent.cli catalog-import --usp-version 2.12.0 --files 任务调度.xlsx --diff
```

重建示例版本快照（从旧两份上游目录转换）：`python -m plugin_agent.agent.cli catalog-import --from-legacy --usp-version 2.11.2 --force`

跑自定义需求：

```bash
python -m plugin_agent.agent.cli run --requirement "……" --out plugin_agent/examples/<plugin-id>
```

## 验证环境（Skill 强制验证步骤）

默认验证环境 `http://8.152.219.181:8100`（USP `2.11.4`）。密码不进仓库，需在 `ai/.env` 或进程环境变量配置：

```bash
PLUGIN_CENTER_VERIFY_BASE_URL=http://8.152.219.181:8100
PLUGIN_CENTER_VERIFY_USERNAME=hujiannan
PLUGIN_CENTER_VERIFY_PASSWORD=<验证环境账号密码>
PLUGIN_CENTER_VERIFY_USP_VERSION=2.11.4
```

（兼容 `USP_VERIFY_*` 前缀。）`verify_in_environment` 会 RSA 登录验证环境、读取 `/monitorPlatform/admin/version` 并与目标 USP 版本比对；结果写入交付报告 `verification_env`，目标版本与验证环境版本不一致时标注 `version_match=false`。

## Agent 工具环（12 个工具）

`search_interfaces` / `get_interface` / `read_skill_reference` / `scaffold_plugin` /
`list_files` / `read_file` / `write_file` / `validate_plugin` / `smoke_test` /
`verify_in_environment` / `package_plugin` / `finish`。

硬约束（由工具而非 prompt 兜底）：
- 文件读写限定在插件工作区目录内；
- `validate_plugin` 拦截：未登记接口、manifest 接口声明与代码不一致、`danger=true` 接口未确认、`usp_compat` 版本字段缺失/越界、已移除接口、manifest/配置/schema 缺陷、pytest 失败；使用废弃接口给出 warning；
- `verify_in_environment`：登录验证环境并校验版本，必须在 package 前通过；结果写入 `delivery_report.json` 的 `verification_env`；
- `smoke_test` 启动本地 Mock USP（常用任务/库位接口保留有状态 mock；其余当前目录接口按 `response_example` 返回示例响应），
  `scenario=auto` 默认：目录包含库位+创建任务能力时跑 `full_empty_trigger`（`storage-01` FULL，`storage-02/03/04` EMPTY），
  连续跑 2 轮断言恰好创建 1 条 `pick(FULL)→drop(EMPTY)` 任务、无重复在途任务、仅调用当前目录接口、返回码全成功；其他模块插件自动跑 `basic`；
- `finish` 拒绝提前结束：必须 validate + smoke + verify_in_environment 都通过且已 `package_plugin`；任何 `write_file` 都会使旧校验/冒烟/验证结果失效。

## 与正式版平台的边界（待对接）

本 demo 只覆盖 #4 插件开发 Agent 本体；以下按分工由其他同事产出，demo 中先用本地实现占位：

| 依赖 | 负责人 | demo 占位 |
|---|---|---|
| 开放接口信息列表（#1） | 吴佳秀 + 模块负责人 | 按模块+USP 版本导入：`catalog/versions/<version>/catalog.json`（当前 `2.11.2` 为旧上游接口转换的示例快照） |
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
