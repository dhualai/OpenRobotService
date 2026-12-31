# 代码智识（U老师代码检索）

版本化只读代码事实层：`release_manifest.json` + 只读 git 镜像 + 事实索引 +
三个模型工具（`lookup_fact` / `search_code` / `search_version_diff`）与内部辅助
`read_code`。工具结果 `internal_only=true`，仅进入模型内部推理；用户可见输出经过
输出守卫（`guard.py`）拦截/重写，绝不展示源码原文、路径、内部注释、commit。

## 数据目录约定

服务器默认 `CODE_INTEL_HOME=/data/apps/openrobot-code-mirror`（可用环境变量覆盖）：

```
/data/apps/openrobot-code-mirror/
  repos/<仓库名>/          # 只读 git 镜像（保留完整历史与 tag；.git 目录即可）
  manifest/release_manifest.json
  manifest/release_report.json / .md
  index/facts_index.json
  cache/audit.jsonl        # 工具调用/输出拦截审计
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `AI_CODE_INTEL_ENABLED` | `1` | 总开关；未配置镜像/清单时服务自动不暴露工具 |
| `CODE_INTEL_HOME` | `/data/apps/openrobot-code-mirror` | 数据根目录 |
| `CODE_INTEL_REPOS_DIR` | `<home>/repos` | git 镜像目录 |
| `CODE_INTEL_MANIFEST` | `<home>/manifest/release_manifest.json` | 版本清单 |
| `CODE_INTEL_FACTS_INDEX` | `<home>/index/facts_index.json` | 事实索引 |
| `CODE_INTEL_AUDIT_LOG` | `<home>/cache/audit.jsonl` | 审计日志 |
| `CODE_INTEL_TOOL_TIMEOUT_S` | `4`（建议 3~5） | 单次代码工具超时 |
| `CODE_INTEL_BUDGET_SECONDS` | `9` | 每轮代码工具累计耗时上限 |
| `CODE_INTEL_MAX_CODE_CALLS` | `2` | 每轮代码类调用次数上限 |
| `CODE_INTEL_MAX_DIFF_CALLS` | `1` | 每轮版本差异调用上限 |
| `CODE_INTEL_MAX_FACT_CALLS` | `4` | 每轮事实查询上限 |
| `CODE_INTEL_CACHE_TTL_S` | `300` | 检索结果缓存时间 |

## 初始镜像与增量更新

1. 将内部 GitLab 仓库只读镜像到 `<CODE_INTEL_REPOS_DIR>/<仓库名>`（保留全部 tag/历史；
   凭据只放服务器受控位置，不入仓库/日志）。
2. 生成清单与异常报告：

```bash
CODE_INTEL_HOME=/data/apps/openrobot-code-mirror \
  python3 ai/scripts/code_intel/build_manifest.py --workers 8
```

3. 生成最新版事实索引（可选，其它版本按需自动扫描源码）：

```bash
CODE_INTEL_HOME=/data/apps/openrobot-code-mirror \
  python3 ai/scripts/code_intel/build_facts_index.py --versions <版本号,逗号分隔>
```

4. 新版本/补丁发布后的增量更新：

```bash
python3 ai/scripts/code_intel/sync_mirror.py --repos-dir /data/apps/openrobot-code-mirror/repos
```

（`sync_mirror.py` 对已有仓库 `git fetch --tags --prune` 后自动重生成 manifest 与
最新版 facts_index；可挂 supervisor/cron。）

## 工具与路由

- 规划器仅在诊断场景注入代码工具（`lookup_fact` / `search_code` /
  `search_version_diff`）；闲聊、快速提单、提单收集、草稿、车型模式、工具循环收集
  不暴露（`tools.code_tools_ready`）。
- 规划器提示要求诊断场景涉及平台/接口/服务报错、异常行为、实现条件、配置/字段/版本差异时
  主动调用代码工具核查（可与知识库/历史工单并行，无需用户明确要求看代码）；是否调用由模型
  自主判断，无关键词路由表。
- 每轮 `CodeToolBudget` 控制次数/耗时/去重；超时降级为安全提示；预算耗尽后自动收口。
- 工具循环由 `tool_loop.py` 透传 `status(tool, phase=start/end, label_key, elapsed_ms)`
  事件，前端 `ChatPanel` 展示真实阶段文案（短任务防闪烁、正文开始后清除）。
- 调用代码工具的轮次正文先缓冲，经 `guard.sanitize_output` 检查/重写后再下发；
  触发拦截写 `cache/audit.jsonl`（`kind=output_guard`）。

## 测试

```bash
# 纯逻辑（manifest 解析/事实抽取/守卫/预算/工具循环）
pytest ai/tests/test_code_intel.py ai/tests/test_code_intel_pipeline.py ai/tests/test_code_intel_golden_security.py
# 真实 git 小仓库集成（fast-import 构造）
pytest ai/tests/test_code_intel_git.py
```
