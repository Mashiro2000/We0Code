from __future__ import annotations

import asyncio
import json
import random
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Sequence

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.we0.im.attachment_semantics import TelegramAttachmentSemantics
from we0_agent.common.constants.constants import Constants
from we0_agent.core.provider.model_provider import model_card_manager  # compatibility alias for tests
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.models import IMAttachment, IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.we0.storage.telegram_group_settings_storage import TelegramGroupSettingsStorage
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


class TelegramRecentGroupImage(BaseModel):
    attachment: IMAttachment
    recorded_at: float
    message_id: str | None = None


class TelegramPassiveReactionHistoryMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender_name: str = Field(alias="from")
    text: str = ""
    is_bot: bool = Field(default=False, alias="isBot")

    def render(self) -> str:
        speaker = "We0" if self.is_bot else self.sender_name
        return f"[{speaker}]: {self.text}"


class TelegramReactionUpdateEvent(BaseModel):
    chat_id: str
    message_id: str
    emoji: str | None = None
    actor_name: str | None = None
    event_at: float | None = None

    @classmethod
    def from_inbound(cls, inbound: IMInboundMessage) -> "TelegramReactionUpdateEvent | None":
        if inbound.metadata.get("telegram_update_type") != "message_reaction":
            return None
        message_id = str(inbound.message_id or "").strip()
        chat_id = str(inbound.conversation.chat_id or "").strip()
        if not message_id or not chat_id:
            return None
        event_at = inbound.metadata.get("telegram_reaction_date")
        normalized_event_at = float(event_at) if isinstance(event_at, (int, float)) else None
        return cls(
            chat_id=chat_id,
            message_id=message_id,
            emoji=str(inbound.metadata.get("telegram_reaction_emoji") or "").strip() or None,
            actor_name=str(inbound.metadata.get("telegram_reaction_actor_name") or "").strip() or None,
            event_at=normalized_event_at,
        )


@dataclass(slots=True)
class TelegramNativePlan:
    """Telegram-native delivery hints for one assistant reply."""

    chat_action: str | None = None
    reaction_emoji: str | None = None
    sticker_file_id: str | None = None
    emoji_reply_text: str | None = None
    sticker_only: bool = False
    reaction_only: bool = False

    def metadata(self) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if self.chat_action:
            payload["telegram_chat_action"] = self.chat_action
        if self.reaction_emoji:
            payload["telegram_reaction"] = self.reaction_emoji
        if self.sticker_file_id:
            payload["telegram_sticker_file_id"] = self.sticker_file_id
        return payload

    def delivery_text(self, text: str) -> str:
        if self.sticker_only or self.reaction_only:
            return ""
        if self.emoji_reply_text:
            return self.emoji_reply_text
        return text

    def visible_reply(self, text: str, *, attachment_count: int = 0) -> str:
        if text:
            return text
        if self.sticker_file_id:
            if self.reaction_emoji:
                return f"[sticker {self.reaction_emoji}]"
            return "[sticker]"
        if self.reaction_only and self.reaction_emoji:
            return f"[reaction {self.reaction_emoji}]"
        if attachment_count > 0:
            return f"[{attachment_count} attachment(s)]"
        return ""


class TelegramStickerStore:
    """Persistent sticker cache under We0's IM namespace."""

    _ROOT: ClassVar[Path | None] = None
    _PATH: ClassVar[Path | None] = None
    _SET_INDEX_PATH: ClassVar[Path | None] = None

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
    async def auto_index_set_from_settings(cls, set_name: str) -> int:
        normalized_set_name = str(set_name or "").strip()
        if not normalized_set_name:
            return 0
        if await cls._is_set_indexed(normalized_set_name):
            return 0

        # Real import cycle: telegram_actions already imports TelegramStickerStore.
        from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl

        payload = await TelegramNativeControl.get_sticker_set_from_settings(set_name=normalized_set_name)
        if not isinstance(payload, dict):
            return 0
        raw_stickers = payload.get("stickers")
        if not isinstance(raw_stickers, list):
            return 0

        now = time.time()
        records: list[TelegramStickerRecord] = []
        for item in raw_stickers:
            if not isinstance(item, dict):
                continue
            file_id = str(item.get("file_id") or "").strip()
            if not file_id:
                continue
            records.append(TelegramStickerRecord(
                file_id=file_id,
                emoji=str(item.get("emoji") or "").strip(),
                set_name=normalized_set_name,
                is_animated=bool(item.get("is_animated")),
                is_video=bool(item.get("is_video")),
                first_seen_at=now,
                last_seen_at=now,
            ))

        if not records:
            return 0
        await cls._upsert_many(records)
        await cls._mark_set_indexed(normalized_set_name)
        return len(records)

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
            cls._merge_record_into_payload(raw, record)
            await asyncio.to_thread(cls._write_sync, path, raw)

    @classmethod
    async def _upsert_many(cls, records: Sequence[TelegramStickerRecord]) -> None:
        if not records:
            return
        path = cls._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            raw = await asyncio.to_thread(cls._read_sync, path)
            for record in records:
                cls._merge_record_into_payload(raw, record)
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
    def _merge_record_into_payload(cls, payload: dict[str, dict[str, Any]], record: TelegramStickerRecord) -> None:
        current = payload.get(record.file_id)
        if isinstance(current, dict):
            record.first_seen_at = float(current.get("first_seen_at") or record.first_seen_at)
            record.seen_count = int(current.get("seen_count") or 0) + 1
        payload[record.file_id] = record.model_dump(mode="json")

    @classmethod
    def _path(cls) -> Path:
        if cls._PATH is not None:
            return cls._PATH
        return cls._root() / "stickers.json"

    @classmethod
    async def _is_set_indexed(cls, set_name: str) -> bool:
        path = cls._set_index_path()
        async with await Lock.read(path.as_posix()):
            payload = await asyncio.to_thread(cls._read_set_index_sync, path)
        return set_name in payload

    @classmethod
    async def _mark_set_indexed(cls, set_name: str) -> None:
        path = cls._set_index_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        async with await Lock.write(path.as_posix()):
            payload = await asyncio.to_thread(cls._read_set_index_sync, path)
            payload[set_name] = time.time()
            await asyncio.to_thread(cls._write_set_index_sync, path, payload)

    @classmethod
    def _set_index_path(cls) -> Path:
        if cls._SET_INDEX_PATH is not None:
            return cls._SET_INDEX_PATH
        return cls._root() / "sticker_sets.json"

    @classmethod
    def _read_set_index_sync(cls, path: Path) -> dict[str, float]:
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
        if not isinstance(payload, dict):
            return {}
        normalized: dict[str, float] = {}
        for key, value in payload.items():
            name = str(key).strip()
            if not name:
                continue
            try:
                normalized[name] = float(value)
            except (TypeError, ValueError):
                normalized[name] = time.time()
        return normalized

    @classmethod
    def _write_set_index_sync(cls, path: Path, payload: dict[str, float]) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def _root(cls) -> Path:
        if cls._ROOT is not None:
            return cls._ROOT
        return Path(Constants.PathConstants.we0_telegram_path)


class TelegramNativeExperience:
    """Small Telegram-specific behavior layer for a more human IM presence."""

    _CLASSIFIER_MAX_TOKENS: ClassVar[int] = 24
    _RECENT_GROUP_IMAGE_WINDOW_SECONDS: ClassVar[float] = 60.0
    _RECENT_GROUP_IMAGE_LIMIT: ClassVar[int] = 5
    _PASSIVE_REACTION_COOLDOWN_SECONDS: ClassVar[float] = 30.0
    _LAUGH_TOKENS: ClassVar[tuple[str, ...]] = ("haha", "lol", "lmao", "哈哈", "hhh", "😂", "🤣")
    _THANKS_TOKENS: ClassVar[tuple[str, ...]] = ("thanks", "thank", "谢谢", "多谢", "辛苦", "感恩")
    _WHOLESOME_TOKENS: ClassVar[tuple[str, ...]] = (
        "awww",
        "cute",
        "adorable",
        "sweet",
        "wholesome",
        "precious",
        "可爱",
        "好甜",
        "太甜",
        "好暖",
        "暖死",
    )
    _AGREEMENT_TOKENS: ClassVar[tuple[str, ...]] = (
        "确实",
        "确实啊",
        "是啊",
        "对啊",
        "对的",
        "说得对",
        "太对了",
        "有道理",
        "真实",
        "same",
        "same here",
        "exactly",
        "agreed",
        "for real",
        "so true",
        "true that",
        "facts",
        "fact",
        "based",
        "+1",
        "100%",
    )
    _SHOCK_TOKENS: ClassVar[tuple[str, ...]] = (
        "卧槽",
        "我靠",
        "woc",
        "wtf",
        "what the fuck",
        "omg",
        "wow",
        "妈呀",
        "我的天",
        "离谱",
        "逆天",
        "炸裂",
        "😮",
        "👀",
        "🤯",
    )
    _HYPE_TOKENS: ClassVar[tuple[str, ...]] = (
        "great",
        "nice",
        "厉害",
        "太棒",
        "牛",
        "awesome",
        "绝了",
        "牛逼",
        "nb",
        "6",
        "666",
        "🎉",
        "🔥",
    )
    _COMFORT_TOKENS: ClassVar[tuple[str, ...]] = ("抱抱", "难过", "sad", "哭", "委屈", "心疼", "😭")
    _GREETING_REPLY_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?:"
        r"hi|hello|hey|yo|"
        r"早(?:呀|啊|安)?|早上好|晚安(?:啦)?|嗨|哈喽|hello there|good morning|good night"
        r")",
        re.IGNORECASE,
    )
    _PASSIVE_MESSAGE_EMOJIS: ClassVar[tuple[str, ...]] = (
        "😂",
        "🔥",
        "❤️",
        "👍",
        "😢",
        "🤣",
        "😮",
        "🥺",
        "💪",
        "🎉",
        "👀",
        "😏",
        "🤔",
    )
    _FOLLOW_REACTION_EMOJIS: ClassVar[tuple[str, ...]] = (
        "😂",
        "🤣",
        "😆",
        "❤️",
        "🥰",
        "💕",
        "👍",
        "💪",
        "🔥",
        "💯",
        "😢",
        "🥺",
        "😔",
        "🎉",
        "🥳",
        "👏",
        "😮",
        "👀",
        "😏",
        "🤔",
    )
    _GROUP_ACTION_ONLY_REACTIONS: ClassVar[tuple[str, ...]] = ("👌", "👍", "😂", "🎉", "❤️", "🫂", "👋", "😮")
    _ACK_REPLY_RE: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?:"
        r"ok(?:ay)?|sure|done|got it|roger|"
        r"好的?(?:呀|啦|哦)?|好滴|行(?:的|吧|呀)?|收到(?:收到)?|明白了|知道了|没问题|安排(?:上)?|"
        r"交给我|我来(?:吧|处理|弄|看|看看)?|我会|我去(?:处理|看看|做)"
        r")",
        re.IGNORECASE,
    )

    def __init__(self) -> None:
        self._recent_group_images: dict[str, list[TelegramRecentGroupImage]] = {}
        self._last_passive_reaction_at: dict[str, float] = {}

    async def observe_inbound(self, inbound: IMInboundMessage) -> None:
        raw_update = inbound.metadata.get("raw_update")
        await TelegramStickerStore.remember_raw_update(raw_update)
        set_name = str(inbound.metadata.get("telegram_sticker_set_name") or "").strip()
        if set_name:
            try:
                await TelegramStickerStore.auto_index_set_from_settings(set_name)
            except Exception:
                logger.opt(exception=True).debug(
                    "Failed to auto-index Telegram sticker set {}",
                    set_name,
                )
        self._remember_recent_group_images(inbound)

    async def maybe_passive_reaction(
            self,
            *,
            project_dir: str,
            inbound: IMInboundMessage,
            recent_messages: list[dict[str, object]] | None = None,
    ) -> str | None:
        if not self._can_consider_passive_text_reaction(inbound):
            return None
        prompt_text = self._passive_reaction_prompt_text(inbound)
        if not prompt_text:
            return None
        settings = await TelegramGroupSettingsStorage.resolve(inbound.conversation.chat_id)
        if random.random() > settings.reaction_rate:
            return None
        if not self._passive_reaction_window_open(
                chat_id=inbound.conversation.chat_id,
                event_at=self._message_event_at(inbound),
        ):
            return None
        sender = inbound.sender_name or inbound.sender_id or "Someone"
        emoji = await self._complete_passive_reaction(
            project_dir=project_dir,
            system_prompt=self._passive_message_system_prompt(),
            prompt=self._passive_reaction_content(
                inbound=inbound,
                prompt=self._passive_reaction_prompt(
                    sender=sender,
                    prompt_text=prompt_text,
                    recent_messages=recent_messages or [],
                ),
            ),
            allowed_emojis=self._PASSIVE_MESSAGE_EMOJIS,
        )
        if emoji:
            self._mark_passive_reaction(inbound.conversation.chat_id)
        return emoji

    async def maybe_follow_reaction(
            self,
            *,
            project_dir: str,
            inbound: IMInboundMessage,
            recent_messages: list[dict[str, object]],
    ) -> str | None:
        event = TelegramReactionUpdateEvent.from_inbound(inbound)
        if event is None or not event.emoji:
            return None
        if not self._passive_reaction_window_open(chat_id=event.chat_id, event_at=event.event_at):
            return None
        prompt = self._follow_reaction_prompt(
            recent_messages=recent_messages,
            actor_name=event.actor_name or "Someone",
            emoji=event.emoji,
        )
        emoji = await self._complete_passive_reaction(
            project_dir=project_dir,
            system_prompt=self._follow_reaction_system_prompt(),
            prompt=prompt,
            allowed_emojis=self._FOLLOW_REACTION_EMOJIS,
        )
        if emoji:
            self._mark_passive_reaction(event.chat_id)
        return emoji

    def recent_group_images(
            self,
            *,
            chat_id: str,
            exclude_paths: Sequence[str] | None = None,
    ) -> list[IMAttachment]:
        paths_to_skip = {
            str(path).strip()
            for path in (exclude_paths or [])
            if str(path).strip()
        }
        items = self._prune_recent_group_images(chat_id)
        attachments: list[IMAttachment] = []
        for item in items[-self._RECENT_GROUP_IMAGE_LIMIT:]:
            path = item.attachment.path.strip()
            if path and path in paths_to_skip:
                continue
            attachments.append(item.attachment.model_copy(deep=True))
        return attachments

    async def find_sticker_file_id(self, emojis: Sequence[str]) -> str | None:
        sticker = await TelegramStickerStore.find_first(emojis)
        return sticker.file_id if sticker is not None else None

    async def maybe_passive_sticker_file_id(self, emoji: str | None) -> str | None:
        if emoji not in {"👍", "😂", "❤️", "🎉", "🫂", "👋", "😮"}:
            return None
        return await self.find_sticker_file_id(self._sticker_emojis(emoji))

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
            sticker_file_id = await self.find_sticker_file_id(self._sticker_emojis(reaction))

        return TelegramNativePlan(
            chat_action="typing",
            reaction_emoji=reaction,
            sticker_file_id=sticker_file_id,
            emoji_reply_text=self._emoji_reply_text(
                inbound=inbound,
                response_text=text,
                reaction=reaction,
                sticker_file_id=sticker_file_id,
            ),
            sticker_only=sticker_file_id is not None,
            reaction_only=self._should_send_reaction_only(
                inbound=inbound,
                response_text=text,
                reaction=reaction,
                sticker_file_id=sticker_file_id,
            ),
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
        short_reaction = self._short_reaction_emoji(inbound.text or "")

        if self._contains_any(source_text, self._LAUGH_TOKENS):
            return "😂"
        if self._contains_any(source_text, self._THANKS_TOKENS):
            return "❤️"
        if self._contains_any(source_text, self._WHOLESOME_TOKENS):
            return "❤️"
        if self._contains_any(source_text, self._COMFORT_TOKENS):
            return "🫂"
        if self._contains_any(source_text, self._SHOCK_TOKENS):
            return "😮"
        if self._contains_any(source_text, self._HYPE_TOKENS):
            return "🎉"
        if self._looks_like_greeting_reply(response_text):
            return "👋"
        if short_reaction is not None:
            return short_reaction
        if self._contains_any(source_text, self._AGREEMENT_TOKENS):
            return "👍"
        if self._looks_like_ack_reply(response_text):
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
        if len(response_text) > 40:
            return False
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        if chat_type in {"group", "supergroup"}:
            return reaction in {"👍", "😂", "❤️", "🫂", "🎉", "👋", "😮"}
        return reaction in {"👍", "😂", "❤️", "🫂", "🎉", "👋", "😮"}

    def _should_send_reaction_only(
            self,
            *,
            inbound: IMInboundMessage,
            response_text: str,
            reaction: str | None,
            sticker_file_id: str | None,
    ) -> bool:
        if sticker_file_id is not None:
            return False
        if inbound.message_id is None:
            return False
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        if chat_type not in {"group", "supergroup"}:
            return False
        if reaction not in self._GROUP_ACTION_ONLY_REACTIONS:
            return False
        lowered = response_text.strip().lower()
        if reaction == "👌":
            if len(lowered) > 24:
                return False
            return self._looks_like_ack_reply(lowered)
        if reaction == "👍":
            if len(lowered) > 20:
                return False
            return self._looks_like_compact_agreement_reply(
                inbound_text=inbound.text or "",
                response_text=response_text,
            )
        if reaction == "❤️":
            if len(lowered) > 20:
                return False
            return (
                self._looks_like_compact_thanks_reply(
                    inbound_text=inbound.text or "",
                    response_text=response_text,
                )
                or self._looks_like_compact_wholesome_reply(
                    inbound_text=inbound.text or "",
                    response_text=response_text,
                )
            )
        if reaction == "🫂":
            if len(lowered) > 20:
                return False
            return self._looks_like_compact_comfort_reply(
                inbound_text=inbound.text or "",
                response_text=response_text,
            )
        if reaction == "👋":
            if len(lowered) > 16:
                return False
            return self._looks_like_greeting_reply(response_text)
        if len(lowered) > 16:
            return False
        if reaction in {"😂", "🎉", "😮"}:
            return self._short_reaction_emoji(inbound.text or "") == reaction
        return False

    def _emoji_reply_text(
            self,
            *,
            inbound: IMInboundMessage,
            response_text: str,
            reaction: str | None,
            sticker_file_id: str | None,
    ) -> str | None:
        if sticker_file_id is not None:
            return None
        if reaction not in {"😂", "🎉", "😮"}:
            return None
        if self._short_reaction_emoji(inbound.text or "") != reaction:
            return None
        lowered = response_text.strip().lower()
        if len(lowered) > 16:
            return None
        return reaction

    @staticmethod
    def _sticker_emojis(reaction: str | None) -> tuple[str, ...]:
        if reaction == "👍":
            return "👍", "👌", "💪"
        if reaction == "😂":
            return "😂", "🤣"
        if reaction == "❤️":
            return "❤️", "🥰", "😘"
        if reaction == "🫂":
            return "🫂", "😭", "🥺"
        if reaction == "🎉":
            return "🎉", "✨", "🥳"
        if reaction == "👋":
            return "👋", "🥰", "😊"
        if reaction == "😮":
            return "😮", "👀", "🤯"
        return (reaction,) if reaction else ()

    @staticmethod
    def _contains_any(text: str, tokens: Sequence[str]) -> bool:
        lowered = text.lower()
        return any(token.lower() in lowered for token in tokens)

    @classmethod
    def _looks_like_ack_reply(cls, text: str) -> bool:
        normalized = text.strip()
        if not normalized:
            return False
        return bool(cls._ACK_REPLY_RE.match(normalized))

    @classmethod
    def _looks_like_greeting_reply(cls, text: str) -> bool:
        normalized = text.strip()
        if not normalized or len(normalized) > 24:
            return False
        return bool(cls._GREETING_REPLY_RE.match(normalized))

    @classmethod
    def _looks_like_short_reaction(cls, text: str) -> bool:
        return cls._short_reaction_emoji(text) is not None

    @classmethod
    def _short_reaction_emoji(cls, text: str) -> str | None:
        lowered = text.strip().lower()
        if not lowered or len(lowered) > 16:
            return None
        if cls._contains_any(lowered, cls._LAUGH_TOKENS):
            return "😂"
        if cls._contains_any(lowered, cls._THANKS_TOKENS):
            return "❤️"
        if cls._contains_any(lowered, cls._WHOLESOME_TOKENS):
            return "❤️"
        if cls._contains_any(lowered, cls._AGREEMENT_TOKENS):
            return "👍"
        if cls._contains_any(lowered, cls._COMFORT_TOKENS):
            return "🫂"
        if cls._contains_any(lowered, cls._SHOCK_TOKENS):
            return "😮"
        if cls._contains_any(lowered, cls._HYPE_TOKENS):
            return "🎉"
        return None

    @classmethod
    def _looks_like_compact_thanks_reply(
            cls,
            *,
            inbound_text: str,
            response_text: str,
    ) -> bool:
        inbound = inbound_text.strip().lower()
        response = response_text.strip().lower()
        if not inbound or not response:
            return False
        if not cls._contains_any(inbound, cls._THANKS_TOKENS):
            return False
        return cls._contains_any(response, ("不用谢", "不客气", "没事", "小事", "嘿嘿", "haha", "hehe", "❤️"))

    @classmethod
    def _looks_like_compact_comfort_reply(
            cls,
            *,
            inbound_text: str,
            response_text: str,
    ) -> bool:
        inbound = inbound_text.strip().lower()
        response = response_text.strip().lower()
        if not inbound or not response:
            return False
        if not cls._contains_any(inbound, cls._COMFORT_TOKENS):
            return False
        return cls._contains_any(
            response,
            ("抱抱", "摸摸", "没事", "会好的", "别怕", "it's okay", "it is okay", "🫂", "🥺"),
        )

    @classmethod
    def _looks_like_compact_wholesome_reply(
            cls,
            *,
            inbound_text: str,
            response_text: str,
    ) -> bool:
        inbound = inbound_text.strip().lower()
        response = response_text.strip().lower()
        if not inbound or not response:
            return False
        if not cls._contains_any(inbound, cls._WHOLESOME_TOKENS):
            return False
        return cls._contains_any(
            response,
            ("可爱", "甜", "暖", "awww", "cute", "sweet", "adorable", "嘿嘿", "哈哈", "❤️"),
        )

    @classmethod
    def _looks_like_compact_agreement_reply(
            cls,
            *,
            inbound_text: str,
            response_text: str,
    ) -> bool:
        inbound = inbound_text.strip().lower()
        response = response_text.strip().lower()
        if not inbound or not response:
            return False
        if not cls._contains_any(inbound, cls._AGREEMENT_TOKENS):
            return False
        return cls._contains_any(
            response,
            ("确实", "对", "是啊", "有道理", "same", "exactly", "agreed", "true", "👍"),
        )

    def _remember_recent_group_images(self, inbound: IMInboundMessage) -> None:
        if not self._is_group_message(inbound):
            return
        if inbound.metadata.get("telegram_update_type") != "message":
            return
        image_attachments = [
            attachment.model_copy(deep=True)
            for attachment in inbound.attachments
            if attachment.kind == "image"
            and not bool(attachment.metadata.get("telegram_image_document"))
        ]
        if not image_attachments:
            return
        now = time.time()
        bucket = self._recent_group_images.setdefault(inbound.conversation.chat_id, [])
        for attachment in image_attachments:
            bucket.append(TelegramRecentGroupImage(
                attachment=attachment,
                recorded_at=now,
                message_id=inbound.message_id,
            ))
        self._prune_recent_group_images(inbound.conversation.chat_id)

    def _prune_recent_group_images(self, chat_id: str) -> list[TelegramRecentGroupImage]:
        now = time.time()
        cutoff = now - self._RECENT_GROUP_IMAGE_WINDOW_SECONDS
        current = self._recent_group_images.get(chat_id, [])
        kept = [item for item in current if item.recorded_at >= cutoff]
        if len(kept) > self._RECENT_GROUP_IMAGE_LIMIT:
            kept = kept[-self._RECENT_GROUP_IMAGE_LIMIT:]
        if kept:
            self._recent_group_images[chat_id] = kept
        else:
            self._recent_group_images.pop(chat_id, None)
        return kept

    def _can_consider_passive_text_reaction(self, inbound: IMInboundMessage) -> bool:
        if not self._is_group_message(inbound):
            return False
        if inbound.metadata.get("telegram_update_type") != "message":
            return False
        if bool(inbound.metadata.get("telegram_sender_is_bot")):
            return False
        if not str(inbound.message_id or "").strip():
            return False
        return True

    @staticmethod
    def _is_group_message(inbound: IMInboundMessage) -> bool:
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        return chat_type in {"group", "supergroup"}

    @staticmethod
    def _message_event_at(inbound: IMInboundMessage) -> float | None:
        value = inbound.metadata.get("telegram_message_date")
        if isinstance(value, (int, float)):
            return float(value)
        return None

    def _passive_reaction_window_open(
            self,
            *,
            chat_id: str,
            event_at: float | None,
    ) -> bool:
        now = time.time()
        if event_at is not None and now - event_at > 120.0:
            return False
        last_seen = self._last_passive_reaction_at.get(chat_id, 0.0)
        return now - last_seen >= self._PASSIVE_REACTION_COOLDOWN_SECONDS

    def _mark_passive_reaction(self, chat_id: str) -> None:
        self._last_passive_reaction_at[chat_id] = time.time()

    async def _complete_passive_reaction(
            self,
            *,
            project_dir: str,
            system_prompt: str,
            prompt: str | list[dict[str, object]],
            allowed_emojis: Sequence[str],
    ) -> str | None:
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return None

        try:
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[system_prompt],
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=self._CLASSIFIER_MAX_TOKENS,
            ))
        except Exception as exc:
            logger.debug("Telegram passive reaction completion failed: {}", exc)
            return None
        return self._extract_allowed_emoji(raw, allowed_emojis)

    @staticmethod
    def _extract_allowed_emoji(text: str, allowed_emojis: Sequence[str]) -> str | None:
        raw = str(text or "").strip()
        if not raw or raw.upper().startswith("SKIP"):
            return None
        for emoji in allowed_emojis:
            if emoji in raw:
                return emoji
        return None

    @staticmethod
    def _passive_message_system_prompt() -> str:
        return We0IMRuntimePrompts.telegram_passive_message_system_prompt()

    @staticmethod
    def _passive_reaction_prompt_text(inbound: IMInboundMessage) -> str | None:
        text = " ".join(str(inbound.text or "").split()).strip()
        if text.startswith("/"):
            return None
        attachment_hint = TelegramAttachmentSemantics.attachment_hint(inbound.attachments)
        if text and attachment_hint:
            return f"{text} {attachment_hint}"
        if text:
            if len(text) < 4:
                return None
            return text
        return attachment_hint

    @classmethod
    def _passive_reaction_content(
            cls,
            *,
            inbound: IMInboundMessage,
            prompt: str,
    ) -> str | list[dict[str, object]]:
        image_blocks = TelegramAttachmentSemantics.image_content_blocks(inbound.attachments)
        if not image_blocks:
            return prompt
        return [
            *image_blocks,
            {"type": "text", "text": prompt},
        ]

    @staticmethod
    def _passive_reaction_prompt(
            *,
            sender: str,
            prompt_text: str,
            recent_messages: list[dict[str, object]],
    ) -> str:
        rendered_recent = TelegramNativeExperience._render_recent_group_context(recent_messages)
        rendered_media = TelegramNativeExperience._render_recent_media_context(recent_messages)
        current_line = f"[{sender}]: {prompt_text}"
        if not rendered_recent and not rendered_media:
            return current_line
        sections: list[str] = []
        if rendered_recent:
            sections.append(f"Recent group chat:\n{rendered_recent}")
        if rendered_media:
            sections.append(f"Recent interpreted media context:\n{rendered_media}")
        sections.append(f"New message:\n{current_line}")
        return "\n\n".join(sections)

    @staticmethod
    def _render_recent_group_context(recent_messages: list[dict[str, object]]) -> str:
        rendered: list[str] = []
        for payload in recent_messages[-4:]:
            sender_name = str(payload.get("from") or "").strip() or "?"
            text = " ".join(str(payload.get("text") or "").split()).strip()
            if not text:
                continue
            if TelegramNativeExperience._is_interpreted_media_summary_payload(payload, text=text):
                continue
            prefix = "We0" if bool(payload.get("isBot")) else sender_name
            rendered.append(f"[{prefix}]: {text[:120]}")
        return "\n".join(rendered)

    @staticmethod
    def _render_recent_media_context(recent_messages: list[dict[str, object]]) -> str:
        rendered: list[str] = []
        for payload in recent_messages[-8:]:
            text = " ".join(str(payload.get("text") or "").split()).strip()
            if not TelegramNativeExperience._is_interpreted_media_summary_payload(payload, text=text):
                continue
            rendered.append(f"- {text[:160]}")
        return "\n".join(rendered[-3:])

    @staticmethod
    def _follow_reaction_system_prompt() -> str:
        return We0IMRuntimePrompts.telegram_follow_reaction_system_prompt()

    @classmethod
    def _follow_reaction_prompt(
            cls,
            *,
            recent_messages: list[dict[str, object]],
            actor_name: str,
            emoji: str,
    ) -> str:
        rendered = cls._render_recent_history(recent_messages)
        rendered_media = cls._render_recent_media_context(recent_messages)
        sections = [f"Recent chat context:\n{rendered}"]
        if rendered_media:
            sections.append(f"Recent interpreted media context:\n{rendered_media}")
        sections.append(f"{actor_name} reacted with {emoji} on a message.")
        return "\n\n".join(sections)

    @classmethod
    def _render_recent_history(cls, recent_messages: list[dict[str, object]]) -> str:
        parsed: list[TelegramPassiveReactionHistoryMessage] = []
        for raw in recent_messages:
            if cls._is_interpreted_media_summary_payload(raw):
                continue
            try:
                parsed.append(TelegramPassiveReactionHistoryMessage.model_validate(raw))
            except Exception:
                continue
        if not parsed:
            return "(no recent messages)"
        return "\n".join(item.render() for item in parsed[-5:])

    @staticmethod
    def _is_interpreted_media_summary_payload(
            payload: dict[str, object],
            *,
            text: str | None = None,
    ) -> bool:
        sender_name = str(payload.get("from") or "").strip()
        normalized_text = " ".join(str(text if text is not None else payload.get("text") or "").split()).strip()
        if sender_name != "System":
            return False
        return normalized_text.startswith("🖼 ") or normalized_text.startswith("🎬 ")
