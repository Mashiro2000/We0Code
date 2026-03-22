"""Reflection marker storage for heartbeat diary completion tracking."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import aiofiles

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class ReflectionStorage:
    """Persist the last reflection date marker under ``~/.we0claw``."""

    @classmethod
    def marker_path(cls) -> Path:
        return Path(Constants.PathConstants.AlmaConfigPath) / ".last-reflection-date"

    @classmethod
    def today(cls) -> date:
        return date.today()

    @classmethod
    async def read_marked_date(cls) -> str | None:
        path = cls.marker_path()
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                value = (await handle.read()).strip()
        return value or None

    @classmethod
    async def is_marked(cls, target_date: str) -> bool:
        return (await cls.read_marked_date()) == target_date

    @classmethod
    async def mark_done(cls, target_date: date | None = None) -> str:
        marked = (target_date or cls.today()).isoformat()
        path = cls.marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(marked)
        return marked

    @classmethod
    async def mark_done_if_today(cls, note_date: date) -> bool:
        if note_date != cls.today():
            return False
        await cls.mark_done(note_date)
        return True
