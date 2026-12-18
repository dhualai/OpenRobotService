from __future__ import annotations

import logging
import os
from pathlib import Path

from sqlalchemy.engine import Engine

from app.infra.models import Base

SERVER_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config(engine: Engine):
    from alembic.config import Config

    cfg = Config(str(SERVER_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(SERVER_ROOT / "alembic"))
    url = os.environ.get("DATABASE_URL") or engine.url.render_as_string(hide_password=False)
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def apply_schema(engine: Engine) -> None:
    from alembic import command
    from sqlalchemy import inspect, text

    cfg = _alembic_config(engine)

    if inspect(engine).has_table("kb_users") and not inspect(engine).has_table("kb_alembic_version"):
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE kb_alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO kb_alembic_version (version_num) VALUES ('0001_initial')"))
    command.upgrade(cfg, "head")


def _current_revision(engine: Engine) -> str | None:
    from sqlalchemy import inspect, text

    if not inspect(engine).has_table("kb_alembic_version"):
        return None
    with engine.connect() as conn:
        row = conn.execute(text("SELECT version_num FROM kb_alembic_version")).first()
    return row[0] if row else None


def schema_state(engine: Engine) -> tuple[str | None, str | None, str]:
    """只读比对库内迁移版本与代码 head，返回 (current, head, state)。

    state: ok（一致）/ behind（库落后于代码或无版本表）/ ahead（库版本不在当前代码迁移链上，
    常见于代码回滚而库未回退）。
    """
    from alembic.script import ScriptDirectory

    cfg = _alembic_config(engine)
    script = ScriptDirectory.from_config(cfg)
    head = script.get_current_head()
    current = _current_revision(engine)
    if current == head:
        return current, head, "ok"
    if not current:
        return current, head, "behind"
    try:
        known = {rev.revision for rev in script.walk_revisions("base", head)}
    except Exception:
        known = set()
    if current in known:
        return current, head, "behind"
    return current, head, "ahead"


def ensure_schema(engine: Engine, auto_migrate: bool = False) -> None:
    """启动时处理库结构，默认绝不执行迁移或建表。

    - auto_migrate=False（默认）：只做只读版本比对；库结构落后于代码时拒绝启动，
      提示先由专人执行 alembic upgrade head。库版本领先于代码（代码回滚场景）仅告警。
    - auto_migrate=True（显式开启，仅临时排障用）：执行 alembic upgrade head，
      失败时回退 create_all。
    """
    if auto_migrate:
        try:
            apply_schema(engine)
        except Exception:
            logging.getLogger("topo.schema").exception("alembic upgrade failed; create_all fallback")
            Base.metadata.create_all(engine)
        return

    current, head, state = schema_state(engine)
    if state == "ok":
        return
    if state == "behind":
        raise RuntimeError(
            f"智库数据库结构落后于代码（当前 {current or '未初始化'}，需要 {head}）；"
            "部署流程不自动执行迁移，请先由专人执行 .venv/bin/alembic upgrade head 后再启动"
            "（仅临时排障可显式设置 AUTO_MIGRATE=1）"
        )
    logging.getLogger("topo.schema").warning(
        "智库数据库结构版本(%s)领先或未知于当前代码(%s)；可能是代码回滚而库未回退，"
        "请人工确认兼容性并决定数据库处理方式",
        current,
        head,
    )


def create_all(engine: Engine) -> None:
    Base.metadata.create_all(engine)
