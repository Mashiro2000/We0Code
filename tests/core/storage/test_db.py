from __future__ import annotations

import sqlite3

import pytest

from we0_agent.core.project.instance import Instance
from we0_agent.core.storage import db as db_module


@pytest.mark.asyncio
async def test_init_self_heals_legacy_session_table_with_missing_is_incognito(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE session (
                id TEXT PRIMARY KEY,
                project_id TEXT,
                parent_id TEXT,
                slug TEXT NOT NULL,
                directory TEXT NOT NULL,
                title TEXT NOT NULL,
                version TEXT NOT NULL,
                share_url TEXT,
                summary_additions INTEGER,
                summary_deletions INTEGER,
                summary_files INTEGER,
                summary_diffs TEXT,
                revert TEXT,
                permission TEXT,
                time_created INTEGER,
                time_updated INTEGER,
                time_compacting INTEGER,
                time_archived INTEGER
            );
            """
        )
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(db_module, "_db_path", lambda: str(db_path))

    await db_module.init()
    try:
        check = sqlite3.connect(db_path)
        try:
            columns = {
                str(row[1])
                for row in check.execute('PRAGMA table_info("session")').fetchall()
            }
        finally:
            check.close()
    finally:
        await db_module.close()

    assert "is_incognito" in columns


@pytest.mark.asyncio
async def test_init_registers_instance_dispose_hook_and_closes_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    db_path = tmp_path / "instance.db"
    monkeypatch.setattr(db_module, "_db_path", lambda: str(db_path))

    async def _run() -> None:
        await db_module.init()
        assert str(db_path) in db_module._engines

    await Instance.provide(tmp_path.as_posix(), _run)
    await Instance.dispose_all()

    assert str(db_path) not in db_module._engines
