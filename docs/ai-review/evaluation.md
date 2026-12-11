# AI Review 误报台账（观察期）

> 观察期：上线起 2 周或 ≥20 个真实 PR（先到为准）。
> 每条意见花 10 秒做三态判定；观察期结束由小D汇总，达标线见下表。
>
> **算误报**：问题实际不成立（上下文已有解释 / 风格偏好 / 规则不适用）。
> **不算误报**：问题成立但人工接受风险（报对了，决定不改）。

## 真实 PR 运行记录

| PR | 意见数 | 判定 | 类型/特征 | 备注 |
|---|---|---|---|---|
| #495（fork，fix-dar-pipeline-716） | 快筛 1 | 有效 | 落库时间未用 UTC（确定性规则） | 哨兵触发链路实测；报告 18:21 落评论 |
| #509（fix/learner-back-navigation） | 2 行内 | **真报** | window.history.length 判站内历史不可靠；smartBack ReturnType 耦合 | 同时暴露两个缺陷（总结口径分裂/进度评论失效），已由 #511 修复 |
| #511（修 #509 暴露缺陷的 PR） | 1 行内 | **真报（中间 commit）** | f28 加「发现 N 项已钉」分支漏 return，继续落到通用计数行追加「发现 0 项」——修分裂的代码自己分裂，AI 精确指认到 286 行 | f29 全量汇总已修复；**复盘教训：判定真伪必须对齐「AI 检视的是哪个 commit」而非 PR 最终态**（我据此误判过一次）；已补回归测试 test_report_no_double_count_when_all_inline |

> 复盘方法固化：AI 报告头部 sha 即检视对象，判定前先 `git show <sha>:<文件>` 看被检视版本的真实代码，
> 不要拿最终态 diff 下结论。

## 达标线与出口决策

| 分档 | 达标线 | 不达标动作 |
|---|---|---|
| 高危（推企微） | 误报率 < 30%，回放集 5 个历史事故至少抓出 3 个 | 收紧 prompt 保守化，宁漏勿扰 |
| 建议关注（仅评论） | 误报率 < 50% | 高频误报模式写进忽略规则 |
| 整体出口 | 连续两周达标 | 维持现状；再议二期（自动触发深化） |

## 上线前：历史事故回放记录（漏报测试）

| 回放对象（历史事故） | 是否抓出 | 报告位置 | 备注 |
|---|---|---|---|
| PR #333 公告 published_at 偏 8 小时 | ✅ 语境理解正确 | 2026-11-23 本地回放 | 该 PR 为修复版（无引入性 bug），AI 围绕 UTC 语境给出订正脚本/时区可控测试等扎实建议，知识库锚点生效 |
| PR #331 权限码函数体注册死锁 | ✅ 判定合理 | 2026-11-23 本地回放 | 修复版代码干净，AI 判「未发现明显风险」并补充 2 条接线测试建议——未误报，符合「宁缺毋滥」 |
| PR #338 workflow 覆盖删 73 行门禁 | ☐ | | 待回放（路径规则可直接命中 workflows，LLM 层待验） |
| （待补 2-4 个引入性 bug 原始合并） | ☐ | | 上线前完成 |

> 通道踩坑记录（2026-11-23，deepseek-flash 推理模型）：
> ① reasoning_content 与 content 共享 max_tokens 预算，推理烧尽会返回空 content
>   （finish_reason=length）→ 已加大预算至 16000 并支持 AI_REVIEW_REASONING_EFFORT=low；
> ② 该通道忽略 response_format 自创 JSON 结构 → 解析器已加 normalize 适配层；
> ③ 截断响应不抛异常 → 解析失败自动重调一次 LLM，两次均败才降级「未完成」报告。

<!-- ledger:auto:start -->
### 📈 运行台账（自动生成，勿手改）

> 由 `.github/ai-review/scripts/ledger.py` 维护；口径：快筛自检率 = 有 run 的 PR / 窗内 PR；准确率 = 已判定意见中「有效」占比（判定以人工台账为准，待判定不计入）；意见处置 = PR 评论行尾 ✅/❌ 标记（`verdict.py` 打标，重复判定以最新为准）。

| 指标 | 值 |
|---|---|
| 统计窗 | 2026-12-06 起（2026-12-11 14:43 生成，共 60 个 PR） |
| 快筛自检率 | 59/60 = 98% |
| 深度检视（人工打标/哨兵） | 25 个 PR |
| 红档意见 | 49 条（快筛 34 / AI 15） |
| 意见处置 | 已判 49 / 49（采纳 30 · 不予采纳 19） |
| 准确率（已判定 55 条） | 有效 36 / 误报 19 = 65%；待判定 0 条 |

**按天（UTC+8）**：

| 日期 | PR 数 | 快筛触发 | 深度检视 | 红档意见 |
|---|---|---|---|---|
| 12-07 | 11 | 11 | 4 | 4 |
| 12-08 | 6 | 6 | 1 | 1 |
| 12-09 | 13 | 12 | 5 | 9 |
| 12-10 | 16 | 16 | 11 | 30 |
| 12-11 | 14 | 14 | 4 | 5 |

⚠️ 未触发快筛的 PR：#675（多为上线磨合期；近期若出现需排查触发链路）

**意见流水与判定**：

| PR | 层 | 条目 | 判定 |
|---|---|---|---|
| #647 | 快筛 | `frontend/package.json` 依赖变更——前端依赖引入需要确认来源与兼容性 | ✅ 采纳 |
| #649 | 快筛 | `.github/workflows/test-gate.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #649 | 快筛 | `.github/workflows/ui-regression.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #657 | AI | `ai/core/web_search.py:290` `if results:` 这层判断还兜在外面，`_filter_results` 过滤成空列表之后根本走不到 `_cache_put`，注释和 PR 描述里写的「过滤后为空也缓存」实际上没生效——`USP 2.10.3 | ❌ 不予采纳 |
| #663 | AI | `ai/core/task_adapter.py:402` 更新分支里 `_sync_task_participants` 内部 `db.commit()` 会把 `existing` 的属性全部过期，之后直接 `db.expunge(existing)` 返回，调用方一访问 ` | ✅ 采纳 |
| #664 | 快筛 | `backend/alembic/versions/d6e9b2c47a10_merge_usp_versions.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #664 | 快筛 | `backend/scripts/schema_sync.py` 部署链路——结构门禁脚本变更影响部署准入判定 | ✅ 采纳 |
| #664 | AI | `backend/alembic/versions/d6e9b2c47a10_merge_usp_versions.py:26` 迁移里给 usp_version_settings 加了 members 列，但 downgrade() 直接 return None 完全不回滚；而部署链路不跑迁移，这一列只能靠人工 alembic 或 schema_ | ❌ 不予采纳 |
| #664 | AI | `backend/scripts/schema_sync.py:216` 这个阻断是常开的——模型带了 members 列后，diff_structure 每次都会查，只要哪套环境残留了 retired 的 usp_versions 表，从此那套环境的所有部署都会被 RuntimeError  | ❌ 不予采纳 |
| #667 | 快筛 | `.github/workflows/deploy-split.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #667 | 快筛 | `deploy/gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #667 | 快筛 | `deploy/tests/test_gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #670 | 快筛 | `backend/alembic/versions/f4c27d91a8b0_usp_version_schedule.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #670 | AI | `backend/alembic/versions/f4c27d91a8b0_usp_version_schedule.py:1` 新增了 version_meta 列，而且后端到处直接读它，但这条迁移不会随部署自动跑（deploy 链路不跑 alembic）；代码先上线、库里没这列就直接 1054 报错。 | ❌ 不予采纳 |
| #681 | 快筛 | `backend/alembic/versions/a9e3c6f108d2_usp_product_visibility.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #681 | 快筛 | `backend/tests/test_usp_release_ai.py` 疑似密钥——疑似 API Key 字面量，泄漏即事故；应改为环境变量/Secrets | ❌ 不予采纳 |
| #681 | 快筛 | `backend/tests/test_usp_visibility.py` 疑似密钥——疑似硬编码口令；应改为环境变量/Secrets 引用 | ❌ 不予采纳 |
| #681 | 快筛 | `frontend/src/stores/__tests__/auth.usp.test.ts` 疑似密钥——疑似硬编码口令；应改为环境变量/Secrets 引用 | ❌ 不予采纳 |
| #681 | AI | `backend/alembic/versions/a9e3c6f108d2_usp_product_visibility.py:16` 新增迁移脚本给 users 加列，属 alembic 高危路径；本项目部署链路不跑迁移、由专人执行，且 DDL 不可自动回滚，down_revision 一旦接错还会把版本链搞乱。 | ✅ 采纳 |
| #682 | 快筛 | `backend/alembic/versions/a9e3c6f108d2_usp_product_visibility.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #682 | 快筛 | `backend/alembic/versions/b7d4f0a91c62_usp_version_members.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #682 | 快筛 | `backend/alembic/versions/c2f8a7d04193_usp_version_settings.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #682 | 快筛 | `backend/alembic/versions/d6e9b2c47a10_merge_usp_versions.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #682 | 快筛 | `backend/alembic/versions/f4c27d91a8b0_usp_version_schedule.py` 数据库迁移——alembic 脚本不入远端库、由专人执行；DDL 不可自动回滚，合并前需确认影响 | ✅ 采纳 |
| #682 | 快筛 | `backend/scripts/ensure_task_status_draft.py` 改列风险——schema 门禁不覆盖改类型/改名，需确认新旧字段兼容 | ✅ 采纳 |
| #682 | 快筛 | `backend/scripts/schema_sync.py` 部署链路——结构门禁脚本变更影响部署准入判定 | ✅ 采纳 |
| #682 | 快筛 | `backend/tests/test_usp_release_ai.py` 疑似密钥——疑似 API Key 字面量，泄漏即事故；应改为环境变量/Secrets | ❌ 不予采纳 |
| #682 | 快筛 | `backend/tests/test_usp_visibility.py` 疑似密钥——疑似硬编码口令；应改为环境变量/Secrets 引用 | ❌ 不予采纳 |
| #682 | 快筛 | `frontend/src/stores/__tests__/auth.usp.test.ts` 疑似密钥——疑似硬编码口令；应改为环境变量/Secrets 引用 | ❌ 不予采纳 |
| #682 | 快筛 | `.github/workflows/deploy-split.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #682 | 快筛 | `.github/workflows/test-gate.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #682 | 快筛 | `deploy/gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #682 | 快筛 | `deploy/test_report_notice.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #682 | 快筛 | `deploy/tests/test_gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #682 | 快筛 | `deploy/tests/test_test_report_notice.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #682 | AI | `.github/workflows/test-gate.yml:130` structure-guard 的 if 从「skipped 或（success 且 already_notified != true）」收成只认 skipped——也就是说 prepare-deployment-rep | ❌ 不予采纳 |
| #682 | AI | `backend/scripts/ensure_task_status_draft.py:55` 这个脚本直接对 tasks.status 拼 `ALTER TABLE ... MODIFY COLUMN` 追加 ENUM 值——改枚举正是 schema_sync 门禁明确不管的盲区，而且它靠人手工执行，没有版本号、 | ❌ 不予采纳 |
| #682 | AI | `backend/scripts/schema_sync.py:216` diff_structure 开头新增了这个硬阻断：期望结构里 usp_version_settings 有 members 列、而库里存在 usp_versions 表，就直接 raise RuntimeError。脚 | ❌ 不予采纳 |
| #682 | AI | `backend/alembic/versions/c2f8a7d04193_usp_version_settings.py:12` usp_version_settings 和 usp_version_members 是两张新表，只靠 alembic 建，但部署链路不跑迁移、schema_sync 只补「已有表的可空新列和索引」不建表——代码一上线就 | ❌ 不予采纳 |
| #684 | 快筛 | `backend/scripts/apply_schema_patch.py` 改列风险——schema 门禁不覆盖改类型/改名，需确认新旧字段兼容 | ✅ 采纳 |
| #684 | AI | `backend/scripts/apply_schema_patch.py:187` 新加的 _fix_collection_data_primary_key / _fix_collection_data_column 直接对线上表发 ALTER TABLE：`MODIFY COLUMN id INT N | ❌ 不予采纳 |
| #691 | 快筛 | `.github/workflows/deploy-split.yml` CI/CD 工作流——工作流变更影响构建/部署/门禁行为（历史曾有旧分支合并覆盖门禁的事故） | ✅ 采纳 |
| #691 | 快筛 | `deploy/gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #691 | 快筛 | `deploy/tests/test_gen_release_notes.py` 部署配套——部署目录内其他脚本的变更需要人工过目 | ✅ 采纳 |
| #693 | AI | `backend/app/modules/admin/services/product_versions.py:6` `MANUAL_VERSION` 允许版本号最长 96 位，再加上 `ors:` 前缀后，`UspVersion.version_id` 最长要到 100 个字符；但 `UspVersion.version_id` 的实 | ❌ 不予采纳 |
| #699 | 快筛 | `backend/scripts/schema_sync.py` 部署链路——结构门禁脚本变更影响部署准入判定 | ✅ 采纳 |
| #699 | AI | `backend/scripts/schema_sync.py:215` 门禁只校验 ors_version_settings 表是否存在，但代码已把 ORS 全部读路径切到该表（ors.py 的 version_rows/version_row、usp.py 的 stored_member_ | ❌ 不予采纳 |
| #699 | AI | `backend/scripts/migrate_ors_versions.py:87` cleanup_legacy 会把 usp_version_settings 里 ors: 前缀的行删掉，但 diff 里没有任何证据表明所有读这些旧行的调用方都已改到 OrsVersion——尤其 usp_versio | ❌ 不予采纳 |
| #700 | AI | `backend/app/modules/admin/api/task_agent_reviews.py:89` `row_number` 的排序写成了 `TaskAgentReview.reviewed_at.desc()`，Postgres 里 DESC 默认 NULLS FIRST，未审核回复（reviewed_at 为空）会 | ❌ 不予采纳 |

<!-- ledger:auto:end -->

## 观察期意见台账

> 判定方式（2026-12-03 起）：**优先用 `verdict.py` 直接在 PR 检视评论上打标**
> （`--adopt` 采纳 / `--reject --reason "..."` 不予采纳），ledger.py 自动汇总；
> 本人工表保留为兜底与复盘记录（PR 评论被覆盖后的历史判定仍可查这里）。
> 口径对应：采纳 ≈ 有效；不予采纳需写明属「误报：…」还是「报对但不改：…」，
> 前者 ≈ 误报、后者记「报对但不改」（不计入误报率分母的误报侧）。

| 日期 | PR | 级别 | 意见摘要 | 判定（有效/误报/无法判定） | 备注 |
|---|---|---|---|---|---|
| 2026-11-23 | #492 | 高危(快筛) | quick_screen.py/tests 删列风险+疑似密钥 ×3 | 误报 | 扫描器自命中（规则正则字面量+测试桩）；已修：自我豁免 .github/ai-review/**（6bdec103），复验沉默 |
| 2026-11-23 | #492 | 高危(快筛) | ai-review.yml 工作流变更提醒 | 有效 | 信息性锚点（该 PR 本就改该文件） |
| 2026-11-23 | #495 | 高危(快筛) | build_segmentation_tool.py 时间字段须用 UTC 锚点提醒 | 有效 | #333 事故锚定，方向正确（信息性提醒，PR 确实动了落库脚本） |
| 2026-11-23 | #501 | 高危(快筛) | workflow 变更影响门禁行为 ×2 | 有效 | 提示成立（该 PR 本就改 ai-review 两个 workflow），信息性锚点 |
| 2026-11-25 | #516 | 高危(快筛) | MarkdownRenderer.tsx 命令/动态执行 | 误报 | 快筛正则把 JS 的 .exec(（RegExp 方法）当 Python exec(；#518 已修（否定后瞻） |
| 2026-11-25 | #520 | 高危(快筛) | MarkdownRenderer.tsx 命令/动态执行 | 误报 | 同 #516 根因；当前代码回放 0 命中，修复有效 |
| 2026-11-25 | #521 | 高危(快筛) | deploy-split.yml 工作流变更提醒 | 有效 | 提示成立（该 PR 改部署链路），信息性锚点 |
| 2026-11-26 | #525 | 高危(快筛) | deploy-split.yml 工作流变更提醒 | 有效 | 同 #521，提示成立 |
| 2026-12-11 | #647 | 高危(快筛) | frontend/package.json 依赖变更提醒 ×1 | 有效 | 信息性锚点（PR 确实新增 remark-breaks 依赖） |
| 2026-12-11 | #649 | 高危(快筛) | test-gate/ui-regression 工作流变更锚点 ×2 | 有效 | 信息性锚点（两文件确在 diff） |
| 2026-12-11 | #657 | 高危(AI) | web_search.py:290 过滤空列表不缓存致重复付费搜索 ×1 | 误报 | _cache_put 在 if results: 块内、filter 之后无条件执行，空列表仍入缓存；_cache_get 存 (ts, value) 元组可命中返回，「过滤后为空也缓存」实际生效 |
| 2026-12-11 | #663 | 高危(AI) | task_adapter.py:402 更新分支 commit 后 expunge 未 refresh 致 DetachedInstanceError ×1 | 有效 | 实证：ai 侧 SessionLocal 未设 expire_on_commit=False；_sync_task_participants/_create_spec_doc_if_absent 内部 commit；新建分支有 refresh 且注释点名同坑，更新分支漏；修复=expunge 前补 refresh |
| 2026-12-11 | #664 | 高危(快筛) | alembic merge 脚本 + schema_sync 部署链路锚点 ×2 | 有效 | 信息性锚点（两文件确在 diff） |
| 2026-12-11 | #664 | 高危(AI) | downgrade 不回滚 ×1 | 报对但不改 | 保留列为脚本 docstring 明示故意设计（保列保数据使代码回滚兼容）；members 可空列由 schema_sync 自动补，1054 前提不成立 |
| 2026-12-11 | #664 | 高危(AI) | schema_sync:216 常开阻断 ×1 | 报对但不改 | docstring 第 7 条明示门禁设计：发现 retired usp_versions 先人工对账，绝不自动搬迁/删除；清理后放行非永久卡死 |
| 2026-12-11 | #667 | 高危(快筛) | deploy-split.yml + 部署配套锚点 ×3 | 有效 | 信息性锚点（三文件确在 diff） |
| 2026-12-11 | #670 | 高危(快筛) | alembic schedule 脚本锚点 ×1 | 有效 | 信息性锚点 |
| 2026-12-11 | #670 | 高危(AI) | version_meta 不随部署跑致 1054 ×1 | 误报 | 可空 JSON 新列，schema_sync 门禁按模型 diff 自动补列（ORS-948 机制，prod 已实跑生效） |
| 2026-12-11 | #681 | 高危(快筛) | alembic visibility 脚本锚点 ×1 | 有效 | 信息性锚点 |
| 2026-12-11 | #681 | 高危(快筛) | 疑似密钥测试桩假样本 ×3 | 误报 | sk- 占位串 / password='test-secret' / mock token 全为脱敏与建号自测样本；建议密钥规则加测试目录豁免或占位词识别 |
| 2026-12-11 | #681 | 高危(AI) | users 加列属 alembic 高危路径提醒 ×1 | 有效 | 提醒成立（信息性，按专人执行流程管控） |
| 2026-12-11 | #682 | 高危(快筛) | alembic 迁移锚点 ×5 | 有效 | 信息性锚点（五个迁移脚本均在 diff） |
| 2026-12-11 | #682 | 高危(快筛) | ensure_task_status_draft 改列 + schema_sync 部署链路锚点 ×2 | 有效 | 信息性锚点 |
| 2026-12-11 | #682 | 高危(快筛) | workflow 变更锚点 ×2 | 有效 | 信息性锚点 |
| 2026-12-11 | #682 | 高危(快筛) | deploy 配套锚点 ×4 | 有效 | 信息性锚点 |
| 2026-12-11 | #682 | 高危(快筛) | 疑似密钥测试桩假样本 ×3 | 误报 | 同 #681 根因 |
| 2026-12-11 | #682 | 高危(AI) | test-gate.yml:130 structure-guard 收窄降级 ×1 | 误报 | prepare-deployment-report 仅 workflow_dispatch 运行、PR run 恒 skipped，structure-guard 照常跑；收窄只是去掉部署 run 冗余重复校验，属本 PR 明示改动 |
| 2026-12-11 | #682 | 高危(AI) | c2f8a7d04193 两张新表上线即缺 ×1 | 误报 | schema_sync 对缺失表跳过且注释明示：应用启动 create_all 按模型整表新建兜底 |
| 2026-12-11 | #682 | 高危(AI) | ensure_task_status_draft:55 ENUM 追加盲区 ×1 | 报对但不改 | 脚本即 schema_sync「不改枚举」盲区的官方补缺手段（幂等）；留痕薄弱列后续改进 |
| 2026-12-11 | #682 | 高危(AI) | schema_sync:216 硬阻断 ×1 | 报对但不改 | 同 #664，门禁明示设计 |
| 2026-12-11 | #684 | 高危(快筛) | apply_schema_patch 改列风险锚点 ×1 | 有效 | 信息性锚点 |
| 2026-12-11 | #684 | 高危(AI) | _fix_collection_data_* 直接对线上表 ALTER ×1 | 报对但不改 | 脚本定位即人工补丁命令，幂等条件化（缺才改/扩容不缩窄/门卫限定 collection_data）；BIGINT 缩窄属假设场景 |
| 2026-12-11 | #691 | 高危(快筛) | deploy-split.yml + 部署配套锚点 ×3 | 有效 | 信息性锚点 |
| 2026-12-11 | #693 | 高危(AI) | MANUAL_VERSION 96 位 + ors: 前缀超 version_id 列宽 ×1 | 误报 | UspVersion.version_id 列宽 String(100)，96+4=100 恰好顶格不溢出；压线设计，收紧上限需同步评估列宽 |
| 2026-12-11 | #699 | 高危(快筛) | schema_sync 部署链路锚点 ×1 | 有效 | 信息性锚点 |
| 2026-12-11 | #699 | 高危(AI) | 门禁只查表存在不校验数据搬迁 ×1 | 报对但不改 | 结构门禁按设计不碰数据（报错已指引 migrate 脚本）；空表绕过属人为误操作，数据完整性感知记后续改进 |
| 2026-12-11 | #699 | 高危(AI) | cleanup_legacy 删行致 ORS 版本无处读 ×1 | 误报 | 删除前有复制完整性全量校验；本 PR 自带回归测试断言 sync 后 UspVersion 无 ors: 行；usp_version_tasks 双表并查 |
| 2026-12-11 | #700 | 高危(AI) | reviewed_at.desc() Postgres NULLS FIRST 致已审结论被盖 ×1 | 误报 | 本项目生产/测试库为 MySQL/SQLite（无 Postgres），DESC 均 NULLS LAST，行为与注释意图一致 |
| 2026-12-07 | #647 | 高危(AI) | remarkPlugins 替换 gfm 致预览 GFM 退化（台账外补记：原报告被后续快筛 sticky 覆盖） ×1 | 误报 | 已实证：@uiw/react-markdown-preview@5.2.1 用户插件前置追加、gfm 硬编码队尾恒在；PR 回评澄清+补注释 27a7a5495 |
| | | | | | |

## 观察期小结（结束时填）

- 样本数：___ 个 PR，共 ___ 条意见（高危 ___ / 关注 ___ / 提示 ___）
- 误报率：高危 ___% / 关注 ___%
- 结论：☐ 达标维持 ☐ 调整规则后再观察 ☐ 降级仅评论不推企微
