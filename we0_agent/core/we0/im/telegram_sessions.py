from __future__ import annotations

import time
from pathlib import Path

import aiofiles
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.session import Session
from we0_agent.core.utils.lock import Lock
from we0_agent.core.we0.im.models import IMInboundMessage, IMRoute


class TelegramSessionDirectoryEntry(BaseModel):
    model_config = ConfigDict()

    conversation_key: str
    platform: str = "telegram"
    chat_id: str
    thread_id: str | None = None
    requester_id: str
    session_id: str
    project_dir: str
    title: str | None = None
    first_seen_at: float = 0.0
    last_seen_at: float = 0.0


class TelegramSessionDirectoryDocument(BaseModel):
    model_config = ConfigDict()

    entries: list[TelegramSessionDirectoryEntry] = Field(default_factory=list)


class TelegramSessionDirectoryView(BaseModel):
    model_config = ConfigDict()

    session_id: str
    project_dir: str
    title: str
    active: bool = False
    last_seen_at: float = 0.0


class TelegramSessionDirectoryStorage:
    @classmethod
    def path(cls) -> Path:
        return Path(Constants.PathConstants.we0_telegram_sessions_path)

    @classmethod
    async def read(cls) -> TelegramSessionDirectoryDocument:
        path = cls.path()
        if not path.is_file():
            return TelegramSessionDirectoryDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = await handle.read()
        if not raw.strip():
            return TelegramSessionDirectoryDocument()
        try:
            return TelegramSessionDirectoryDocument.model_validate_json(raw)
        except Exception:
            return TelegramSessionDirectoryDocument()

    @classmethod
    async def write(
            cls,
            document: TelegramSessionDirectoryDocument,
    ) -> TelegramSessionDirectoryDocument:
        path = cls.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

    @classmethod
    async def upsert(
            cls,
            entry: TelegramSessionDirectoryEntry,
    ) -> TelegramSessionDirectoryEntry:
        document = await cls.read()
        entries: list[TelegramSessionDirectoryEntry] = []
        replaced = False
        for existing in document.entries:
            same_bucket = (
                existing.conversation_key == entry.conversation_key
                and existing.requester_id == entry.requester_id
                and existing.session_id == entry.session_id
            )
            if same_bucket:
                entries.append(entry)
                replaced = True
            else:
                entries.append(existing)
        if not replaced:
            entries.append(entry)
        document.entries = sorted(
            entries,
            key=lambda item: (item.last_seen_at, item.first_seen_at, item.session_id),
            reverse=True,
        )
        await cls.write(document)
        return entry

    @classmethod
    async def list_entries(
            cls,
            *,
            conversation_key: str,
            requester_id: str,
    ) -> list[TelegramSessionDirectoryEntry]:
        document = await cls.read()
        filtered = [
            entry
            for entry in document.entries
            if entry.conversation_key == conversation_key and entry.requester_id == requester_id
        ]
        return sorted(
            filtered,
            key=lambda item: (item.last_seen_at, item.first_seen_at, item.session_id),
            reverse=True,
        )


class TelegramSessionDirectoryService:
    @classmethod
    async def remember_route(
            cls,
            *,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> TelegramSessionDirectoryEntry | None:
        if message.conversation.platform != "telegram":
            return None
        requester_id = str(message.sender_id or "").strip()
        if not requester_id:
            return None
        now = time.time()
        title = await cls._session_title(route.project_dir, route.session_id)
        existing = await cls._find_existing_entry(
            conversation_key=message.conversation.key(),
            requester_id=requester_id,
            session_id=route.session_id,
        )
        entry = TelegramSessionDirectoryEntry(
            conversation_key=message.conversation.key(),
            platform="telegram",
            chat_id=message.conversation.chat_id,
            thread_id=message.conversation.thread_id,
            requester_id=requester_id,
            session_id=route.session_id,
            project_dir=route.project_dir,
            title=title,
            first_seen_at=existing.first_seen_at if existing is not None else now,
            last_seen_at=now,
        )
        try:
            return await TelegramSessionDirectoryStorage.upsert(entry)
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to remember Telegram session directory chat_id={} requester_id={} session_id={}",
                message.conversation.chat_id,
                requester_id,
                route.session_id,
            )
            return None

    @classmethod
    async def list_views(
            cls,
            *,
            route: IMRoute,
            message: IMInboundMessage,
    ) -> list[TelegramSessionDirectoryView]:
        await cls.remember_route(route=route, message=message)
        try:
            entries = await TelegramSessionDirectoryStorage.list_entries(
                conversation_key=message.conversation.key(),
                requester_id=str(message.sender_id or "").strip(),
            )
        except Exception:
            logger.opt(exception=True).debug(
                "Failed to list Telegram session directory chat_id={} requester_id={}",
                message.conversation.chat_id,
                message.sender_id,
            )
            entries = []
        if not entries:
            return [TelegramSessionDirectoryView(
                session_id=route.session_id,
                project_dir=route.project_dir,
                title=(await cls._session_title(route.project_dir, route.session_id)) or route.session_id,
                active=True,
                last_seen_at=time.time(),
            )]
        current_session_id = route.session_id
        views = [
            await cls._view_from_entry(entry, active=(entry.session_id == current_session_id))
            for entry in entries
        ]
        return sorted(
            views,
            key=lambda item: (item.active, item.last_seen_at, item.session_id),
            reverse=True,
        )

    @classmethod
    async def _find_existing_entry(
            cls,
            *,
            conversation_key: str,
            requester_id: str,
            session_id: str,
    ) -> TelegramSessionDirectoryEntry | None:
        for entry in await TelegramSessionDirectoryStorage.list_entries(
            conversation_key=conversation_key,
            requester_id=requester_id,
        ):
            if entry.session_id == session_id:
                return entry
        return None

    @classmethod
    async def _view_from_entry(
            cls,
            entry: TelegramSessionDirectoryEntry,
            *,
            active: bool,
    ) -> TelegramSessionDirectoryView:
        title = await cls._session_title(entry.project_dir, entry.session_id)
        return TelegramSessionDirectoryView(
            session_id=entry.session_id,
            project_dir=entry.project_dir,
            title=title or entry.title or entry.session_id,
            active=active,
            last_seen_at=entry.last_seen_at,
        )

    @staticmethod
    async def _session_title(project_dir: str, session_id: str) -> str | None:
        async def _run() -> str | None:
            row = await Session.get(session_id)
            if row is None:
                return None
            title = str(row.title or "").strip()
            return title or None

        try:
            return await Instance.provide(project_dir, _run, init=instance_bootstrap)
        except Exception:
            return None
