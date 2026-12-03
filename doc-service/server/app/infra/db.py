from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.settings import get_settings


def create_db_engine(url: str, **kwargs):
    """MySQL DATETIME 不存时区。连接后把会话拨到 UTC，NOW() 才和代码里的 UTC 时间对齐。"""
    if url.startswith("mysql"):
        connect_args = dict(kwargs.pop("connect_args", None) or {})
        connect_args.setdefault("init_command", "SET time_zone='+00:00'")
        kwargs["connect_args"] = connect_args
    kwargs.setdefault("pool_pre_ping", True)
    return create_engine(url, **kwargs)


def _engine():
    s = get_settings()
    return create_db_engine(s.database_url)


engine = None
SessionLocal = None


def configure(url: str | None = None) -> None:
    global engine, SessionLocal
    db_url = url or get_settings().database_url
    engine = create_db_engine(db_url)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    if SessionLocal is None:
        configure()
    assert SessionLocal is not None
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
