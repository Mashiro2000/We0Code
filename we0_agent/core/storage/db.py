"""
Database management with SQLModel + aiosqlite.

Per-Instance database path, lazy initialization, WAL mode.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator, Callable, Dict

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.project.instance import Instance


# ---------------------------------------------------------------------------
# DB path
# ---------------------------------------------------------------------------

def _db_path() -> str:
    data_path = ProjectPathResolver.current(Constants.PathConstants.We0clawDir).runtime_db_path
    data_path.parent.mkdir(parents=True, exist_ok=True)
    return data_path.as_posix()


# ---------------------------------------------------------------------------
# Per-Instance engine & session factory (lazy)
# ---------------------------------------------------------------------------

_engines: Dict[str, AsyncEngine] = {}
_session_factories: Dict[str, async_sessionmaker] = {}
_init_locks: Dict[str, asyncio.Lock] = {}
_initialized_paths: set[str] = set()
_close_registration: list[Callable[[], None] | None] = [None]


class StorageSchemaMaintainer:
    """Small, targeted schema self-healing for local development databases."""

    _SESSION_COLUMN_DEFS: Dict[str, str] = {
        "is_incognito": "INTEGER NOT NULL DEFAULT 0",
    }

    @classmethod
    async def ensure(cls, conn) -> None:
        await cls._ensure_columns(
            conn,
            table_name="session",
            expected_columns=cls._SESSION_COLUMN_DEFS,
        )

    @classmethod
    async def _ensure_columns(
            cls,
            conn,
            *,
            table_name: str,
            expected_columns: Dict[str, str],
    ) -> None:
        existing_columns = await cls._column_names(conn, table_name)
        if not existing_columns:
            return

        for column_name, column_ddl in expected_columns.items():
            if column_name in existing_columns:
                continue
            await conn.exec_driver_sql(
                f'ALTER TABLE "{table_name}" ADD COLUMN "{column_name}" {column_ddl}'
            )
            logger.info(
                "database schema self-healed table={} added_column={}",
                table_name,
                column_name,
            )

    @staticmethod
    async def _column_names(conn, table_name: str) -> set[str]:
        result = await conn.exec_driver_sql(f'PRAGMA table_info("{table_name}")')
        return {
            str(row[1]).strip()
            for row in result.fetchall()
            if len(row) > 1 and str(row[1]).strip()
        }


async def _dispose_registered_db(_state: None) -> None:
    await close()


def _register_instance_close_hook() -> None:
    try:
        Instance.directory()
    except LookupError:
        return

    if _close_registration[0] is None:
        _close_registration[0] = Instance.state(
            init=lambda: None,
            dispose=_dispose_registered_db,
        )
    _close_registration[0]()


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
    _register_instance_close_hook()
    path = _db_path()
    lock = _init_locks.setdefault(path, asyncio.Lock())
    async with lock:
        if path in _initialized_paths:
            return
        engine = _get_engine(path)
        async with engine.begin() as conn:
            await conn.exec_driver_sql("PRAGMA journal_mode = WAL")
            await conn.exec_driver_sql("PRAGMA synchronous = NORMAL")
            await conn.exec_driver_sql("PRAGMA busy_timeout = 5000")
            await conn.exec_driver_sql("PRAGMA cache_size = -64000")
            await conn.exec_driver_sql("PRAGMA foreign_keys = ON")
            await conn.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)")
            await conn.run_sync(SQLModel.metadata.create_all)
            await StorageSchemaMaintainer.ensure(conn)
        _initialized_paths.add(path)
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
    _initialized_paths.discard(path)
    _init_locks.pop(path, None)
    if engine:
        await engine.dispose()
        logger.info(f"database closed path={path!r}")
