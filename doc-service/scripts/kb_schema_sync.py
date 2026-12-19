#!/usr/bin/env python3
"""部署前智库（doc-service）数据库迁移版本门禁 / 自动迁移。

与摇人吧后端 `backend/scripts/schema_sync.py` 同口径，供 deploy/deploy.py 在
上传代码之前调用（目标机现有智库 venv 解释器执行）：

- check：只读比对目标库 kb_alembic_version 与「本次待部署新代码」的 head；
         落后（含未初始化）返回 2，由部署脚本中止部署；
- sync ：落后时用新代码执行 alembic upgrade head（复用 app.infra.schema.apply_schema，
         与 AUTO_MIGRATE 路径同源，含缺版本表时的存量库引导），升级后复核到 head。

期望版本取自本次待部署的新版 server 目录（--server-root），不是目标机现有旧代码；
数据库连接沿用目标机现有 server 目录的 .env（--env-dir，进程 CWD）。
输出 KB_SCHEMA_* 标记供 deploy.py 解析；退出码：0 通过 / 1 执行失败 / 2 库落后。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _emit(key, value):
    print(f"KB_SCHEMA_{key}={value}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="智库数据库迁移版本门禁")
    parser.add_argument("--server-root", required=True,
                        help="本次待部署的新版 server 目录（含 app/alembic/alembic.ini）")
    parser.add_argument("--env-dir", required=True,
                        help="目标机现有智库 server 目录（含 .env 与 .venv）")
    parser.add_argument("--mode", choices=("check", "sync"), required=True)
    args = parser.parse_args()

    server_root = Path(args.server_root).resolve()
    env_dir = Path(args.env_dir).resolve()
    if (not (server_root / "app").is_dir()
            or not (server_root / "alembic").is_dir()
            or not (server_root / "alembic.ini").is_file()):
        print(f"缺少新版智库代码/迁移文件: {server_root}", file=sys.stderr, flush=True)
        return 1
    if not (env_dir / ".env").is_file():
        print(f"缺少智库环境配置: {env_dir / '.env'}", file=sys.stderr, flush=True)
        return 1

    # CWD 指向现有 server 目录：pydantic-settings 读取其中的 .env（DATABASE_URL 等）；
    # 新代码根目录插到 sys.path 最前，确保模型与迁移文件都来自本次待部署版本。
    os.chdir(env_dir)
    sys.path.insert(0, str(server_root))

    try:
        from app.settings import get_settings
        from app.infra.db import create_db_engine
        from app.infra import schema as schema_mod

        settings = get_settings()
        engine = create_db_engine(settings.database_url)
    except Exception as exc:  # noqa: BLE001 - 部署脚本需要给出明确失败原因
        print(f"智库配置/数据库引擎初始化失败: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        return 1

    try:
        current, head, state = schema_mod.schema_state(engine)
        applied = 0
        if state == "behind" and args.mode == "sync":
            schema_mod.apply_schema(engine)
            applied = 1
            current, head, state = schema_mod.schema_state(engine)
        _emit("DATABASE", engine.url.database or "")
        _emit("CURRENT", current or "未初始化")
        _emit("HEAD", head or "")
        _emit("STATE", state)
        _emit("APPLIED", str(applied))
    except Exception as exc:  # noqa: BLE001
        print(f"智库数据库迁移/版本校验失败: {type(exc).__name__}: {exc}",
              file=sys.stderr, flush=True)
        return 1
    finally:
        engine.dispose()

    if state == "behind":
        print(f"智库数据库结构落后于代码（当前 {current or '未初始化'}，需要 {head}）",
              flush=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
