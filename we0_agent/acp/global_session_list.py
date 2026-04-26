from __future__ import annotations

from pathlib import Path

import aiosqlite
from acp.schema import SessionInfo
from loguru import logger

from we0_agent.acp.helpers import iso_from_millis
from we0_agent.common.constants.constants import Constants
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver


def _runtime_db_paths() -> list[Path]:
    return list(ProjectPathResolver.runtime_db_paths(Constants.PathConstants.we0_dir))


async def list_all_sessions_global() -> list[SessionInfo]:
    db_paths = _runtime_db_paths()
    if not db_paths:
        return []

    best: dict[str, tuple[int, SessionInfo]] = {}

    for db_path in db_paths:
        try:
            async with aiosqlite.connect(db_path.as_posix()) as conn:
                conn.row_factory = aiosqlite.Row
                async with conn.execute(
                        """
                        SELECT id, directory, name, title, time_updated
                        FROM session
                        WHERE time_archived IS NULL
                        """,
                ) as cursor:
                    async for row in cursor:
                        sid = row["id"]
                        cwd = row["directory"]
                        name = row["name"]
                        title = row["title"]
                        tu = row["time_updated"]
                        millis = int(tu) if tu is not None else 0
                        info = SessionInfo(
                            session_id=sid,
                            cwd=cwd,
                            title=name or title or None,
                            updated_at=iso_from_millis(tu),
                        )
                        prev = best.get(sid)
                        if prev is None or millis > prev[0]:
                            best[sid] = (millis, info)
        except Exception:
            logger.exception("failed to list sessions from db path={}", db_path)

    return [pair[1] for pair in sorted(best.values(), key=lambda x: x[0], reverse=True)]


async def delete_session_global(session_id: str) -> bool:
    db_paths = _runtime_db_paths()
    if not db_paths:
        return False

    for db_path in db_paths:
        try:
            async with aiosqlite.connect(db_path.as_posix()) as conn:
                cursor = await conn.execute(
                    "SELECT id FROM session WHERE id = ?", (session_id,)
                )
                row = await cursor.fetchone()
                if row is None:
                    continue
                await conn.execute("DELETE FROM part WHERE session_id = ?", (session_id,))
                await conn.execute("DELETE FROM message WHERE session_id = ?", (session_id,))
                await conn.execute("DELETE FROM session WHERE id = ?", (session_id,))
                await conn.commit()
                logger.info("deleted session {} from {}", session_id, db_path.name)
                return True
        except Exception:
            logger.exception("failed to delete session {} from {}", session_id, db_path)

    return False
