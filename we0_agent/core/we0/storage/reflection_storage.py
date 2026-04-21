"""Reflection marker storage for heartbeat diary completion tracking."""
from __future__ import annotations

import json
from datetime import date
from datetime import datetime, timezone
from typing import Literal
from pathlib import Path

import aiofiles
from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class ReflectionStatusEntry(BaseModel):
    target_date: str
    status: Literal["pending", "done"] = "pending"
    reason: Literal["daily", "catchup", "manual"] | None = None
    prompted_at: str | None = None
    prompted_day: str | None = None
    completed_at: str | None = None
    diary_written: bool = False
    memory_updated: bool = False
    memory_reviewed: bool = False
    emotion_updated: bool = False
    soul_updated: bool = False
    skill_updated: bool = False
    soul_reviewed: bool = False
    skill_reviewed: bool = False
    emotion_follow_up_prompted_day: str | None = None
    memory_follow_up_prompted_day: str | None = None
    soul_follow_up_prompted_day: str | None = None
    skill_follow_up_prompted_day: str | None = None


class ReflectionStatusDocument(BaseModel):
    entries: dict[str, ReflectionStatusEntry] = Field(default_factory=dict)


class ReflectionStorage:
    """Persist the last reflection date marker under ``~/.we0claw``."""

    @classmethod
    def marker_path(cls) -> Path:
        return Path(Constants.PathConstants.We0ConfigPath) / ".last-reflection-date"

    @classmethod
    def status_path(cls) -> Path:
        return cls.marker_path().parent / ".reflection-status.json"

    @classmethod
    def today(cls) -> date:
        return date.today()

    @classmethod
    def read_status_sync(cls) -> ReflectionStatusDocument:
        path = cls.status_path()
        if not path.is_file():
            return ReflectionStatusDocument()
        try:
            raw = path.read_text(encoding="utf-8").strip()
        except OSError:
            return ReflectionStatusDocument()
        if not raw:
            return ReflectionStatusDocument()
        try:
            return ReflectionStatusDocument.model_validate_json(raw)
        except Exception:
            return ReflectionStatusDocument()

    @classmethod
    def write_status_sync(cls, document: ReflectionStatusDocument) -> ReflectionStatusDocument:
        path = cls.status_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        path.write_text(payload + "\n", encoding="utf-8")
        return document

    @classmethod
    async def read_status(cls) -> ReflectionStatusDocument:
        path = cls.status_path()
        if not path.is_file():
            return ReflectionStatusDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = (await handle.read()).strip()
        if not raw:
            return ReflectionStatusDocument()
        try:
            return ReflectionStatusDocument.model_validate_json(raw)
        except Exception:
            return ReflectionStatusDocument()

    @classmethod
    async def write_status(cls, document: ReflectionStatusDocument) -> ReflectionStatusDocument:
        path = cls.status_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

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
    def is_done_sync(cls, target_date: date | str) -> bool:
        normalized = cls._normalize_date(target_date)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.status == "done"

    @classmethod
    def was_prompted_today_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> bool:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.status == "pending" and entry.prompted_day == prompt_day

    @classmethod
    def current_target_date_for_day_sync(cls, current_day: date | str) -> str | None:
        prompt_day = cls._normalize_date(current_day)
        candidates = [
            entry
            for entry in cls.read_status_sync().entries.values()
            if entry.prompted_day == prompt_day and entry.status in {"pending", "done"}
        ]
        if len(candidates) != 1:
            return None
        return candidates[0].target_date

    @classmethod
    def was_emotion_follow_up_prompted_today_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> bool:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.emotion_follow_up_prompted_day == prompt_day

    @classmethod
    def was_memory_follow_up_prompted_today_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> bool:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.memory_follow_up_prompted_day == prompt_day

    @classmethod
    def was_soul_follow_up_prompted_today_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> bool:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.soul_follow_up_prompted_day == prompt_day

    @classmethod
    def was_skill_follow_up_prompted_today_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> bool:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        entry = cls.read_status_sync().entries.get(normalized)
        return entry is not None and entry.skill_follow_up_prompted_day == prompt_day

    @classmethod
    async def mark_prompted(
            cls,
            target_date: date | str,
            *,
            reason: Literal["daily", "catchup", "manual"],
            current_dt: datetime | None = None,
    ) -> ReflectionStatusEntry:
        return cls.mark_prompted_sync(target_date, reason=reason, current_dt=current_dt)

    @classmethod
    def mark_prompted_sync(
            cls,
            target_date: date | str,
            *,
            reason: Literal["daily", "catchup", "manual"],
            current_dt: datetime | None = None,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        now = current_dt or datetime.now(timezone.utc)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.status = "pending"
        entry.reason = reason
        entry.prompted_at = now.isoformat()
        entry.prompted_day = now.date().isoformat()
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_artifacts_sync(
            cls,
            target_date: date | str,
            *,
            diary_written: bool = False,
            memory_updated: bool = False,
            memory_reviewed: bool = False,
            emotion_updated: bool = False,
            soul_updated: bool = False,
            skill_updated: bool = False,
            soul_reviewed: bool = False,
            skill_reviewed: bool = False,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.diary_written = entry.diary_written or diary_written
        entry.memory_updated = entry.memory_updated or memory_updated
        entry.memory_reviewed = entry.memory_reviewed or memory_reviewed
        entry.emotion_updated = entry.emotion_updated or emotion_updated
        entry.soul_updated = entry.soul_updated or soul_updated
        entry.skill_updated = entry.skill_updated or skill_updated
        entry.soul_reviewed = entry.soul_reviewed or soul_reviewed
        entry.skill_reviewed = entry.skill_reviewed or skill_reviewed
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_memory_reviewed_sync(
            cls,
            target_date: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.memory_reviewed = True
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_soul_reviewed_sync(
            cls,
            target_date: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.soul_reviewed = True
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_skill_reviewed_sync(
            cls,
            target_date: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.skill_reviewed = True
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_emotion_follow_up_prompted_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.emotion_follow_up_prompted_day = prompt_day
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_memory_follow_up_prompted_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.memory_follow_up_prompted_day = prompt_day
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_soul_follow_up_prompted_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.soul_follow_up_prompted_day = prompt_day
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    def mark_skill_follow_up_prompted_sync(
            cls,
            target_date: date | str,
            *,
            current_day: date | str,
    ) -> ReflectionStatusEntry:
        normalized = cls._normalize_date(target_date)
        prompt_day = cls._normalize_date(current_day)
        document = cls.read_status_sync()
        entry = document.entries.get(normalized) or ReflectionStatusEntry(target_date=normalized)
        entry.skill_follow_up_prompted_day = prompt_day
        document.entries[normalized] = entry
        cls.write_status_sync(document)
        return entry

    @classmethod
    async def mark_done(cls, target_date: date | str | None = None) -> str:
        marked = cls._normalize_date(target_date or cls.today())
        document = await cls.read_status()
        entry = document.entries.get(marked) or ReflectionStatusEntry(target_date=marked)
        entry.status = "done"
        entry.diary_written = True
        entry.completed_at = datetime.now(timezone.utc).isoformat()
        document.entries[marked] = entry
        await cls.write_status(document)

        if marked == cls.today().isoformat():
            path = cls.marker_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            current_marked = await cls.read_marked_date()
            latest_marked = marked if current_marked is None or marked > current_marked else current_marked
            async with await Lock.write(path.as_posix()):
                async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                    await handle.write(latest_marked)
        return marked

    @classmethod
    async def mark_done_if_today(cls, note_date: date) -> bool:
        await cls.mark_done(note_date)
        return note_date == cls.today()

    @staticmethod
    def _normalize_date(target_date: date | str) -> str:
        if isinstance(target_date, date):
            return target_date.isoformat()
        return str(target_date).strip()
