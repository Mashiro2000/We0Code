"""Canonical file-based memory storage for MEMORY.md and daily notes."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import aiofiles

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.storage.reflection_storage import ReflectionStorage
from we0_agent.core.utils.lock import Lock


class FileMemoryStorage:
    """Read/write helpers for We0's file-based memory layer."""

    _EMPTY_LONG_TERM_PREFIXES = (
        "# MEMORY.md",
        "# Long-term Memory",
    )

    @classmethod
    def long_term_path(cls) -> Path:
        return Path(Constants.PathConstants.we0_memory_path)

    @classmethod
    def notes_dir(cls) -> Path:
        return Path(Constants.PathConstants.we0_daily_memory_path)

    @classmethod
    def legacy_notes_dir(cls) -> Path:
        return Path(Constants.PathConstants.we0_config_path) / "diary"

    @classmethod
    def note_path(cls, note_date: date) -> Path:
        return cls.notes_dir() / f"{note_date.isoformat()}.md"

    @classmethod
    def legacy_note_path(cls, note_date: date) -> Path:
        return cls.legacy_notes_dir() / f"{note_date.isoformat()}.md"

    @classmethod
    def note_paths(
            cls,
            note_date: date,
            *,
            notes_dir: Path | None = None,
    ) -> tuple[Path, ...]:
        primary = (notes_dir / f"{note_date.isoformat()}.md") if notes_dir is not None else cls.note_path(note_date)
        return (primary, cls.legacy_note_path(note_date))

    @classmethod
    def has_note(cls, note_date: date, *, notes_dir: Path | None = None) -> bool:
        return any(path.is_file() for path in cls.note_paths(note_date, notes_dir=notes_dir))

    @classmethod
    async def read_long_term(cls) -> Optional[str]:
        return await cls._read_text(cls.long_term_path())

    @classmethod
    async def write_long_term(cls, content: str) -> str:
        return await cls._write_text(cls.long_term_path(), content)

    @classmethod
    async def read_note(cls, note_date: date) -> Optional[str]:
        for path in cls.note_paths(note_date):
            text = await cls._read_text(path)
            if text:
                return text
        return None

    @classmethod
    def read_note_sync(cls, note_date: date) -> Optional[str]:
        for path in cls.note_paths(note_date):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if text:
                return text
        return None

    @classmethod
    async def write_note(cls, note_date: date, content: str) -> str:
        written = await cls._write_text(cls.note_path(note_date), content)
        await ReflectionStorage.mark_done(note_date)
        return written

    @classmethod
    async def append_note(cls, note_date: date, content: str) -> str:
        path = cls.note_path(note_date)
        existing = await cls._read_text(path)
        combined = content.strip() if not existing else f"{existing.rstrip()}\n{content.strip()}"
        written = await cls._write_text(path, combined)
        await ReflectionStorage.mark_done(note_date)
        return written

    @classmethod
    async def context_sections(cls, *, today: Optional[date] = None) -> list[str]:
        return await cls.context_sections_filtered(
            today=today,
            include_long_term=True,
            include_recent_notes=True,
        )

    @classmethod
    async def context_sections_filtered(
            cls,
            *,
            today: Optional[date] = None,
            include_long_term: bool,
            include_recent_notes: bool,
    ) -> list[str]:
        current = today or date.today()
        sections: list[str] = []

        if include_long_term:
            long_term = await cls.read_long_term()
            if isinstance(long_term, str) and cls._is_meaningful_long_term(long_term):
                sections.append(
                    f"## Long-term Memory ({cls.long_term_path()})\n{long_term.strip()}"
                )

        if include_recent_notes:
            for label, note_date in (
                    ("Today", current),
                    ("Yesterday", current - timedelta(days=1)),
            ):
                note = await cls.read_note(note_date)
                if note:
                    sections.append(f"## {label}'s Notes ({note_date.isoformat()})\n{note.strip()}")

        return sections

    @classmethod
    def _is_meaningful_long_term(cls, raw: Optional[str]) -> bool:
        text = (raw or "").strip()
        if not text:
            return False
        if not any(text.startswith(prefix) for prefix in cls._EMPTY_LONG_TERM_PREFIXES):
            return True
        return len(text.splitlines()) > 4

    @staticmethod
    async def _read_text(path: Path) -> Optional[str]:
        if not path.is_file():
            return None
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                text = (await handle.read()).strip()
        return text or None

    @staticmethod
    async def _write_text(path: Path, content: str) -> str:
        normalized = content.rstrip() + "\n"
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(normalized)
        return normalized
