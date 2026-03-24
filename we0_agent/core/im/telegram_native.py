from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Sequence

from pydantic import BaseModel

from we0_agent.common.constants.constants import Constants
from we0_agent.core.im.models import IMInboundMessage
from we0_agent.core.path_resolver.project_paths import ProjectPathResolver
from we0_agent.core.utils.lock import Lock


class TelegramStickerRecord(BaseModel):
    """Minimal local index entry for one reusable Telegram sticker."""

    file_id: str
    emoji: str = ""
    set_name: str | None = None
    is_animated: bool = False
    is_video: bool = False
    first_seen_at: float
    last_seen_at: float
    seen_count: int = 1


@dataclass(slots=True)
class TelegramNativePlan:
    """Telegram-native delivery hints for one assistant reply."""

    chat_action: str | None = None
    reaction_emoji: str | None = None
    sticker_file_id: str | None = None

    def metadata(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.chat_action:
            payload["telegram_chat_action"] = self.chat_action
        if self.reaction_emoji:
            payload["telegram_reaction"] = self.reaction_emoji
        if self.sticker_file_id:
            payload["telegram_sticker_file_id"] = self.sticker_file_id
        return payload


class TelegramStickerStore:
    """Persistent sticker cache under ``~/.we0claw/im/telegram``."""

    _ROOT: ClassVar[Path | None] = None
    _PATH: ClassVar[Path | None] = None

    @classmethod
    async def remember_raw_update(cls, raw_update: dict[str, Any] | None) -> None:
        if not isinstance(raw_update, dict):
            return
        message = raw_update.get("message")
        if not isinstance(message, dict):
            return
        sticker = message.get("sticker")
        if not isinstance(sticker, dict):
            return

        file_id = str(sticker.get("file_id") or "").strip()
        if not file_id:
            return

        record = TelegramStickerRecord(
            file_id=file_id,
            emoji=str(sticker.get("emoji") or "").strip(),
            set_name=str(sticker.get("set_name") or "").strip() or None,
            is_animated=bool(sticker.get("is_animated")),
            is_video=bool(sticker.get("is_video")),
            first_seen_at=time.time(),
            last_seen_at=time.time(),
        )
        await cls._upsert(record)

    @classmethod
    async def find_first(cls, emojis: Sequence[str]) -> TelegramStickerRecord | None:
        wanted = [emoji.strip() for emoji in emojis if emoji and emoji.strip()]
        if not wanted:
            return None

        items = await cls._list()
        for emoji in wanted:
            for item in items:
                if item.emoji == emoji:
                    return item
        return None

    @classmethod
    async def find_all(
            cls,
            emojis: Sequence[str],
            *,
            limit: int | None = None,
    ) -> list[TelegramStickerRecord]:
        wanted = {emoji.strip() for emoji in emojis if emoji and emoji.strip()}
        if not wanted:
            return []

        items = [item for item in await cls._list() if item.emoji in wanted]
        if limit is None or limit <= 0:
            return items
        return items[:limit]

    @classmethod
    async def _list(cls) -> list[TelegramStickerRecord]:
        raw = await cls._read()
        items: list[TelegramStickerRecord] = []
        for value in raw.values():
            try:
                items.append(TelegramStickerRecord.model_validate(value))
            except Exception:
                continue
        items.sort(key=lambda item: (item.last_seen_at, item.seen_count), reverse=True)
        return items

    @classmethod
    async def _upsert(cls, record: TelegramStickerRecord) -> None:
        path = cls._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            raw = await asyncio.to_thread(cls._read_sync, path)
            current = raw.get(record.file_id)
            if isinstance(current, dict):
                record.first_seen_at = float(current.get("first_seen_at") or record.first_seen_at)
                record.seen_count = int(current.get("seen_count") or 0) + 1
            raw[record.file_id] = record.model_dump(mode="json")
            await asyncio.to_thread(cls._write_sync, path, raw)

    @classmethod
    async def _read(cls) -> dict[str, dict[str, Any]]:
        path = cls._path()
        async with await Lock.read(path.as_posix()):
            return await asyncio.to_thread(cls._read_sync, path)

    @classmethod
    def _read_sync(cls, path: Path) -> dict[str, dict[str, Any]]:
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        return payload if isinstance(payload, dict) else {}

    @classmethod
    def _write_sync(cls, path: Path, payload: dict[str, dict[str, Any]]) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def _path(cls) -> Path:
        if cls._PATH is not None:
            return cls._PATH
        return cls._root() / "stickers.json"

    @classmethod
    def _root(cls) -> Path:
        if cls._ROOT is not None:
            return cls._ROOT
        return ProjectPathResolver.telegram_dir(Constants.PathConstants.We0clawDir)


class TelegramNativeExperience:
    """Small Telegram-specific behavior layer for a more human IM presence."""

    _LAUGH_TOKENS: ClassVar[tuple[str, ...]] = ("haha", "lol", "lmao", "哈哈", "hhh", "😂", "🤣")
    _THANKS_TOKENS: ClassVar[tuple[str, ...]] = ("thanks", "thank", "谢谢", "多谢", "辛苦", "感恩")
    _HYPE_TOKENS: ClassVar[tuple[str, ...]] = ("great", "nice", "厉害", "太棒", "牛", "awesome", "wow", "omg")
    _COMFORT_TOKENS: ClassVar[tuple[str, ...]] = ("抱抱", "难过", "sad", "哭", "委屈", "心疼", "😭")
    _ACK_REPLIES: ClassVar[tuple[str, ...]] = (
        "ok",
        "okay",
        "sure",
        "done",
        "好的",
        "好的呀",
        "行",
        "收到",
        "没问题",
        "我来",
        "我会",
    )

    async def observe_inbound(self, inbound: IMInboundMessage) -> None:
        await TelegramStickerStore.remember_raw_update(inbound.metadata.get("raw_update"))

    async def plan_reply(
            self,
            *,
            inbound: IMInboundMessage,
            response_text: str,
    ) -> TelegramNativePlan:
        text = (response_text or "").strip()
        if not text:
            return TelegramNativePlan()

        if inbound.metadata.get("telegram_command_name"):
            return TelegramNativePlan(chat_action="typing")

        reaction = self._select_reaction(inbound=inbound, response_text=text)
        sticker_file_id = None
        if self._should_send_sticker(inbound=inbound, response_text=text, reaction=reaction):
            sticker = await TelegramStickerStore.find_first(self._sticker_emojis(reaction))
            sticker_file_id = sticker.file_id if sticker is not None else None

        return TelegramNativePlan(
            chat_action="typing",
            reaction_emoji=reaction,
            sticker_file_id=sticker_file_id,
        )

    def _select_reaction(
            self,
            *,
            inbound: IMInboundMessage,
            response_text: str,
    ) -> str | None:
        source_text = " ".join(filter(None, [
            inbound.text,
            str(inbound.metadata.get("telegram_sticker_emoji") or ""),
            response_text,
        ]))

        if self._contains_any(source_text, self._LAUGH_TOKENS):
            return "😂"
        if self._contains_any(source_text, self._THANKS_TOKENS):
            return "❤️"
        if self._contains_any(source_text, self._COMFORT_TOKENS):
            return "🫂"
        if self._contains_any(source_text, self._HYPE_TOKENS):
            return "🎉"
        if self._starts_with_reply(response_text, self._ACK_REPLIES):
            return "👌"
        return None

    def _should_send_sticker(
            self,
            *,
            inbound: IMInboundMessage,
            response_text: str,
            reaction: str | None,
    ) -> bool:
        if not reaction:
            return False
        if inbound.message_id is None:
            return False
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        if chat_type in {"group", "supergroup"}:
            return False
        if len(response_text) > 40:
            return False
        return reaction in {"😂", "❤️", "🫂", "🎉"}

    @staticmethod
    def _sticker_emojis(reaction: str | None) -> tuple[str, ...]:
        if reaction == "😂":
            return "😂", "🤣"
        if reaction == "❤️":
            return "❤️", "🥰", "😘"
        if reaction == "🫂":
            return "🫂", "😭", "🥺"
        if reaction == "🎉":
            return "🎉", "✨", "🥳"
        return (reaction,) if reaction else ()

    @staticmethod
    def _contains_any(text: str, tokens: Sequence[str]) -> bool:
        lowered = text.lower()
        return any(token.lower() in lowered for token in tokens)

    @staticmethod
    def _starts_with_reply(text: str, prefixes: Sequence[str]) -> bool:
        lowered = text.strip().lower()
        return any(lowered.startswith(prefix.lower()) for prefix in prefixes)
