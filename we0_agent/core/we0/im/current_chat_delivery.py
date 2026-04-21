from __future__ import annotations

import asyncio
import os
import shlex
import time
from weakref import WeakKeyDictionary

from pydantic import BaseModel, Field

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.im.models import IMConversationRef, IMInboundMessage
from we0_agent.core.session.message import ToolPart, ToolStateCompleted, UserMessage
from we0_agent.core.session.session import MessageWithParts


class CurrentChatToolDelivery(BaseModel):
    suppress_direct_reply: bool = False
    log_text: str | None = None
    voice_sent_by_tool: bool = False

    @property
    def has_any(self) -> bool:
        return (
            self.suppress_direct_reply
            or self.voice_sent_by_tool
            or bool((self.log_text or "").strip())
        )


class CurrentChatDeliveryReceiptRecord(BaseModel):
    suppress_direct_reply: bool = False
    log_text: str | None = None
    voice_sent_by_tool: bool = False
    updated_at: float = Field(default_factory=time.monotonic)

    def merge(self, delivery: CurrentChatToolDelivery) -> None:
        self.suppress_direct_reply = self.suppress_direct_reply or delivery.suppress_direct_reply
        if (delivery.log_text or "").strip():
            self.log_text = delivery.log_text
        self.voice_sent_by_tool = self.voice_sent_by_tool or delivery.voice_sent_by_tool
        self.updated_at = time.monotonic()

    def to_delivery(self) -> CurrentChatToolDelivery:
        return CurrentChatToolDelivery(
            suppress_direct_reply=self.suppress_direct_reply,
            log_text=self.log_text,
            voice_sent_by_tool=self.voice_sent_by_tool,
        )


class CurrentChatDeliveryEnvSnapshot(BaseModel):
    session_id: str
    conversation: IMConversationRef
    inbound_message_id: str | None = None
    assistant_message_id: str | None = None
    chat_type: str | None = None

    @classmethod
    def from_environ(cls) -> "CurrentChatDeliveryEnvSnapshot | None":
        session_id = str(os.environ.get("WE0_IM_SESSION_ID") or "").strip()
        chat_id = str(os.environ.get("WE0_CHAT_ID") or "").strip()
        if not session_id or not chat_id:
            return None
        platform = str(os.environ.get("WE0_PLATFORM") or "").strip() or "telegram"
        thread_id = str(os.environ.get("WE0_THREAD_ID") or "").strip() or None
        inbound_message_id = str(os.environ.get("WE0_MESSAGE_ID") or "").strip() or None
        assistant_message_id = str(os.environ.get("WE0_IM_ASSISTANT_MESSAGE_ID") or "").strip() or None
        chat_type = str(os.environ.get("WE0_CHAT_TYPE") or "").strip().lower() or None
        return cls(
            session_id=session_id,
            conversation=IMConversationRef(
                platform=platform,
                chat_id=chat_id,
                thread_id=thread_id,
            ),
            inbound_message_id=inbound_message_id,
            assistant_message_id=assistant_message_id,
            chat_type=chat_type,
        )

    def matches_conversation(self, conversation: IMConversationRef) -> bool:
        return CurrentChatToolDeliveryInspector.conversation_key(
            self.conversation,
        ) == CurrentChatToolDeliveryInspector.conversation_key(conversation)


class CurrentChatDeliveryReceiptRegistry:
    _GENERATION_TTL_SECONDS = 1800.0
    _generation_records_by_loop: WeakKeyDictionary[
        asyncio.AbstractEventLoop,
        dict[tuple[str, str, str], CurrentChatDeliveryReceiptRecord],
    ] = WeakKeyDictionary()
    _assistant_records_by_loop: WeakKeyDictionary[
        asyncio.AbstractEventLoop,
        dict[tuple[str, str, str], CurrentChatDeliveryReceiptRecord],
    ] = WeakKeyDictionary()

    @classmethod
    def clear(cls) -> None:
        cls._generation_records_by_loop.clear()
        cls._assistant_records_by_loop.clear()

    @classmethod
    def record_from_env(
            cls,
            *,
            target_conversation: IMConversationRef,
            delivery: CurrentChatToolDelivery,
    ) -> bool:
        snapshot = CurrentChatDeliveryEnvSnapshot.from_environ()
        if snapshot is None or not snapshot.matches_conversation(target_conversation):
            return False
        cls.record(
            session_id=snapshot.session_id,
            conversation=snapshot.conversation,
            delivery=delivery,
            inbound_message_id=snapshot.inbound_message_id,
            assistant_message_id=snapshot.assistant_message_id,
        )
        return True

    @classmethod
    def record(
            cls,
            *,
            session_id: str,
            conversation: IMConversationRef,
            delivery: CurrentChatToolDelivery,
            inbound_message_id: str | None = None,
            assistant_message_id: str | None = None,
    ) -> None:
        if not delivery.has_any:
            return
        normalized_session_id = str(session_id or "").strip()
        if not normalized_session_id:
            return
        cls._prune_records()
        generation_key = cls._generation_key(
            session_id=normalized_session_id,
            inbound_message_id=inbound_message_id,
            conversation=conversation,
        )
        if generation_key is not None:
            cls._record(cls._generation_state(), generation_key, delivery)
        assistant_key = cls._assistant_key(
            session_id=normalized_session_id,
            assistant_message_id=assistant_message_id,
            conversation=conversation,
        )
        if assistant_key is not None:
            cls._record(cls._assistant_state(), assistant_key, delivery)

    @classmethod
    def delivery_for_generation(
            cls,
            *,
            session_id: str,
            inbound_message_id: str | None,
            conversation: IMConversationRef,
    ) -> CurrentChatToolDelivery:
        cls._prune_records()
        key = cls._generation_key(
            session_id=session_id,
            inbound_message_id=inbound_message_id,
            conversation=conversation,
        )
        if key is None:
            return CurrentChatToolDelivery()
        record = cls._generation_state().get(key)
        return record.to_delivery() if record is not None else CurrentChatToolDelivery()

    @classmethod
    def delivery_for_assistant(
            cls,
            *,
            session_id: str,
            assistant_message_id: str | None,
            conversation: IMConversationRef,
    ) -> CurrentChatToolDelivery:
        cls._prune_records()
        key = cls._assistant_key(
            session_id=session_id,
            assistant_message_id=assistant_message_id,
            conversation=conversation,
        )
        if key is None:
            return CurrentChatToolDelivery()
        record = cls._assistant_state().get(key)
        return record.to_delivery() if record is not None else CurrentChatToolDelivery()

    @classmethod
    def _record(
            cls,
            state: dict[tuple[str, str, str], CurrentChatDeliveryReceiptRecord],
            key: tuple[str, str, str],
            delivery: CurrentChatToolDelivery,
    ) -> None:
        existing = state.get(key)
        if existing is None:
            existing = CurrentChatDeliveryReceiptRecord()
            state[key] = existing
        existing.merge(delivery)

    @classmethod
    def _generation_state(
            cls,
    ) -> dict[tuple[str, str, str], CurrentChatDeliveryReceiptRecord]:
        loop = asyncio.get_running_loop()
        return cls._generation_records_by_loop.setdefault(loop, {})

    @classmethod
    def _assistant_state(
            cls,
    ) -> dict[tuple[str, str, str], CurrentChatDeliveryReceiptRecord]:
        loop = asyncio.get_running_loop()
        return cls._assistant_records_by_loop.setdefault(loop, {})

    @classmethod
    def _prune_records(cls) -> None:
        now = time.monotonic()
        for state in (cls._generation_state(), cls._assistant_state()):
            expired = [
                key
                for key, record in state.items()
                if now - record.updated_at >= cls._GENERATION_TTL_SECONDS
            ]
            for key in expired:
                state.pop(key, None)

    @staticmethod
    def _generation_key(
            *,
            session_id: str,
            inbound_message_id: str | None,
            conversation: IMConversationRef,
    ) -> tuple[str, str, str] | None:
        normalized_message_id = str(inbound_message_id or "").strip()
        if not normalized_message_id:
            return None
        return (
            str(session_id or "").strip(),
            normalized_message_id,
            CurrentChatToolDeliveryInspector.conversation_key(conversation),
        )

    @staticmethod
    def _assistant_key(
            *,
            session_id: str,
            assistant_message_id: str | None,
            conversation: IMConversationRef,
    ) -> tuple[str, str, str] | None:
        normalized_message_id = str(assistant_message_id or "").strip()
        if not normalized_message_id:
            return None
        return (
            str(session_id or "").strip(),
            normalized_message_id,
            CurrentChatToolDeliveryInspector.conversation_key(conversation),
        )


class CurrentChatToolDeliveryInspector:
    @staticmethod
    def collect(
            messages: list[MessageWithParts],
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        last_user_idx = CurrentChatToolDeliveryInspector.last_user_message_index(messages)
        if last_user_idx < 0:
            return CurrentChatToolDelivery()

        for message in messages[last_user_idx + 1:]:
            delivery = CurrentChatToolDeliveryInspector.message_tool_delivery(message, inbound)
            if delivery.suppress_direct_reply or delivery.voice_sent_by_tool:
                return delivery
        return CurrentChatToolDelivery()

    @staticmethod
    def last_user_message_index(messages: list[MessageWithParts]) -> int:
        last_user_idx = -1
        for index, message in enumerate(messages):
            if isinstance(message.info, UserMessage):
                last_user_idx = index
        return last_user_idx

    @staticmethod
    def message_tool_delivery(
            message: MessageWithParts,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        for part in message.parts:
            if not isinstance(part, ToolPart):
                continue
            if part.tool != Constants.ToolNames.BASH:
                continue
            if not isinstance(part.state, ToolStateCompleted):
                continue

            command = str(part.state.input.get("command") or "").strip()
            if not command:
                continue

            delivery = CurrentChatToolDeliveryInspector.bash_delivery(command, inbound)
            if delivery.suppress_direct_reply or delivery.voice_sent_by_tool:
                return delivery
        return CurrentChatToolDelivery()

    @staticmethod
    def bash_delivery(
            command: str,
            inbound: IMInboundMessage,
    ) -> CurrentChatToolDelivery:
        try:
            tokens = shlex.split(command, posix=True)
        except ValueError:
            return CurrentChatToolDelivery()

        for index, token in enumerate(tokens):
            if token != "we0":
                continue

            remainder = tokens[index + 1:]
            if len(remainder) >= 2 and remainder[0] == "dm":
                args = CurrentChatToolDeliveryInspector.extract_cli_args(remainder[1:], limit=2)
                if len(args) >= 2 and CurrentChatToolDeliveryInspector.is_current_private_chat_target(
                        args[0],
                        inbound,
                ):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text=args[1],
                    )

            if len(remainder) >= 2 and remainder[0] in {"dm-photo", "dm-file", "dm-video", "dm-audio", "dm-voice"}:
                args = CurrentChatToolDeliveryInspector.extract_cli_args(remainder[1:], limit=3)
                if len(args) >= 2 and CurrentChatToolDeliveryInspector.is_current_private_chat_target(
                        args[0],
                        inbound,
                ):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text=CurrentChatToolDeliveryInspector.attachment_log_text(
                            remainder[0],
                            caption=args[2] if len(args) >= 3 else None,
                            inbound=inbound,
                        ),
                        voice_sent_by_tool=remainder[0] in {"dm-audio", "dm-voice"},
                    )

            if len(remainder) >= 3 and remainder[:2] == ["group", "send"]:
                args = CurrentChatToolDeliveryInspector.extract_cli_args(remainder[2:], limit=2)
                if len(args) >= 2 and CurrentChatToolDeliveryInspector.is_current_group_chat_target(
                        args[0],
                        inbound,
                ):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text=args[1],
                    )

            if len(remainder) >= 3 and remainder[0] == "group" and remainder[1] in {"send-photo", "send-document", "send-file", "send-video", "send-audio", "send-voice"}:
                args = CurrentChatToolDeliveryInspector.extract_cli_args(remainder[2:], limit=3)
                if len(args) >= 2 and CurrentChatToolDeliveryInspector.is_current_group_chat_target(
                        args[0],
                        inbound,
                ):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text=CurrentChatToolDeliveryInspector.attachment_log_text(
                            remainder[1],
                            caption=args[2] if len(args) >= 3 else None,
                            inbound=inbound,
                        ),
                        voice_sent_by_tool=remainder[1] in {"send-audio", "send-voice"},
                    )

            if len(remainder) >= 2 and remainder[0] == "send" and remainder[1] in {
                "audio",
                "document",
                "file",
                "image",
                "photo",
                "video",
                "voice",
            }:
                send_target = CurrentChatToolDeliveryInspector._generic_send_target(
                    remainder[2:],
                    inbound,
                )
                if send_target is None:
                    continue
                if CurrentChatToolDeliveryInspector.is_current_chat_target(send_target, inbound):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text=CurrentChatToolDeliveryInspector.attachment_log_text(
                            remainder[1],
                            caption=CurrentChatToolDeliveryInspector._generic_send_caption(remainder[2:]),
                            inbound=inbound,
                        ),
                        voice_sent_by_tool=remainder[1] in {"audio", "voice"},
                    )

            if len(remainder) >= 3 and remainder[:2] == ["msg", "sticker"]:
                args = CurrentChatToolDeliveryInspector.extract_cli_args(remainder[2:], limit=2)
                if args and CurrentChatToolDeliveryInspector.is_current_chat_target(args[0], inbound):
                    return CurrentChatToolDelivery(
                        suppress_direct_reply=True,
                        log_text="[sticker]" if CurrentChatToolDeliveryInspector.is_group_message(
                            inbound) else None,
                    )

        return CurrentChatToolDelivery()

    @staticmethod
    def extract_cli_args(tokens: list[str], *, limit: int) -> list[str]:
        args: list[str] = []
        index = 0
        while index < len(tokens) and len(args) < limit:
            token = tokens[index]
            if token in {"&&", "||", ";", "|", "&"}:
                break
            if token.startswith("--"):
                index += 1
                if index < len(tokens) and not tokens[index].startswith("--"):
                    index += 1
                continue
            args.append(token)
            index += 1
        return args

    @staticmethod
    def is_current_group_chat_target(target: str, inbound: IMInboundMessage) -> bool:
        normalized = CurrentChatToolDeliveryInspector.resolve_special_target(target, inbound)
        return (
                CurrentChatToolDeliveryInspector.is_group_message(inbound)
                and normalized == inbound.conversation.chat_id
        )

    @staticmethod
    def is_current_private_chat_target(target: str, inbound: IMInboundMessage) -> bool:
        if CurrentChatToolDeliveryInspector.is_group_message(inbound):
            return False
        normalized = CurrentChatToolDeliveryInspector.resolve_special_target(target, inbound)
        return normalized in {
            inbound.conversation.chat_id,
            inbound.sender_id,
        }

    @staticmethod
    def is_current_chat_target(target: str, inbound: IMInboundMessage) -> bool:
        if CurrentChatToolDeliveryInspector.is_group_message(inbound):
            return CurrentChatToolDeliveryInspector.is_current_group_chat_target(target, inbound)
        return CurrentChatToolDeliveryInspector.is_current_private_chat_target(target, inbound)

    @staticmethod
    def conversation_key(conversation: IMConversationRef) -> str:
        platform = str(conversation.platform or "").strip() or "telegram"
        chat_id = str(conversation.chat_id or "").strip()
        thread_id = str(conversation.thread_id or "").strip()
        parts = [platform, chat_id]
        if thread_id:
            parts.append(thread_id)
        return ":".join(parts)

    @staticmethod
    def is_group_message(message: IMInboundMessage) -> bool:
        chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
        return chat_type in {"group", "supergroup"}

    @staticmethod
    def attachment_log_text(
            command_name: str,
            *,
            caption: str | None,
            inbound: IMInboundMessage,
    ) -> str | None:
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower() or None
        return CurrentChatToolDeliveryInspector.attachment_log_text_for_chat_type(
            command_name,
            caption=caption,
            chat_type=chat_type,
        )

    @staticmethod
    def attachment_log_text_for_chat_type(
            command_name: str,
            *,
            caption: str | None,
            chat_type: str | None,
    ) -> str | None:
        normalized_caption = (caption or "").strip() or None
        if normalized_caption:
            return normalized_caption
        if chat_type in {"group", "supergroup"}:
            if "photo" in command_name:
                return "[photo]"
            if "image" in command_name:
                return "[photo]"
            if "document" in command_name:
                return "[attachment]"
            if "video" in command_name:
                return "[video]"
            if "audio" in command_name:
                return "[audio]"
            if "voice" in command_name:
                return "[voice]"
            return "[attachment]"
        return None

    @staticmethod
    def resolve_special_target(target: str, inbound: IMInboundMessage) -> str:
        normalized = str(target).strip()
        if normalized in {"$WE0_CHAT_ID", "${WE0_CHAT_ID}"}:
            return inbound.conversation.chat_id
        if normalized in {"$WE0_SENDER_ID", "${WE0_SENDER_ID}"}:
            return inbound.sender_id
        return normalized

    @staticmethod
    def _generic_send_target(tokens: list[str], inbound: IMInboundMessage) -> str | None:
        explicit_chat_id: str | None = None
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in {"&&", "||", ";", "|", "&"}:
                break
            if token == "--chat":
                index += 1
                if index < len(tokens):
                    explicit_chat_id = tokens[index]
                break
            index += 1
        if explicit_chat_id is not None:
            return explicit_chat_id
        return inbound.conversation.chat_id

    @staticmethod
    def _generic_send_caption(tokens: list[str]) -> str | None:
        args: list[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            if token in {"&&", "||", ";", "|", "&"}:
                break
            if token.startswith("--"):
                index += 1
                if index < len(tokens) and not tokens[index].startswith("--"):
                    index += 1
                continue
            args.append(token)
            index += 1
        if len(args) >= 2:
            return args[1]
        return None
