# 智库（doc-service）挂到摇人吧 · 部署说明

智库作为**独立微服务**挂在摇人吧同源域名（`https://usp.ep-zl.com`）下，零 CORS，
账号统一走摇人吧登录态。test 与 prod 两套环境**数据完全隔离**：

| 环境 | 访问入口 | supervisor 进程 / 端口 | MySQL 库 / 账号 | 摇人吧后端 |
|------|----------|------------------------|-----------------|------------|
| test | `/t/app/kb/` | `test-open-robot-kb` / `127.0.0.1:9420` | `helpdesk_test` / `kb_test` | `127.0.0.1:9400` |
| prod | `/p/app/kb/` | `openrobot-kb` / `127.0.0.1:9421` | `helpdesk_724` / `kb_prod` | `127.0.0.1:8400` |

```text
浏览器 https://usp.ep-zl.com/t/app/kb/          → mmp nginx → 静态产物（web-dist/）
浏览器 https://usp.ep-zl.com/t/app/kb/api/v1/…  → mmp nginx → 127.0.0.1:9420
                                                                    │
                                              supervisor: test-open-robot-kb
                                                                    │
                                              MySQL helpdesk_test（账号 kb_test，表名 kb_*）
                                                                    │
                                    ORS_BASE_URL=127.0.0.1:9400（摇人吧 test 后端）
```

> 本目录保留首次搭建/应急手工步骤；日常代码与前端发布已并入摇人吧 `deploy/deploy.py`
> 与 deploy-split 流水线的 `kb` 组件（见文末「已知待办」）。

## 硬约束（数据隔离）

1. 智库表建在摇人吧同机的 MySQL 里，表名以 `kb_` 开头，迁移版本记在 `kb_alembic_version`，
   不写摇人吧自己的 `users` / `alembic_version` / `kb_supplement_*` 表。
2. **一个环境一个库、一个账号**：`kb_test` 只有 `helpdesk_test.*` 权限，`kb_prod` 只有
   `helpdesk_724.*` 权限，跨库访问会被 MySQL 拒绝。`root` 仅留给运维建表和应急，
   不写进智库服务配置（摇人吧后端自身的数据库账号治理另行处理）。
3. **两套密钥各自独立**：`TOPO_CONTENT_KEY` / `SESSION_SECRET` 按环境各生成一套，
   绝不能把生产密钥填到测试（混用会导致正文解密失败）。迁移旧数据时目标环境的
   `TOPO_CONTENT_KEY` 必须沿用该环境旧 Postgres 进程里那一把。
4. 测试数据只从测试旧 PG 迁，生产数据只从生产旧 PG 迁；不要把生产库复制到测试。

## 前置条件

| 项 | 说明 |
|----|------|
| 服务器 | 125.122.97.107（摇人吧所在机） |
| 账号 | `usp-a`（在 supervisor 组，`supervisorctl` 免 sudo） |
| **root 配合** | ① 写 `/etc/supervisor/conf.d/` ② 建/调整 MySQL 账号 ③ 改 mmp nginx 并 reload |
| 摇人吧后端 | test 监听 `127.0.0.1:9400`，prod 监听 `127.0.0.1:8400`（账号校验目标） |
| 权限码 | 摇人吧侧给目标用户 `frontend:kb:write`（否则只读；同步自 admin 的用户为文档管理员） |

## 步骤

### 1. 建库账号（需 root）

两个环境的库已存在（摇人吧主库），只需为智库建专用账号并授权：

```sql
CREATE USER 'kb_test'@'127.0.0.1' IDENTIFIED BY '<随机口令>';
GRANT ALL PRIVILEGES ON helpdesk_test.* TO 'kb_test'@'127.0.0.1';

CREATE USER 'kb_prod'@'127.0.0.1' IDENTIFIED BY '<随机口令>';
GRANT ALL PRIVILEGES ON helpdesk_724.* TO 'kb_prod'@'127.0.0.1';
FLUSH PRIVILEGES;
```

### 2. 放代码 + 建表

```bash
# test 示例；prod 把路径换成 /data/apps/OpenRobotService/kb-portal/
cd /data/apps/TestOpenRobotService/kb-portal/server
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/alembic upgrade head          # 建 kb_* 全部表与 kb_alembic_version
```

> **已并入部署流水线门禁（与摇人吧后端同口径）**：`deploy/deploy.py --schema-mode` 在上传代码前
> 对新版代码迁移 head 与目标库 `kb_alembic_version` 做比对——test 默认 `sync` 自动执行
> `alembic upgrade head`，prod 默认 `check` 只读校验、落后即中止部署（需先由专人手工执行
> `.venv/bin/alembic upgrade head` 再部署）。进程启动时 `AUTO_MIGRATE` 仍默认关闭，只做只读版本
> 比对、落后拒绝启动，作为最后兜底。

### 3. 配环境变量

至少四项（缺一项服务拒绝启动，fail-closed）：

| 变量 | test | prod |
|------|------|------|
| `DATABASE_URL` | `mysql+pymysql://kb_test:<pw>@127.0.0.1:3306/helpdesk_test?charset=utf8mb4` | `mysql+pymysql://kb_prod:<pw>@127.0.0.1:3306/helpdesk_724?charset=utf8mb4` |
| `TOPO_CONTENT_KEY` | 测试旧 PG 进程沿用的密钥 | 生产旧 PG 进程沿用的密钥 |
| `SESSION_SECRET` | 独立随机串（16 字节以上） | 独立随机串（16 字节以上） |
| `ORS_BASE_URL` | `http://127.0.0.1:9400` | `http://127.0.0.1:8400` |

### 4. 起 API 进程（需 root）

- test 模板：`deploy/ors/supervisor-test-open-robot-kb.conf`（库 `helpdesk_test`）
- prod 模板：`deploy/ors/supervisor-openrobot-kb.conf`（库 `helpdesk_724`）

> ⚠️ 这两个模板只含 API 的 `[program:...]` 段，**不含旧 PG 的 `[program:*-pg]`**。
> 如果目标机 `/etc/supervisor/conf.d/` 现有配置还包含 `[program:test-open-robot-kb-pg]` /
> `[program:openrobot-kb-pg]` 且旧 PG 仍需保留，**不要直接整文件覆盖**；先合并现有 `*-pg` 段，
> 或确认旧 PG 已退役后再替换。复制时必须使用确切的目标文件名，避免同 program 名冲突。

```bash
# test（目标文件名必须与现网一致）
sudo cp deploy/ors/supervisor-test-open-robot-kb.conf /etc/supervisor/conf.d/test-open-robot-kb.conf
# prod 同理：sudo cp deploy/ors/supervisor-openrobot-kb.conf /etc/supervisor/conf.d/openrobot-kb.conf
# 分别替换 CHANGE_ME_*、SESSION_SECRET、TOPO_CONTENT_KEY。
supervisorctl -c /etc/supervisor/supervisord.conf reread
supervisorctl -c /etc/supervisor/supervisord.conf update
supervisorctl -c /etc/supervisor/supervisord.conf status test-open-robot-kb
curl -s 127.0.0.1:9420/api/v1/health      # 期望 {"ok":true,...}
```

> 服务器上默认 supervisord 配置路径不是自动找到的，`supervisorctl` 统一加
> `-c /etc/supervisor/supervisord.conf`。

### 5. 发前端（带 base 构建）

```bash
cd doc-service/web
npm ci
VITE_BASE=/t/app/kb/ npm run build        # prod 用 VITE_BASE=/p/app/kb/
# 上传 dist 内容到 /data/apps/TestOpenRobotService/kb-portal/web-dist/（test）
# 或 /data/apps/OpenRobotService/kb-portal/web-dist/（prod）
```

前端静态目录用 `web-dist/`，不要放进摇人吧 deploy 会清空的 `nginx/html/test/`。

### 6. 加 nginx location（需 root）

把 `deploy/ors/nginx-kb-test.location.conf`（prod 用 `nginx-kb-prod.location.conf`）里的两段
**原样追加**到 `/data/apps/mmp/nginx/conf/nginx.conf` 中 `server_name usp.ep-zl.com`
的 server 块内，然后：

```bash
sudo nginx -t -c /data/apps/mmp/nginx/conf/nginx.conf
sudo nginx -s reload -c /data/apps/mmp/nginx/conf/nginx.conf
```

## 旧 Postgres → MySQL 迁移

一次性脚本：`deploy/ors/migrate_pg_to_mysql.py`（只读旧 PG、写目标 MySQL；保留密文/主键/UTC 时间；
跳过旧 `sessions`；只写 `kb_*` 表，不碰 `kb_supplement_*` 等摇人吧表）。

切换窗口里先停目标环境的 kb API 进程，再：

```bash
cd <环境>/kb-portal/server
SOURCE_DATABASE_URL='postgresql+psycopg://topo:<pw>@127.0.0.1:5433/topo' \
TARGET_DATABASE_URL='mysql+pymysql://kb_test:<pw>@127.0.0.1:3306/helpdesk_test?charset=utf8mb4' \
TOPO_CONTENT_KEY='<该环境密钥>' \
.venv/bin/python ../deploy/ors/migrate_pg_to_mysql.py --dry-run

# 核对无误后去掉 --dry-run 正式执行；目标仅允许 helpdesk_test / kb_test*，
# 写生产 helpdesk_724 时必须显式加 ALLOW_PROD=1
```

迁移完成后逐表核对行数、抽模块/文档解密、拉一次 `/api/v1/health` 与登录态校验，
确认无误再启用进程。旧 Postgres（test 5433 / prod 5434）在核对通过前保持不动；
目标环境 `TOPO_CONTENT_KEY` 必须与源 PG 一致，否则迁移脚本解密校验会报错。

## 验证清单

| # | 检查 | 期望 |
|---|------|------|
| 1 | `curl -I https://usp.ep-zl.com/t/app/kb/` 与 `/p/app/kb/` | 200，HTML 资源路径带对应 base |
| 2 | 未登录访问 `/t/app/kb/` | 跳转到 `/t/app/login?from=...` |
| 3 | 未带 token 请求 `/api/v1/me` | 401 |
| 4 | 看进程 env / MySQL `information_schema.PROCESSLIST` | test 连 `helpdesk_test`、prod 连 `helpdesk_724` |
| 5 | 用 `kb_test` 查 `helpdesk_724.kb_users`（反向同理） | 权限拒绝（1142） |
| 6 | 登录后访问对应页面 | 数据正常加载，`/api/v1/me` 200 |
| 7 | 有 `frontend:kb:write` / admin 的账号 | 能编辑模块/发布版本；无权限只读 |
| 8 | `supervisorctl -c /etc/supervisor/supervisord.conf status <进程>` | RUNNING，health 返回 `{"ok":true}` |
| 9 | 两侧 `kb_supplement_questions` / `kb_supplement_drafts` 行数 | 各自不变，未被迁移脚本触碰 |

## 回滚

| 层级 | 做法 |
|------|------|
| nginx | 删掉追加的两段 location，`nginx -t && reload` |
| 进程 | `supervisorctl -c /etc/supervisor/supervisord.conf stop <进程>` |
| 前端 | 删掉对应 `web-dist/` 目录 |
| 代码 | `deploy/deploy.py` 的 `--rollback` 只还原 `server` 代码与 `web-dist`，**不包含数据库**；新版若已跑过迁移，旧代码启动时库版本会领先于代码（进程仅告警不拒绝启动），兼容性需人工确认 |
| 数据 | 只删对应库里 `kb_` 开头的表和 `kb_alembic_version`，不要动摇人吧自己的表；不要用 `alembic downgrade` 直接回退线上结构，需要回退时由专人评估或按发版前数据库备份恢复 |

## 已知待办

1. **已并入 `deploy/deploy.py` 与 deploy-split 流水线**：`all` 包含 `kb` 组件（也可单独选择
   `components=kb`）。自动构建 `doc-service/web`（按环境注入 `VITE_BASE`）、打包 server 代码与
   `web-dist`，部署时覆盖 `server/{app,alembic,alembic.ini,pyproject.toml}` 与 `web-dist`
   （保留远端 `.venv`/`.env`/`logs`），备份/回滚包含 `kb.tar.gz`（不含数据库，回滚不回退迁移），
   健康检查默认包含 9420/9421 的 `/api/v1/health`。`pyproject.toml` 依赖变化仍需人工同步服务器 `.venv`。
   数据库迁移由部署前 `--schema-mode` 门禁处理（test `sync` 自动 `alembic upgrade head`、
   prod `check` 只读校验并拦截落后库；与后端同一 `DEPLOY_SCHEMA_MODE`），进程启动的
   `AUTO_MIGRATE` 仍默认关闭（仅显式设为 `1` 才在启动时自动 `alembic upgrade head`）。
   上方手工步骤保留用于首次搭建、prod 迁移与应急恢复。
2. **MySQL 上的完整用例**尚未在服务器实跑。本机可对库 `kb_test` 跑
   `doc-service/server` 的 pytest，不要把 `TOPO_TEST_DATABASE_URL` 指到 `helpdesk_724` 或
   `helpdesk_test`（单测会 drop_all，只允许 `kb_test` 开头库名）。
