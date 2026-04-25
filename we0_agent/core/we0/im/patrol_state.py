from __future__ import annotations

import json
from pathlib import Path

import aiofiles
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.utils.lock import Lock


class TelegramGroupPatrolRecord(BaseModel):
    model_config = ConfigDict()

    chat_id: str
    session_id: str
    project_dir: str
    platform: str = "telegram"
    recent_messages: list[dict[str, object]] = Field(default_factory=list)
    last_thread_id: str | None = None
    skipped_count: int = 0
    last_message_at: float = 0.0
    last_bot_reply_at: float = 0.0
    updated_at: float = 0.0


class TelegramGroupPatrolDocument(BaseModel):
    model_config = ConfigDict()

    records: list[TelegramGroupPatrolRecord] = Field(default_factory=list)


class TelegramGroupPatrolStateStorage:
    @classmethod
    def path(cls) -> Path:
        return Path(Constants.PathConstants.we0_telegram_path) / "group-patrol.json"

    @classmethod
    async def read(cls) -> TelegramGroupPatrolDocument:
        path = cls.path()
        if not path.is_file():
            return TelegramGroupPatrolDocument()
        async with await Lock.read(path.as_posix()):
            async with aiofiles.open(path, "r", encoding="utf-8") as handle:
                raw = await handle.read()
        if not raw.strip():
            return TelegramGroupPatrolDocument()
        try:
            return TelegramGroupPatrolDocument.model_validate_json(raw)
        except Exception:
            return TelegramGroupPatrolDocument()

    @classmethod
    async def write(cls, document: TelegramGroupPatrolDocument) -> TelegramGroupPatrolDocument:
        path = cls.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = document.model_dump_json(indent=2, exclude_none=True)
        async with await Lock.write(path.as_posix()):
            async with aiofiles.open(path, "w", encoding="utf-8") as handle:
                await handle.write(payload + "\n")
        return document

    @classmethod
    async def upsert(cls, record: TelegramGroupPatrolRecord) -> TelegramGroupPatrolRecord:
        document = await cls.read()
        records: list[TelegramGroupPatrolRecord] = []
        replaced = False
        for existing in document.records:
            if existing.chat_id == record.chat_id and existing.session_id == record.session_id:
                records.append(record)
                replaced = True
            else:
                records.append(existing)
        if not replaced:
            records.append(record)
        document.records = sorted(records, key=lambda item: (item.updated_at, item.chat_id), reverse=True)
        await cls.write(document)
        return record

    @classmethod
    async def list_records(cls) -> list[TelegramGroupPatrolRecord]:
        return (await cls.read()).records

    @classmethod
    async def latest_thread_id(cls, chat_id: str) -> str | None:
        target_chat_id = str(chat_id).strip()
        if not target_chat_id:
            return None

        best_record: TelegramGroupPatrolRecord | None = None
        for record in await cls.list_records():
            if record.chat_id != target_chat_id:
                continue
            if not str(record.last_thread_id or "").strip():
                continue
            if best_record is None or record.updated_at > best_record.updated_at:
                best_record = record
        if best_record is None:
            return None
        thread_id = str(best_record.last_thread_id or "").strip()
        return thread_id or None
