# AI 检视使用说明（ORS-1149）

## 贡献约定

**协作者统一使用主仓分支提 PR（不经过 fork）**。fork PR 的深度检视事件
GitHub 不派发（无 secrets 必失败，实测 4 次全零），快筛虽能跑但无评论能力。

## 触发方式

| 场景 | 操作 | 执行者 |
|---|---|---|
| 深度检视（含规则快筛） | **自动**——同仓 PR 打开/更新/重开即触发（约 1~2 分钟） | 无需操作 |
| 手动重检深度检视 | PR 页面右侧 Labels 勾选 `ai-review`（跑完自动摘掉） | 任意有写权限成员 |
| fork PR | 仅规则快筛（无 secrets，不能深度检视、无评论能力） | 协作者请改用主仓分支 |
| 台账自动同步 | 已配置——PR 事件（等检视完成后）与合入 test / dev 的 push 自动 `ledger.py --since 2026-11-23T00:00:00Z --push` | 无需操作 |

> 当前 AI Review 仅针对**合入 `test` / `dev` 分支**的 PR（workflow `branches: [test, dev]`）。
> 合并策略由仓库 ruleset 区分：`test` 允许跳过 AI 深度检视直接合入（不设必填检查）；
> `dev` 将 `AI Review` 设为必填状态检查，自动触发且检视通过前不可合入（不可跳过）。

深度检视触发后：PR 评论区出现 ⏳ 进度评论（分阶段打勾 + 已进行秒数），
约 1~2 分钟自动替换为检视报告；报告内含确定性规则快筛命中（置顶红组）。
LLM 失败时报告仍会给出「未完成」提示，并保留规则快筛命中项。

## 报告解读

- 🔴 **必须采纳**：合入前应处理的问题（高危/涉库/密钥/部署链路）；
- 💡 建议折叠在每条下方，含影响、改法与收益；
- 报告**不阻塞合并**，是否采纳由人工判断；
- `🔄 较上次检视：新增 X 条，已消除 Y 条` 为与上次报告的增量对比；
- 尾部 `⏱ 总耗时` 为本次检视的分项耗时。

## 意见处置（采纳 / 不予采纳）

看完报告后直接在 PR 评论上打标，`ledger.py` 会自动汇总进运行台账，
**无需再往 evaluation.md 人工表誊写**：

```bash
cd .github/ai-review/scripts
# 列出意见条目（含序号与档位）
python verdict.py --pr 607 --list
# 采纳
python verdict.py --pr 607 --item 1 --adopt
# 不予采纳（原因必填；建议写明属「误报」还是「报对但不改」）
python verdict.py --pr 607 --item 2 --reject --reason "误报：正则把 .exec( 当 exec("
```

- 标记直接追加在对应意见行尾（`✅ **采纳**` / `❌ **不予采纳**：原因`），
  重复判定自动覆盖旧标记，并署名判动人（默认 gh 登录名）与日期；
- 默认操作深度检视报告，该 PR 只有快筛评论时自动回落（也可 `--layer quick` 指定）；
- 判定前先看报告头部的 sha（`git show <sha>:<文件>` 看被检视版本，
  不拿 PR 最终态下结论——曾据此误判过一次，见 evaluation.md 复盘）；
- AI 重新检视会整体更新报告评论，旧标记随之被覆盖，需按新报告重判；
- 本地试标记效果可加 `--dry-run`（只打印新评论体，不写回 GitHub）。

## 后台台账页（周维度）

后台「系统工具 → AI 检视台账」（`/admin/ai-review-ledger`，权限 `frontend:admin:ai-review:show`）
按 UTC+8 自然周展示 PR 覆盖、红档意见与采纳率，可直接点 ✅/❌ 判定
（先回写 PR 评论行尾标记，再落库 `ai_review_ledger_prs/items` 两张表）。

数据由 `ledger.py` 生成并自动推送到后端（GitHub Actions `ai-review.yml` 的
`sync-ledger` job：PR 事件等检视完成后触发、合入 test / dev 的 push 后触发；
推送地址默认生产 `https://usp.ep-zl.com/p/api/admin/ai-review/ingest`，
可用仓库 Variable `AI_REVIEW_LEDGER_URL` 覆盖；token 走仓库 Secret
`AI_REVIEW_LEDGER_TOKEN`，需与后端 `AI_REVIEW_INGEST_TOKEN` 一致；
页面判定回写另需后端配置 `AI_REVIEW_GITHUB_TOKEN`）：

```bash
cd .github/ai-review/scripts
# 手动补齐/本地验证：从上线日全量 → 推送入库
AI_REVIEW_LEDGER_TOKEN=<token> python ledger.py --since 2026-11-23T00:00:00Z \
  --push https://usp.ep-zl.com/p/api/admin/ai-review/ingest
# 或 --json 仅导出本地文件
```

判定口径：采纳率 = 采纳 /（采纳 + 不予采纳），待判定不计入；PR 评论标记为权威，
AI 重新检视覆盖评论后旧标记失效，需按新报告重判。

## 已知限制

- 部署机/服务器上的深度检视增强（如 PR 评论命令 `/ai-review`）为二期候选，
  未实现；
- AI 检视意见由 LLM 生成，存在误报可能——观察期误报记录见
  [evaluation.md](evaluation.md)。
