# USP 知识库治理规范与运维手册

> 2026-12-21 定稿。覆盖：知识库结构、文档类型与元数据、入库 payload、同步/巡检/效果统计工具链、历史遗留说明。
> 源目录：本地 `D:/Code/OpenRobotService_Data/kb`（唯一真源）；服务器 `/data/apps/OpenRobotService-Data/kb`（同步镜像）；测试/生产 AI 共用服务器 Qdrant。

## 1. 总体结构

```
kb/
├─ team/                      domain=team（问答三路之一）
│  ├─ USP/                    diagnosis_cards/error_codes/manual/faq/overview/release_notes/ui_pages/terminology/translation
│  ├─ ORS/                    服务号手册 manual_ops、product_features
│  └─ kb_supplement/          知识补充审核通过卡（91 篇；单卡增量入库，原服务器独有已 pull 回本地）
├─ company/                   domain=company：product_catalog/vehicle_models/vehicle/common + 工单经验卡
├─ industry/                  domain=industry：standards/navigation
├─ sink_cards/                工单归档沉淀卡留档（不进检索，INDEX.md 索引，仅人看）
├─ ticket_resolutions_cards.jsonl   工单经验卡源（进 company 集合 ticket_resolutions）
├─ _meta/kb_manifest.json     文档元数据清单（见 §2）
├─ _backup/                   覆盖/迁移前备份（manual.md.bak_*、旧媒体 media_bak_*、pull 备份）
└─ README.md                  目录速览（同步到服务器）
```

- 活跃集合指针：`ai/kb/active_{team,company,industry,dispatch}_collection.txt`（每次检索读取；**测试与生产两份指针必须一致**，`kb_sync.py pointers` 可查/同步）。
- 当前集合：team `team_20261217_105711`、company `company_20261216_111414`、industry `industry_20261020_174958`。
- 只有 `team/company/industry` 下的文件进入问答向量库；`sink_cards`、jsonl、`_meta`、`README` 只做文件同步。

## 2. 文档类型（doc_type）与元数据

`_meta/kb_manifest.json` 记录全部 570 篇文档的 `doc_type / module / applicable_version / owner`：

| doc_type | 含义 | 数量(示例) |
|---|---|---|
| `diagnosis_card` | 诊断卡（frontmatter 规范见下） | 230 |
| `kb_supplement` | 知识补充卡 | 91 |
| `release_note` / `release_index` / `release_guide` | 版本历史（一版本一文件）/ 速查·速览·功能索引 / 同步说明 | 76 / 3 / 2 |
| `manual` / `faq` / `overview` / `error_codes` | USP 手册、FAQ、模块概览、平台错误码 | 7 / 3 / 11 / 9 |
| `ui_pages` / `terminology` / `translation` | 页面地图+版本轴 / 术语表 / 翻译表 | 4 / 1 / 2 |
| `ors_doc` | 服务号文档 | 2 |
| `product_catalog` / `product_catalog_index` | 车型产品页 / 目录索引 | 71 / 1 |
| `vehicle_model_doc` | 车型专题（`company/vehicle_models/<车型>/`，payload 标 `vehicle_only`） | 33 (XQE) |
| `vehicle_doc` / `common_doc` | 车端实施/协议/错误 / 公共手册 | 18 / 2 |
| `standard` / `industry_doc` | 行业标准 / 导航 | 3 / 1 |

- 默认 `applicable_version = v2.11.2`、`owner = USP 产品团队`；可用 `kb/_meta/kb_overrides.json`（`{"<domain>/<rel>": {"module": "..."}}`）覆盖单篇。
- 生成/更新清单：`python ai/scripts/kb_manifest_build.py`（文档增删/改名/调类型后必须重跑）。
- 入库时 `kb_markdown.parse()` 通过 `ai/core/kb_taxonomy.get_doc_meta()` 把上述字段写进每个 chunk 的 payload。

### 诊断卡 frontmatter 规范（故障卡 / `type: logic` 逻辑卡通用）

```yaml
---
id: KB-TASK-002            # 必填，= 文件名
title: ...                 # 必填
domain: task               # 必填：map/monitor/peripheral/robot/simulator/system/task/warehousing
type: logic                # 可选：逻辑说明卡（无 severity、无「何时联系研发」）
modules: [Base]            # 必填
severity: high             # 故障卡必填（logic 卡不需要）
symptom_terms: [...]       # 必填，用户口语同义词（并入嵌入文本，桥接语义检索）
anchors:
  error_codes: [...]       # 错误码锚点
  error_keys: [...]
  log_patterns: [...]      # 日志关键字（→ payload.log_patterns）
  ui_paths: [...]          # 页面路由，必须在 ep-rcs-front v2.11.2 router 中存在
  code_refs: [...]         # 源码定位
version_min: ""            # 版本下限（可空）
related_cards: [...]       # 必须都存在于卡片库
---
```
所有 anchors（`error_codes / log_patterns / ui_paths / modules / code_refs / version_min`）会写入 Qdrant payload 供过滤/加权。

### 通用文档头约定

非诊断卡文档不再各自手写版本头，统一由 manifest 给出 `applicable_version / owner / module` 并进 payload；正文内可保留业务说明。

## 3. 入库 payload 与切分

每个 chunk payload 必带：`domain / sub_domain / title / content / source_file / order / doc_type / module / applicable_version / owner`；
另按域/类型追加：
- 诊断卡：`card_id / card_domain / severity / symptom_terms / related_cards / error_codes / ui_paths / log_patterns / modules / code_refs / version_min`，`sub_domain="usp_cards"`
- company：`brand`；`vehicle_models/<车型>/*` 中**一级标题带车型代号**（如 XQE）的文档加 `vehicle_only: true`（1218 收窄：同目录下的通用调度/车端文档——如 `24_调度错误码大全`、`20~24_调度排查*`、`02/03/40~47` 车端手册——对所有车型通用，不加 `vehicle_only`，否则常规提问搜不到）
- 错误码：`error_code / category / level / description_cn / solution_cn`
- 手册：`images / section / chapter`

切分：诊断卡一卡一 chunk；faq 按 `###` 一 QA 一块；manual 按 `##` 节（>2000 字细切）并抽图片；错误码按表格行；其他按 `##`（>3000 字再切）。
`sub_domain` 显示标签统一在 `ai/core/kb_taxonomy.py::SUB_DOMAIN_LABELS`（pipeline 引用）。

### 定向召回（不靠向量碰运气）

- 型号目录：`ai/core/model_catalog.py` → XP1 → `product_catalog/XP1*.md`（company 域过滤召回）
- 版本历史：`ai/core/version_catalog.py` → `v2.8.3` / `2.9.0` → `USP/release_notes/版本历史/* vX 功能与问题.md`（team 域过滤召回，避免「USP版本号速查」短句占满精排池）
- 两者结果均放在 `_balanced` 候选池最前（reranker 前 8 上限），是否进 prompt 仍由 reranker 决定。

## 4. 人工知识三入口

| 入口 | 位置 | 是否进检索 | 写入方式 |
|---|---|---|---|
| 知识补充（chat_qa） | `team/kb_supplement/*.md`（91 篇） | 是（team 集合，`sub_domain=kb_supplement`） | 审核通过后进程内单卡 upsert（`ing.rebuild=False`），**不要走 ingest_all** |
| 工单沉淀卡 | `sink_cards/*.md`（34 张）+ `INDEX.md` | 否（仅留档浏览） | 归档审核通过落盘；`kb_sink_index.py` 重生成索引 |
| 工单经验卡 | `ticket_resolutions_cards.jsonl`（258 条） | 是（company 集合 `ticket_resolutions`，无 source_file） | 工单解决后导出入库 |

## 5. 工具链（`ai/scripts/`）

| 工具 | 作用 |
|---|---|
| `kb_sync.py status` | 本地文件 ↔ 服务器文件 ↔ Qdrant 覆盖 / 双环境指针 三方体检 |
| `kb_sync.py pull [--force-server]` | 把服务器独有/更新文件（含 media 图片、kb_supplement、sink_cards、jsonl、_meta）拉回本地（覆盖前自动备份 `_backup/`） |
| `kb_sync.py push [--ingest]` | 上传本地新增/变更文件（服务器侧自动 tar 备份到 `/home/usp-a/kb_sync_backup_*.tar.gz`）+ 按篇增量入库（按 source_file 删旧点 → 批量 embed/upsert） |
| `kb_sync.py reingest --domain team\|company\|industry\|all` | 不改文件、仅按篇重建向量（改切分/payload 元数据后全量刷新用） |
| `kb_sync.py verify` | 校验：集合 source_file ↔ 服务器源文件（缺/多/无 source_file 点数）+ test/prod 指针一致 |
| `kb_sync.py pointers [--sync]` | 查看/以 test 为准同步 prod 指针（备份 `.bak-时间戳`） |
| `kb_manifest_build.py` | 生成 `_meta/kb_manifest.json` |
| `kb_lint.py` | 质量门禁：manifest 覆盖、诊断卡 frontmatter/id/related_cards/ui_paths(v2.11.2 路由)、图片引用存在、禁止「售后」、禁止空壳版本历史、域目录禁止 .bak/临时文件、旧菜单名 warning |
| `kb_sink_index.py` | 生成 `sink_cards/INDEX.md` |
| `kb_effect_report.py` | 周报未直答/未覆盖清单 → 反查 KB 文档级效果报告（见 §7） |

标准改库流程：改本地 → `kb_manifest_build.py` → `kb_lint.py` → `kb_sync.py push --ingest` → `kb_sync.py verify`。

## 6. 历史遗留与废弃

- `project/`、`personal/` 为预留空域（无活跃集合、无指针）；`active_task_resolutions_collection.txt` 为空指针（local）。
- `dispatch` 域（`dispatch_20260907_185713`，366 条派单历史）走派单模块独立链路，不经 `kb_sync`，不参与问答三路检索。
- Qdrant 历史旧集合（2026-07 早期架构，无代码引用，保留只读不删）：`faq_docs_*`、`platform_faq_*`、`operation_docs_*`、`troubleshooting_*`、`translation_*`、`cheduan_*`、`cheduan_manual_*`。
- 上一代活跃集合（rollback 用，仅清理策略保留 2 份）：`company_20261216_111002`、`team_20261217_104323`、`industry_20260922_084910`、`dispatch_20260820_085832`。
- 本地 `ai/kb/qdrant/collection/*` 是若干历史本地快照（仅离线/应急用，dar 默认走服务器测试环境）。
- 域目录内 `.bak` 文件与 `media_bak_*` 媒体目录已于 2026-12-21 移入 `kb/_backup/`。

## 7. 效果统计闭环（文档级）

见 `ai/scripts/kb_effect_report.py`：读取 `export_dar/<env>/processed` 最新 `weekly_*.json` / `unanswered_*.json` / 检索判定文件，输出：
- 失败段反查命中的 KB `source_file` / `doc_type` 排行（未直答/未覆盖分别统计）
- 建议优先补写的文档/主题清单
产物写到 `export_dar/<env>/processed/kb_effect_<date>.json/.md`。
