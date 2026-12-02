from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.database.backend import (
    begin_write as immediate_transaction,
    configure_engine,
    connect_args_for_url,
    get_backend_stats as get_sqlite_stats,
    reset_backend_stats as reset_sqlite_stats,
    write_with_retry as run_with_sqlite_retry,
)


def build_engine(database_url: str | None = None, *, settings: Settings | None = None) -> Engine:
    cfg = settings or get_settings()
    url = database_url or cfg.DATABASE_URL
    connect_args: dict[str, Any] = connect_args_for_url(url, cfg)
    engine = create_engine(url, connect_args=connect_args, future=True)
    configure_engine(engine, database_url=url, settings=cfg)
    return engine


_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = build_engine()
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autoflush=False, autocommit=False, expire_on_commit=False)
    return _SessionLocal


def reset_engine_cache() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_db() -> Generator[Session, None, None]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


__all__ = [
    "build_engine",
    "get_db",
    "get_engine",
    "get_session_factory",
    "get_sqlite_stats",
    "immediate_transaction",
    "reset_engine_cache",
    "reset_sqlite_stats",
    "run_with_sqlite_retry",
]
