"""
Database management with SQLModel + aiosqlite.

Per-Instance database path, lazy initialization, WAL mode.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Dict

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.instance import Instance


# ---------------------------------------------------------------------------
# DB path
# ---------------------------------------------------------------------------

def _db_path() -> str:
    instance_id = Instance.project().id
    data_dir = Path(Constants.PathConstants.StoragePath)
    data_dir.mkdir(parents=True, exist_ok=True)
    return (data_dir / f"{instance_id}.db").as_posix()


# ---------------------------------------------------------------------------
# Per-Instance engine & session factory (lazy)
# ---------------------------------------------------------------------------

_engines: Dict[str, AsyncEngine] = {}
_session_factories: Dict[str, async_sessionmaker] = {}


def _get_engine(path: str) -> AsyncEngine:
    if path not in _engines:
        logger.info(f"opening database path={path!r}")
        _engines[path] = create_async_engine(
            f"sqlite+aiosqlite:///{path}",
            echo=False,
            connect_args={"check_same_thread": False},
        )
    return _engines[path]


def _get_session_factory(path: str) -> async_sessionmaker:
    if path not in _session_factories:
        _session_factories[path] = async_sessionmaker(
            _get_engine(path),
            class_=AsyncSession,
            expire_on_commit=False,
        )
    return _session_factories[path]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def init() -> None:
    path = _db_path()
    engine = _get_engine(path)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("PRAGMA journal_mode = WAL")
        await conn.exec_driver_sql("PRAGMA synchronous = NORMAL")
        await conn.exec_driver_sql("PRAGMA busy_timeout = 5000")
        await conn.exec_driver_sql("PRAGMA cache_size = -64000")
        await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
        await conn.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)")
        await conn.run_sync(SQLModel.metadata.create_all)
    logger.info("database initialized")


async def get_session() -> AsyncIterator[AsyncSession]:
    async with _get_session_factory(_db_path())() as session:
        try:
            yield session
        except Exception as e:
            logger.error(f"{type(e).__name__}: {e}")
            await session.rollback()
            raise


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise


async def close() -> None:
    path = _db_path()
    engine = _engines.pop(path, None)
    _session_factories.pop(path, None)
    if engine:
        await engine.dispose()
        logger.info(f"database closed path={path!r}")