# 部署流水线（GitHub Actions 一键发布）

在网页上点按钮即可把 **后端 / AI / 前端** 发布到 test 或生产环境，无需本地环境：
构建、备份、上传、重启、健康检查、失败自动回滚全部在流水线内完成。

| 入口 | 位置 | 作用 |
| --- | --- | --- |
| 发布 | `Actions → Deploy → Run workflow` | 门禁 → 备份 → 构建上传 → 重启 → 健康检查 → 失败自动回滚 |
| 回滚 | `Actions → Rollback → Run workflow` | 先列可用备份，再按 id 还原并重启，无需手敲 SSH |

- 流水线定义：[`.github/workflows/deploy.yml`](../.github/workflows/deploy.yml)、[`.github/workflows/rollback.yml`](../.github/workflows/rollback.yml)
- 执行逻辑：[`deploy.py`](deploy.py)（本地 CLI 与 CI 共用同一套实现，避免两套行为漂移）
- 通知脚本：[`notify.py`](notify.py)（企业微信 / 飞书群机器人）、
  [`notify_image.py`](notify_image.py) + [`assets/fonts`](assets/fonts)（`NOTIFY_STYLE=image` 用的自绘卡片图与字体）

## 一、首次启用（一次性）

### 1. 分支要求

`workflow_dispatch` 的按钮只在**默认分支（main）**存在该文件时显示，因此：

- `deploy.yml` / `rollback.yml` 需合入 `main`；
- 真正被部署的代码取自「代码分支」输入（默认 test→`test`、prod→`dev`），
  所以 **`test` 与 `dev` 分支也必须包含新版 `deploy/deploy.py`**（带 `--yes` / `--rollback` / `--list-backups` 等参数），否则流水线会因“未知参数”失败。

### 2. Secrets / Variables

| 名称 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `TEST_SSH_PRIVATE_KEY` | Secret | 是（复用已有） | usp-a 私钥，多条既有 workflow 已在用 |
| `NOTIFY_WEBHOOKS` | Secret | 否 | 多群推送，逗号分隔，每项写 `<url>\|<policy>\|<群名>\|<envs>`（后三段可省）：`policy` = `always`（默认，每条都发）/ `failure`（仅失败或自动回滚）/ `success`（仅成功）/ `off`（永久禁发，仅留档 URL）；`envs` = 分号分隔的环境名（test / prod，**不能用逗号，那是目标分隔符**），只在这些环境发送，缺省所有环境；群名仅作日志标签。例：`群A的url\|always\|研发群,群B的url\|failure\|运维群,群C的url\|always\|发布群\|prod`。<br>注意：**没写进本变量的群本来就不会收到通知**（不在名单 = 不发） |
| `NOTIFY_WEBHOOK` | Secret | 否 | 单群 Webhook（旧变量，作为 `NOTIFY_WEBHOOKS` 的回退，等价 `always`） |
| `NOTIFY_PROVIDER` | Variable | 否 | `wecom`（默认）/ `feishu` |
| `NOTIFY_STYLE` | Variable | 否 | 企微通知样式：`card`（默认，模板卡片）/ `markdown`（markdown_v2）/ `image`（自绘卡片图，字号比模板卡片大 2~3 倍，主旨取「部署分支上最近一条已合并 PR」）。企微图片消息不能点击跳转，因此图片后会紧跟一条只含运行链接的文本。渲染不可用或被企微拒收时自动降级 `image → card → markdown_v2` |
| `DEPLOY_SSH_HOST` | Variable | 否 | 缺省回退 `UI_REGRESSION_SSH_HOST` |
| `DEPLOY_SSH_USER` | Variable | 否 | 缺省 `usp-a` |
| `DEPLOY_SSH_PORT` | Variable | 否 | 缺省 `8802` |
| `DEPLOY_REMOTE_TMP` | Variable | 否 | 缺省 `~/tmp`（服务器 `/tmp` 与 `/data/tmp` 有 sticky/root 权限限制） |
| `DEPLOY_TEST_HEALTH_URLS` | Variable | 否 | 见「健康检查默认地址」 |
| `DEPLOY_PROD_HEALTH_URLS` | Variable | 否 | 见「健康检查默认地址」 |
| `DEPLOY_BACKUP_KEEP` | Variable | 否 | 保留备份份数，缺省 `10` |
| `DEPLOY_SCHEMA_MODE` | Variable | 否 | 后端部署前的数据库结构处理：`off` / `check`（默认 prod）/ `sync`（默认 test）。见「数据库结构门禁」 |
| `RELEASE_LLM_API_KEY` | Secret | 否 | 自动发行说明用的 OpenAI 兼容 LLM Key。**缺省=不自动生成**，继续沿用人工维护的 `docs/RELEASE_NOTES.md` |
| `RELEASE_LLM_BASE_URL` | Variable | 否 | LLM 根地址，缺省 `https://api.deepseek.com`（只允许公网 https，防 SSRF） |
| `RELEASE_LLM_MODEL` | Variable | 否 | 模型名，缺省 `deepseek-v4-flash` |
| `RELEASE_LLM_TIMEOUT` | Variable | 否 | 单次请求超时秒，缺省 `60`（代码内限制在 5~180） |

即 **零新增配置也能直接跑**：SSH 连接信息从既有的 `UI_REGRESSION_*` 回退，健康地址内置实测默认值。

`NOTIFY_STYLE=image` 的运行前提（仅该项需要）：自托管 runner 上要有 Pillow
（`python3 -m pip install --user --break-system-packages pillow`，服务器已装）。
中文字体不需要在服务器上安装——已随 `deploy/assets/fonts/`（Noto Sans SC 子集，OFL 许可证）打进 artifact。
缺 Pillow / 缺字体 / 图片超 2MB / 图片被拒，都会自动降级为模板卡片，通知不会丢。

### 生产 / 测试通知分流与发布说明

- **群路由**：`NOTIFY_WEBHOOKS` 每项的第 4 段 `envs`（分号分隔环境名 test / prod）控制只在哪些环境发送，缺省所有环境。当前约定：**测试环境只发「开源小组」群；生产环境只发「【USP】开源机器人服务平台」群（成功 + 失败都发）**——两群互斥，生产发布不会再重复打扰开源小组。配置示例：
  `开源小组url|always|开源小组|test,USP群url|always|【USP】开源机器人服务平台|prod`
- **生产发布成功**：「更新日志」卡片（简约风：纯文字组标题 + 小黑点）内容按以下顺序确定：
  1. **自动生成（配置了 Key 时默认走这条）**：build job 用
     [`gen_release_notes.py`](gen_release_notes.py) 截取**最近 7 天**已合并 PR
     （`mergedAt` 落在 `now-7d` 内），交给 LLM 合并去重、归纳成「新增功能 / 体验优化 / BUG 修复」
     三组，成功即覆盖打包进 artifact 的 `RELEASE_NOTES.md`；
  2. **人工兜底**：未配置 `RELEASE_LLM_API_KEY`、窗口内无 PR、LLM 调用失败或产出为空时，
     沿用仓库里人工维护的 [`docs/RELEASE_NOTES.md`](../docs/RELEASE_NOTES.md) 的「## 未发布」区
     （各功能负责人在合入后自行追加 `- 条目`）；
  3. 两处都没有条目时退回默认版面（最近一条 PR 标题）。
- 时间口径是**固定往前推 7 天**，不是「上次发布以来」——同一批 PR 跨多次发布会在通知里
  重复出现（产品上接受：宁重不漏）。`chore / docs / ci / test / refactor` 等内部改动不进 LLM 归纳。
- 自动化不触碰通知渲染：生成的文件与人工版同构（`## 未发布` + 三个 `### 组` + `- 条目`），
  `notify.py` 的 `parse_release_notes` 与三种版面逻辑零改动；生成失败只回退、不阻断发布。
- **生产发布失败**：自动改用「建议操作」卡片（红色状态 + 自动回滚告警 + 编号步骤 + 部署元信息）。
- 以上两种生产版面仅影响企微 `image` 样式；降级到 `card` / `markdown_v2` / 纯文本时，
  发布说明会以列表形式附带在 markdown / 文本里，不会丢。

### 3. 健康检查默认地址（均已实测 HTTP 200）

| 环境 | 检查项 |
| --- | --- |
| test | `http://127.0.0.1:9400/api/health`（后端）、`http://127.0.0.1:9411/health`（AI）、`https://usp.ep-zl.com/t/app/`（前端） |
| prod | `http://127.0.0.1:8400/api/health`（后端）、`http://127.0.0.1:8401/health`（AI）、`https://usp.ep-zl.com/p/app/`（前端） |

由**服务器本机** curl 检查（后端/AI 未对公网开放），任一项失败即判定部署失败并自动回滚。

## 二、发布（Deploy）

参数：

| 参数 | 说明 |
| --- | --- |
| `environment` | `test` / `prod`；选 prod 必须在 `confirm` 填 `DEPLOY-PROD` |
| `components` | `all` / `frontend` / `backend` / `ai` |
| `git_ref` | 代码分支；留空则 test→`test`、prod→`dev` |
| `skip_gate` | 紧急跳过测试门禁；日志 / 摘要 / 通知都会标注 |
| `confirm` | 生产确认词 `DEPLOY-PROD` |

执行流程：

1. **guard**：校验生产确认词，解析分支与健康检查地址，输出「部署计划」表格；
2. **gate**：`backend|all → pytest --ignore=tests/tasks`、`frontend|all → vitest run`；
   **非阻塞**（2026-10-08 起）：用例失败只红步骤、不拦部署——gate 跑的是上游 test 代码，
   上游用例漂移的红与本次发布源码无关，稳定发布优先；失败会如实写进 Summary 与通知的
   「测试门禁」栏（「有失败用例（非阻塞放行）」），不谎报「已通过」。
   `ai` 组件无自动门禁（`ai/tests` 依赖外部服务），需人工验证；
3. **deploy**：`npm ci` → `deploy.py` 备份远端 → 构建打包上传 → `supervisorctl restart` →
   健康检查（默认重试 20 次 × 间隔 3 秒）；
4. 健康检查失败 → **自动回滚到本次部署前的备份**并重启，流水线标记失败；
5. Summary 与通知给出备份 id、是否发生回滚、Actions 链接；`deploy.log` 作为 artifact 保留 30 天。

同一环境并发互斥（`concurrency`），不会出现两人同时发布互相覆盖。

### 数据库结构门禁 / 自动补列（`--schema-mode`）

**为什么需要**：`Base.metadata.create_all` 只会建新表、**不会给已有表加新列**，而部署健康检查是纯探活、不查库，
所以「代码比库新」时流水线照样绿灯，直到业务接口报 `1054 Unknown column` 才暴露。该步骤在**上传代码之前**
比对「本次要部署的后端代码（SQLAlchemy 模型）」与「目标库 information_schema」，把这类漂移变成部署前的硬门禁。

| 模式 | 行为 | 默认用于 |
| --- | --- | --- |
| `off` | 跳过（`--schema-mode off`） | 手动应急 |
| `check` | 只读比对；库结构落后于代码即**中止部署** | prod |
| `sync` | 先自动补齐**可安全补**的项，补齐后仍缺才中止 | test |

- **只加不减**：自动修补范围仅限「新增列 / 新增索引」，且仅当该列可空或有 `server_default`（即加列不会
  影响存量数据）。主键、自增列、`NOT NULL` 且无默认值、改类型 / 改枚举 / 改约束、删列 —— 一律标为
  **需人工**，只报告不执行（例如 `wechat_qrcodes.project_id/scene_str` 的删除带业务收尾，绝不允许自动）。
- **期望结构取自新代码**：从本次要部署的后端源码运行模型（不是目标机上跑着的旧版），否则「本次新增的列」根本查不出来。
- **中止即零影响**：门禁在**上传代码之前**执行，失败时线上仍跑旧版；DDL 执行不可回滚（回滚只还原代码，不含库结构）。
- **幂等**：靠 `information_schema` 判重，重复执行不会重复补列。
- 结果写进部署摘要的「数据库结构」一行，并随通知卡片展示（自动补了几列 / 是否因结构中止）。
- 含后端的 `--build-artifacts` 自动将 `backend/scripts/schema_sync.py` 放入产物的 `deploy/schema_sync.py`，不再仅依赖 workflow 额外复制；源文件缺失时构建立即失败。`--from-artifacts` 解包时将该脚本恢复到暂存目录的 `backend/scripts/`，优先使用与本次后端产物配套的版本，仍兼容旧版部署脚本同目录布局。
- 校验脚本文件检查在远端备份前完成，缺失时列出查找路径并中止，不自动关闭结构门禁。旧产物缺少脚本时，需将修复合入实际部署的代码分支后重新触发完整构建/部署；仅重跑失败的 deploy job 会继续复用旧产物。

## 三、回滚（Rollback）

`workflow_dispatch` 的下拉选项是静态的，无法动态列出服务器上的备份，因此采用「先列后选」两步：

1. `action=list`（默认）→ 在 Summary 中列出所有可用备份（id / 创建时间 / 提交 / 组件 / 大小）；
2. 再运行一次，`action=rollback`，把 id 填入 `backup_id`（留空或 `latest` = 最近一份）；
   prod 需在 `confirm` 填 `ROLLBACK-PROD`。

回滚会还原对应组件并重启受影响的服务，随后同样执行健康检查。
备份与回滚组件严格对应：**只还原备份中存在的组件包**（例如前端-only 备份不会动后端）。

## 四、备份约定

远端目录：`$HOME/deploy_backups/{env}/{backup_id}/`

```
$HOME/deploy_backups/test/20260923-152741-381030/
├── frontend.tar.gz / backend.tar.gz / ai.tar.gz   # 仅本次要覆盖的组件
└── manifest.json                                  # id、环境、时间、来源(local|ci)、提交号、组件、各包大小与 sha256
```

- 备份 id 形如 `YYYYMMDD-HHMMSS-<6位随机>`，服务端做白名单校验（防路径穿越 / 命令注入）；
- 每次部署前自动备份，保留最近 N 份（`DEPLOY_BACKUP_KEEP`，默认 10），超出部分自动清理；
- 备份排除 `ai/kb`、`ai/embed_models`、`.venv`、日志、`uploads` 等非代码内容，体积可控（实测前端包约 9.5 MB）；
- 只有包含 `manifest.json` 的目录才视为有效备份；
- **备份或复核失败会中止部署**，不会在没有备份的情况下覆盖线上。

## 五、故障排查

| 现象 | 排查方向 |
| --- | --- |
| Deploy 页面没有 Run workflow 按钮 | 文件尚未合入默认分支 `main` |
| `unrecognized arguments: --yes / --rollback` | 目标分支 `test` / `dev` 上的 `deploy.py` 仍是旧版，需先合入 |
| 门禁有用例失败（gate 步骤红但 job 绿） | 已按非阻塞放行，Summary / 通知标注「有失败用例」；到 gate 日志看明细，判定是本仓改动还是上游用例漂移；紧急情况可勾选 `skip_gate` 连测试都不跑（会被显著标注） |
| 前端构建失败在 `tsc -b` | 类型检查未过，本地 `npm run build:test` 可复现 |
| SSH 连接失败 | 检查 `TEST_SSH_PRIVATE_KEY` 与 `DEPLOY_SSH_*`；preflight 步骤会打印远端 `supervisorctl status` |
| 健康检查失败并自动回滚 | Summary 标注「自动回滚=是」，需人工确认服务；必要时再 Rollback 到更早备份 |
| 部署前报「库结构落后于代码，已中止部署」 | 说明模型里有库中缺的列/索引。test 默认 `sync` 会自动补可空/有默认值的列；`需人工>0` 的项（NOT NULL 无默认值、改类型、删列等）需人工迁移（`backend/alembic/versions/` 或 `backend/scripts/apply_schema_patch.py`）。确认可忽略时用 `--schema-mode off`（或把 `DEPLOY_SCHEMA_MODE` 设为 `off`） |
| 部署前报「缺少结构校验脚本」 | 这是产物依赖缺失，不是数据库结构差异。确认产物中有 `deploy/schema_sync.py`，使用包含修复的目标分支重新构建产物后部署；不要通过关闭数据库校验绕过，也不要只重跑旧产物的 deploy job |
| 没收到通知 | 未配置 `NOTIFY_WEBHOOKS` / `NOTIFY_WEBHOOK` 会跳过；Webhook 域名仅允许企业微信 / 飞书（防 SSRF）；某群策略与本次结果不匹配时也会跳过（如 `failure` 群在部署成功时不发）；目标配了 `envs` 且不在本次环境时同样跳过（如只配 `prod` 的群在 test 部署时不发）。日志会逐条打印每个目标的发送 / 跳过原因 |
| 备份占用磁盘 | 调小 `DEPLOY_BACKUP_KEEP`，或到服务器清理 `~/deploy_backups/<env>/` |

## 六、通知脚本测试（deploy/tests）

发布说明解析 / 群路由 envs / 版面选择 / 数据库结构栏 / 三种版面渲染的回归测试，
以及自动发行说明的 7 天窗口 / 内部改动过滤 / LLM 输出解析 / 渲染兼容
（`deploy/tests/test_gen_release_notes.py`，LLM 全部 mock、不发真实请求）：

（后端 `schema_sync.py` 的纯逻辑单测在 `backend/tests/test_schema_sync.py`，随 gate 的 `pytest` 一起跑。）

结构校验脚本的打包、解包恢复、旧布局兼容及备份前缺文件拦截可单独验证：`python -m pytest deploy/tests/test_schema_artifacts.py -q`。全部使用本地临时文件并模拟远端调用，不连接数据库或服务器。

```bash
python -m pytest deploy/tests -q
```

## 七、本地等价操作

```bash
# 预览（不产生任何远端改动）
python deploy/deploy.py -e test -c all --dry-run

# 真实部署（需本地具备 tar / scp / ssh / npm）
python deploy/deploy.py -e test -c all \
  --ssh-host 125.122.97.107 --ssh-user usp-a --ssh-port 8802 \
  --ssh-identity ~/.ssh/id_ed25519 \
  --health-urls "http://127.0.0.1:9400/api/health,https://usp.ep-zl.com/t/app/"

# 列出备份 / 回滚
python deploy/deploy.py -e test --list-backups --backups-format md \
  --ssh-host 125.122.97.107 --ssh-user usp-a --ssh-port 8802 --ssh-identity ~/.ssh/id_ed25519
python deploy/deploy.py -e test --rollback latest \
  --ssh-host 125.122.97.107 --ssh-user usp-a --ssh-port 8802 --ssh-identity ~/.ssh/id_ed25519 \
  --health-urls "http://127.0.0.1:9400/api/health,https://usp.ep-zl.com/t/app/"
```

## 八、安全边界（本仓库为 public，务必知悉）

**开源代码 ≠ 开放部署权限。** 外部人员可查看代码、workflow 定义与 Actions 日志，但**无法触发部署、无法读取 Secrets**：

| 能力 | 非项目人员 | 有 Write 权限的成员 |
| --- | --- | --- |
| 查看代码 / workflow / Actions 日志 | 可以（public 仓库） | 可以 |
| 点击 `Run workflow` 触发部署 | **不可以**（按钮不可用，API 403） | 可以 |
| 读取 `TEST_SSH_PRIVATE_KEY` 等 Secrets | **不可以**（日志打码；fork PR 按设计也拿不到） | 不能直接读取，但**改 workflow 可间接取用** |
| 修改 `deploy.py` / workflow 并生效 | 不可以（需 PR + review + ruleset 保护） | 需 PR 合并后才生效 |

关键机制与纪律：

1. **触发权限**：`workflow_dispatch` 仅有仓库 **Write 权限**者能触发；本仓库 8 个 fork 均为只读，无法触发。
2. **Secrets 隔离**：Secrets 不会出现在日志（GitHub 自动打码），fork 提交的 PR 事件按设计拿不到 Secrets；
   本仓库 workflow **未使用** `pull_request_target` / `workflow_run`，不存在「以主仓库密钥执行外部代码」的经典漏洞模式。
3. **`git_ref` 白名单（防 secrets 被交给外部代码）**：guard 会拒绝含 `:` 的 ref（`owner:branch` 指向 fork）、
   `refs/pull/*` 等非分支 ref、以 `-` 开头或含 shell 元字符的值，并要求分支**确实存在于本仓库**。
   因此**不要**用他人 fork 的分支名去部署。
4. **workflow 文件即执行配置**：任何改动 `.github/workflows/*` 或 `deploy/deploy.py` 的 PR，
   等同「允许其在 CI 中以服务器密钥执行代码」，**review 必须严格**（尤其新增 `run` 步骤、把 Secret 转进 env/日志、上传到外部地址）。
   脚本内所有用户输入均经 `env` 传递，**不得**直接 `${{ inputs.* }}` 插值进 `run`（脚本注入）。
5. **日志公开**：public 仓库的日志与 Summary 对所有人可见 —— 非敏感连接信息（服务器地址/账号/端口/路径）会明文出现，
   这与团队既有的 `UI_REGRESSION_*` 做法一致；真正的机密是 SSH **私钥**（存于 Secrets），且服务器已禁用密码登录、仅公钥可用。
   **禁止**在 workflow 中 `echo` 任何 Secret 或把 Secret 写入日志与 artifact。
6. **凭据最小化**：流水线**不持有 sudo 密码** —— `usp-a` 属 `supervisor` 组，`supervisorctl restart` 免 sudo，故统一 `--no-sudo`。
7. **生产确认词不是密码**：`DEPLOY-PROD` / `ROLLBACK-PROD` 在 public 仓库中可见，仅用于**防误点**，不构成安全边界；
   真正的边界是触发权限、ref 白名单与 PR review。

> 已知残留风险：复用 `TEST_SSH_PRIVATE_KEY`（`usp-a` 身份 —— 该账号在服务器上有生产写目录与 supervisor 权限）。
> 这是既有 workflow 早已存在的现状，本次未扩大攻击面；如需进一步收敛，可新建仅有 test 权限、无 sudo 的专用部署账号并换用其密钥。

常用可选参数：`--no-backup`（跳过备份，不推荐）、`--backup-keep N`、`--remote-tmp DIR`、
`--yes`（跳过生产交互确认，CI 用）、`--no-sudo`（服务器已给 supervisor 组 socket 权限）。

---

## 谷歌登录 JWKS 本地镜像（ORS-1521 B 方案）

**背景**：后端校验 Google ID token 需要 Google 公开公钥（JWKS）。本服务器直连 Google 证书端点不通，原本从 GitHub 镜像仓（`Zhangjlfdf/google-jwks-mirror`，Actions 每小时同步 Google 官方证书）经 `api.github.com` 拉取。为避免验签可用性依赖 GitHub、并绕开匿名 API 限流（60 次/小时/IP），改为「本机 nginx 静态文件 + 定时同步」：后端 `GOOGLE_JWKS_URL` 指向自家地址，验签时完全不访问外网。

链路：

```
Google 官方证书 ─(GitHub Actions 每小时)→ Zhangjlfdf/google-jwks-mirror
  ─(本机 cron 每 10 分钟：backend/scripts/sync_google_jwks_cron.sh 拉取+校验+原子替换)→
  /data/apps/OpenRobotService/nginx/jwks/google-jwks.json
  ─(nginx location ^~ /t/jwks/、/p/jwks/ 静态 alias)→ https://usp.ep-zl.com/{t,p}/jwks/google-jwks.json
  ─(后端 GOOGLE_JWKS_URL，内存缓存 6 小时)→ 本地验签
```

**一次性部署步骤（`usp-a` 身份，服务器 125.122.97.107）**：

```bash
# 1) 安装同步脚本并首次手动执行（生成 /data/apps/OpenRobotService/nginx/jwks/google-jwks.json）
cp backend/scripts/sync_google_jwks_cron.sh ~/bin/sync_google_jwks_cron.sh
chmod +x ~/bin/sync_google_jwks_cron.sh
mkdir -p /data/apps/OpenRobotService/nginx/jwks
~/bin/sync_google_jwks_cron.sh && tail -3 ~/google_jwks_sync.log
#   期望日志：updated /data/apps/.../google-jwks.json (keys=2, ×××× bytes)

# 2) crontab 加一行（每 10 分钟；与 usp_release_kb_sync_cron.sh 落地习惯一致）
crontab -e
# */10 * * * * $HOME/bin/sync_google_jwks_cron.sh >> $HOME/google_jwks_sync.log 2>&1

# 3) mmp nginx 加静态 location（/data/apps/mmp/nginx/conf/nginx.conf 的 443 server 内；
#    仓库 deploy/nginx/conf/nginx.conf 已同步台账，两块与仓库同款）：
#      location ^~ /t/jwks/ { alias /data/apps/OpenRobotService/nginx/jwks/; add_header Cache-Control "no-store"; }
#      location ^~ /p/jwks/ { alias /data/apps/OpenRobotService/nginx/jwks/; add_header Cache-Control "no-store"; }
#    改完 nginx -t 后在容器内 reload mmp nginx（按现有方式执行）

# 4) 改后端 .env 并重启后端
#    test: GOOGLE_JWKS_URL=https://usp.ep-zl.com/t/jwks/google-jwks.json
#    prod: GOOGLE_JWKS_URL=https://usp.ep-zl.com/p/jwks/google-jwks.json

# 5) 验证
curl -s -o /dev/null -w '%{http_code}\n' https://usp.ep-zl.com/t/jwks/google-jwks.json   # 期望 200
curl -s https://usp.ep-zl.com/t/jwks/google-jwks.json | python3 -c "import json,sys; print(len(json.load(sys.stdin)['keys']))"  # 期望 ≥2
```

**运维要点**：

- **失败保护**：拉取失败（curl 非 2xx/超时/网络错）或 JSON 校验失败（`keys` 为空、缺 `kty/kid/alg/use/n/e`）一律**保留旧文件**不覆盖，原因记入 `~/google_jwks_sync.log`；文件替换为同目录 `mv` 原子 rename，nginx 不会读到半截文件；内容未变不重写（mtime 稳定）
- **换密钥后立即生效**：服务器上手动跑 `~/bin/sync_google_jwks_cron.sh` 后重启后端（清内存缓存）；否则等 cron 下一次同步 + 缓存过期/未知 kid 强制刷新自动生效
- **回滚**：`.env` 的 `GOOGLE_JWKS_URL` 改回 `https://api.github.com/repos/Zhangjlfdf/google-jwks-mirror/contents/public/google-jwks.json` 并重启后端即可（cron/nginx/文件保留不影响）
- **本地测试脚本**（改环境变量指向本地文件即可）：
  `JWKS_SOURCE_URL=file:///tmp/jwks-sample.json JWKS_OUT_FILE=/tmp/out.json JWKS_LOG_FILE=/tmp/sync.log bash backend/scripts/sync_google_jwks_cron.sh`
