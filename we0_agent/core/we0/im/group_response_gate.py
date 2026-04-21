from __future__ import annotations

import random
import re
import time
from typing import cast
from typing import Literal

from loguru import logger
from pydantic import BaseModel, ConfigDict, Field

from we0_agent.core.provider.model_provider import model_card_manager  # compatibility alias for tests
from we0_agent.core.session.llm import CompletionInput, completion
from we0_agent.core.we0.im.attachment_semantics import TelegramAttachmentSemantics
from we0_agent.core.we0.im.models import IMAttachment, IMInboundMessage
from we0_agent.core.we0.prompts.runtime_im import We0IMRuntimePrompts
from we0_agent.core.we0.runtime.tool_model import We0ToolModelResolver
from we0_agent.core.we0.storage.emotion_storage import EmotionStorage
from we0_agent.core.we0.storage.group_log_storage import GroupLogStorage
from we0_agent.core.we0.storage.telegram_group_settings_storage import TelegramGroupSettingsStorage


class TelegramGroupHistoryMessage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    sender_name: str = Field(alias="from")
    text: str = ""
    is_bot: bool = Field(default=False, alias="isBot")

    def render(self) -> str:
        speaker = "We0" if self.is_bot else self.sender_name
        return f"[{speaker}]: {self.text}"


class TelegramGroupRecentHistoryContext(BaseModel):
    model_config = ConfigDict()

    rendered_history: str = ""
    last_speaker_is_we0: bool = False
    current_sender_recent_streak: int = 0


class TelegramGroupRecentMediaContext(BaseModel):
    model_config = ConfigDict()

    rendered_media: str = ""


class TelegramGroupRoomStateSnapshot(BaseModel):
    model_config = ConfigDict()

    skipped_count: int = 0
    minutes_since_last_message: int | None = None
    minutes_since_last_bot_reply: int | None = None


class TelegramGroupResponseDecision(BaseModel):
    should_respond: bool
    reason: Literal[
        "non_group",
        "system_event",
        "other_bot",
        "other_command",
        "explicit_mention",
        "name_mention",
        "reply_to_bot",
        "recent_bot_reply",
        "distress_signal",
        "celebration_signal",
        "trivial_ack",
        "classifier_yes",
        "classifier_no",
        "classifier_random_boost",
        "model_unavailable",
        "classifier_error",
    ]
    used_classifier: bool = False


class TelegramGroupResponseGate:
    _RECENT_REPLY_WINDOW_SECONDS = 120.0
    _RECENT_HISTORY_CHAR_LIMIT = 1500
    _OTHER_BOT_NAMES = ("bub", "bob")
    _WE0_NAME_RE = re.compile(r"(?<![A-Za-z0-9_])we0(?![A-Za-z0-9_])", re.IGNORECASE)
    _DISTRESS_SIGNAL_RE = re.compile(
        r"好累|累死|累麻了|烦死|崩溃|难受|顶不住|撑不住|破防|心态炸|想哭|哭死|"
        r"stress(?:ed)?|burn(?:ed)?\s*out|exhausted|so tired|rough day|having a bad day|i'?m done",
        re.IGNORECASE,
    )
    _CELEBRATION_SIGNAL_RE = re.compile(
        r"终于|搞定了|成了|过了|上岸|拿到\s*offer|拿到offer|发版了|上线了|发布了|修好了|"
        r"生日快乐|happy birthday|got the offer|passed|launched|shipped|promotion",
        re.IGNORECASE,
    )
    _TRIVIAL_ACK_RE = re.compile(
        r"^(?:ok|okay|k|kk|嗯+|哦+|噢+|好+|收到|1|6|66+|666+|nb|nice|哈哈+|hhh+|lol+)$",
        re.IGNORECASE,
    )

    @classmethod
    async def decide(
            cls,
            *,
            message: IMInboundMessage,
            recent_messages: list[dict[str, object]],
            last_bot_reply_at: float,
            room_snapshot: TelegramGroupRoomStateSnapshot | None = None,
            project_dir: str,
    ) -> TelegramGroupResponseDecision:
        if not cls._is_group_message(message):
            return TelegramGroupResponseDecision(should_respond=True, reason="non_group")

        if message.metadata.get("telegram_system_event") == "bot_added_to_group":
            return TelegramGroupResponseDecision(should_respond=True, reason="system_event")

        normalized_text = cls._normalize_message_text(message)
        if cls._targets_other_bot(message, normalized_text):
            return TelegramGroupResponseDecision(should_respond=False, reason="other_bot")

        if cls._targets_other_command(message):
            return TelegramGroupResponseDecision(should_respond=False, reason="other_command")

        if bool(message.metadata.get("telegram_mentions_bot")):
            return TelegramGroupResponseDecision(should_respond=True, reason="explicit_mention")

        if cls._mentions_we0_by_name(normalized_text):
            return TelegramGroupResponseDecision(should_respond=True, reason="name_mention")

        if bool(message.metadata.get("telegram_reply_to_bot")):
            return TelegramGroupResponseDecision(should_respond=True, reason="reply_to_bot")

        if cls._looks_like_distress_signal(normalized_text):
            return TelegramGroupResponseDecision(should_respond=True, reason="distress_signal")

        if cls._looks_like_celebration_signal(normalized_text):
            return TelegramGroupResponseDecision(should_respond=True, reason="celebration_signal")

        if cls._looks_trivial_ack(normalized_text) and not message.attachments:
            return TelegramGroupResponseDecision(should_respond=False, reason="trivial_ack")

        return await cls._classify(
            message=message,
            normalized_text=normalized_text,
            recent_messages=recent_messages,
            recent_bot_reply=cls._recent_bot_reply(last_bot_reply_at),
            room_snapshot=room_snapshot,
            project_dir=project_dir,
        )

    @classmethod
    def should_auto_continue_after_recent_reply(
            cls,
            *,
            message: IMInboundMessage,
            last_bot_reply_at: float,
    ) -> bool:
        if not cls._is_group_message(message):
            return False
        if not cls._recent_bot_reply(last_bot_reply_at):
            return False
        normalized_text = cls._normalize_message_text(message)
        if cls._targets_other_bot(message, normalized_text):
            return False
        if cls._targets_other_command(message):
            return False
        return True

    @classmethod
    async def _classify(
            cls,
            *,
            message: IMInboundMessage,
            normalized_text: str,
            recent_messages: list[dict[str, object]],
            recent_bot_reply: bool,
            room_snapshot: TelegramGroupRoomStateSnapshot | None,
            project_dir: str,
    ) -> TelegramGroupResponseDecision:
        try:
            provider_id, model_id = We0ToolModelResolver.resolve_profile()
        except Exception:
            return TelegramGroupResponseDecision(
                should_respond=False,
                reason="model_unavailable",
                used_classifier=True,
            )

        try:
            prompt = await cls._build_prompt(
                message=message,
                normalized_text=normalized_text,
                recent_messages=recent_messages,
                recent_bot_reply=recent_bot_reply,
                room_snapshot=room_snapshot,
            )
            user_content = cls._build_user_content(
                prompt=prompt,
                message=message,
            )
            raw = await completion(CompletionInput(
                provider_id=provider_id,
                model_id=model_id,
                system=[We0IMRuntimePrompts.group_response_gate_system_prompt()],
                messages=[{"role": "user", "content": user_content}],
                temperature=0.0,
                max_tokens=32,
            ))
            answer = raw.strip().upper()
            should_respond = answer.startswith("YES")
            if not should_respond:
                settings = await TelegramGroupSettingsStorage.resolve(message.conversation.chat_id)
                if settings.random_boost_rate > 0 and random.random() < settings.random_boost_rate:
                    return TelegramGroupResponseDecision(
                        should_respond=True,
                        reason="classifier_random_boost",
                        used_classifier=True,
                    )
            return TelegramGroupResponseDecision(
                should_respond=should_respond,
                reason="classifier_yes" if should_respond else "classifier_no",
                used_classifier=True,
            )
        except Exception as exc:
            logger.warning("[TelegramGroupResponseGate] classification failed: {}", exc)
            return TelegramGroupResponseDecision(
                should_respond=False,
                reason="classifier_error",
                used_classifier=True,
            )

    @classmethod
    async def _build_prompt(
            cls,
            *,
            message: IMInboundMessage,
            normalized_text: str,
            recent_messages: list[dict[str, object]],
            recent_bot_reply: bool,
            room_snapshot: TelegramGroupRoomStateSnapshot | None = None,
    ) -> str:
        group_info = await GroupLogStorage.describe(message.conversation.chat_id)
        member_count = None
        if group_info is not None:
            member_count = (
                group_info.member_count
                if group_info.member_count is not None
                else (len(group_info.members) + 1 if group_info.members else None)
            )

        small_group_note = ""
        if member_count is not None:
            if member_count <= 5:
                small_group_note = (
                    f"\nThis is a small group ({member_count} members including We0). "
                    "Be more willing to respond."
                )
            else:
                small_group_note = f"\nThis group has about {member_count} members."

        mood_note = await cls._render_mood_note(message.conversation.chat_id)
        reply_note = ""
        if bool(message.metadata.get("telegram_reply_to_human")):
            reply_note = (
                "\nNote: This message replies to another human, not We0. "
                "It may be two humans talking to each other, or someone may be showing We0 "
                "that message. Look carefully."
            )

        attachment_note = ""
        recent_context_attachments = cls._recent_context_attachments(message)
        if message.attachments:
            attachment_hint = TelegramAttachmentSemantics.attachment_hint(message.attachments)
            attachment_note = (
                f"\nAttachment count: {len(message.attachments)}."
                + (f" Current message includes {attachment_hint}." if attachment_hint else "")
                + " Interesting photos, screenshots, or files can be worth responding to."
            )
        elif message.metadata.get("telegram_sticker_emoji"):
            attachment_note = (
                f"\nSticker emoji: {message.metadata.get('telegram_sticker_emoji')}."
            )
        elif recent_context_attachments:
            attachment_note = (
                "\nRelevant recent group image context is attached below as room context. "
                "Use it only to understand what this message may be referring to."
            )

        recent_history = cls._render_recent_history_context(
            recent_messages=recent_messages,
            inbound_sender=message.sender_name or message.sender_id or "Unknown",
            inbound_text=normalized_text,
        )
        recent_media = cls._render_recent_media_context(recent_messages=recent_messages)
        recent_reply_note = cls._build_recent_reply_note(
            recent_bot_reply=recent_bot_reply,
            last_speaker_is_we0=recent_history.last_speaker_is_we0,
            current_sender_recent_streak=recent_history.current_sender_recent_streak,
        )
        room_state_note = cls._build_room_state_note(room_snapshot=room_snapshot)
        current_text = normalized_text or "[attachment]"

        if recent_history.rendered_history:
            return (
                f"Recent group chat:\n{recent_history.rendered_history}\n\n"
                f"New message from {message.sender_name or message.sender_id}: "
                f"\"{current_text}\""
                f"{small_group_note}{mood_note}{reply_note}{recent_reply_note}{room_state_note}{attachment_note}"
                f"{recent_media.rendered_media}\n\n"
                "Should We0 respond? Consider:\n"
                "1. Is it directed at her by name, mention, reply, or context?\n"
                "2. Is someone continuing an ongoing conversation with We0? If We0 was just part of this thread, they may still be talking to her.\n"
                "3. Are two humans talking to each other instead, especially via replies or @mentions?\n"
                "4. Is it a question, debatable claim, or problem We0 can genuinely help with?\n"
                "5. Is the topic interesting enough that We0 could add a real opinion, joke, comfort, celebration, or insight?\n"
                "6. Would a real friend naturally chime in, or would it feel like butting in?\n"
                "7. If We0 just replied very recently, would another message now feel spammy?\n"
                "Answer YES or NO only."
            )
        return (
            f"In a Telegram group chat, someone wrote: \"{current_text}\""
            f"{small_group_note}{mood_note}{reply_note}{recent_reply_note}{room_state_note}{attachment_note}"
            f"{recent_media.rendered_media}\n\n"
            "Should We0 respond? Answer YES if it is directed at her, it continues a thread "
            "involving her, or she can add real value with an opinion, insight, comfort, celebration, or help. "
            "When in doubt, lean YES. Otherwise answer NO."
        )

    @classmethod
    async def _render_mood_note(cls, chat_id: str) -> str:
        try:
            blend = await EmotionStorage.get_blended_state(context_key=chat_id)
        except Exception:
            return ""
        energy = blend.base.energy
        valence = blend.context.valence if blend.context is not None else blend.base.valence
        mood = blend.context.mood if blend.context is not None else blend.base.mood
        if energy <= 3 or valence <= 3:
            return (
                f"\nWe0's current mood: {mood} "
                f"(energy: {energy}/10, valence: {valence}/10). "
                "She is less likely to jump into casual chatter, but will still respond if "
                "directly addressed or genuinely helpful."
            )
        if energy >= 7 or valence >= 7:
            return (
                f"\nWe0's current mood: {mood} "
                f"(energy: {energy}/10, valence: {valence}/10). "
                "She is more willing to join lively conversation naturally."
            )
        return ""

    @classmethod
    def _render_recent_history_context(
            cls,
            *,
            recent_messages: list[dict[str, object]],
            inbound_sender: str,
            inbound_text: str,
    ) -> TelegramGroupRecentHistoryContext:
        parsed = cls._parse_recent_history_messages(recent_messages)
        parsed = cls._strip_current_inbound_message(
            parsed=parsed,
            inbound_sender=inbound_sender,
            inbound_text=inbound_text,
        )
        last_speaker_is_we0 = bool(parsed and parsed[-1].is_bot)
        current_sender_recent_streak = cls._current_sender_recent_streak(
            parsed=parsed,
            inbound_sender=inbound_sender,
        )

        lines: list[str] = []
        budget = 0
        for item in reversed(parsed):
            rendered = item.render()
            if budget + len(rendered) > cls._RECENT_HISTORY_CHAR_LIMIT:
                break
            lines.insert(0, rendered)
            budget += len(rendered)
        return TelegramGroupRecentHistoryContext(
            rendered_history="\n".join(lines),
            last_speaker_is_we0=last_speaker_is_we0,
            current_sender_recent_streak=current_sender_recent_streak,
        )

    @classmethod
    def _render_recent_media_context(
            cls,
            *,
            recent_messages: list[dict[str, object]],
    ) -> TelegramGroupRecentMediaContext:
        items: list[str] = []
        for raw in recent_messages[-10:]:
            if not cls._is_interpreted_media_summary_payload(raw):
                continue
            text = str(raw.get("text") or "").strip()
            items.append(text)
        if not items:
            return TelegramGroupRecentMediaContext()
        return TelegramGroupRecentMediaContext(
            rendered_media="\nRecent interpreted media context:\n" + "\n".join(f"- {item}" for item in items[-3:]),
        )

    @classmethod
    def _parse_recent_history_messages(
            cls,
            recent_messages: list[dict[str, object]],
    ) -> list[TelegramGroupHistoryMessage]:
        parsed: list[TelegramGroupHistoryMessage] = []
        for raw in recent_messages:
            if cls._is_interpreted_media_summary_payload(raw):
                continue
            try:
                parsed.append(TelegramGroupHistoryMessage.model_validate(raw))
            except Exception:
                continue
        return parsed

    @staticmethod
    def _is_interpreted_media_summary_payload(raw: dict[str, object] | object) -> bool:
        if not isinstance(raw, dict):
            return False
        payload = cast(dict[str, object], raw)
        sender = str(payload.get("from") or "").strip()
        text = " ".join(str(payload.get("text") or "").split()).strip()
        if sender != "System":
            return False
        return text.startswith("🖼 ") or text.startswith("🎬 ")

    @classmethod
    def _strip_current_inbound_message(
            cls,
            *,
            parsed: list[TelegramGroupHistoryMessage],
            inbound_sender: str,
            inbound_text: str,
    ) -> list[TelegramGroupHistoryMessage]:
        if not parsed or parsed[-1].is_bot:
            return parsed
        last_message = parsed[-1]
        if (
                last_message.sender_name == inbound_sender
                and cls._collapse_spaces(last_message.text) == cls._collapse_spaces(inbound_text)
        ):
            return parsed[:-1]
        return parsed

    @staticmethod
    def _build_recent_reply_note(
            *,
            recent_bot_reply: bool,
            last_speaker_is_we0: bool,
            current_sender_recent_streak: int,
    ) -> str:
        if not recent_bot_reply:
            return ""
        streak_suffix = ""
        if current_sender_recent_streak >= 2:
            streak_suffix = (
                f" This same person has already sent {current_sender_recent_streak} consecutive message(s) "
                "since We0 last spoke, which is strong continuation pressure."
            )
        if last_speaker_is_we0:
            return (
                "\nWe0 replied recently and was the LAST speaker before this message. "
                "This person is very likely responding to We0"
                f" — lean YES unless it is completely unrelated.{streak_suffix}"
            )
        return (
            "\nWe0 replied recently (<2min). Avoid replying to unrelated messages to prevent spamming, "
            f"but still respond if the conversation involves We0 or she can add value.{streak_suffix}"
        )

    @staticmethod
    def _build_room_state_note(
            *,
            room_snapshot: TelegramGroupRoomStateSnapshot | None,
    ) -> str:
        if room_snapshot is None:
            return ""

        notes: list[str] = []
        if room_snapshot.skipped_count >= 3:
            notes.append(
                f"We0 has already stayed quiet through about {room_snapshot.skipped_count} recent message(s) here."
            )
        if room_snapshot.minutes_since_last_bot_reply is not None and room_snapshot.minutes_since_last_bot_reply >= 10:
            notes.append(
                f"It has been about {room_snapshot.minutes_since_last_bot_reply} minute(s) since We0 last spoke, so a natural reply now will not feel like crowding."
            )
        if room_snapshot.minutes_since_last_message is not None and room_snapshot.minutes_since_last_message >= 30:
            notes.append(
                f"The room had been quiet for about {room_snapshot.minutes_since_last_message} minute(s) before this message."
            )
        if not notes:
            return ""
        return "\nRoom-state note: " + " ".join(notes)

    @classmethod
    def _build_user_content(
            cls,
            *,
            prompt: str,
            message: IMInboundMessage,
    ) -> str | list[dict[str, object]]:
        image_blocks = TelegramAttachmentSemantics.image_content_blocks(message.attachments)
        if not image_blocks:
            image_blocks = TelegramAttachmentSemantics.image_content_blocks(
                cls._recent_context_attachments(message)
            )
        if not image_blocks:
            return prompt
        return [
            *image_blocks,
            {"type": "text", "text": prompt},
        ]

    @staticmethod
    def _recent_context_attachments(message: IMInboundMessage) -> list[IMAttachment]:
        raw = message.metadata.get("telegram_recent_context_attachments")
        if not isinstance(raw, list):
            return []
        attachments: list[IMAttachment] = []
        for item in raw:
            try:
                attachments.append(IMAttachment.model_validate(item))
            except Exception:
                continue
        return attachments

    @classmethod
    def _targets_other_bot(cls, message: IMInboundMessage, normalized_text: str) -> bool:
        if bool(message.metadata.get("telegram_reply_to_other_bot")):
            return True
        if bool(message.metadata.get("telegram_mentions_bot")) or bool(message.metadata.get("telegram_reply_to_bot")):
            return False
        lowered = normalized_text.lower()
        return any(
            re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", lowered)
            for name in cls._OTHER_BOT_NAMES
        )

    @staticmethod
    def _targets_other_command(message: IMInboundMessage) -> bool:
        text = str(message.text or "").strip()
        if not text.startswith("/"):
            return False
        return not bool(message.metadata.get("telegram_command_targeted"))

    @classmethod
    def _looks_trivial_ack(cls, normalized_text: str) -> bool:
        return bool(cls._TRIVIAL_ACK_RE.fullmatch(normalized_text))

    @classmethod
    def _looks_like_distress_signal(cls, normalized_text: str) -> bool:
        if not normalized_text or len(normalized_text) > 160:
            return False
        return bool(cls._DISTRESS_SIGNAL_RE.search(normalized_text))

    @classmethod
    def _looks_like_celebration_signal(cls, normalized_text: str) -> bool:
        if not normalized_text or len(normalized_text) > 160:
            return False
        return bool(cls._CELEBRATION_SIGNAL_RE.search(normalized_text))

    @staticmethod
    def _normalize_message_text(message: IMInboundMessage) -> str:
        text = str(message.text or "").strip()
        if text and message.attachments:
            return TelegramGroupResponseGate._collapse_spaces(
                f"{text} {TelegramAttachmentSemantics.attachment_hint(message.attachments)}"
            )
        if text:
            return TelegramGroupResponseGate._collapse_spaces(text)
        if message.attachments:
            return TelegramAttachmentSemantics.attachment_hint(message.attachments)
        sticker = str(message.metadata.get("telegram_sticker_emoji") or "").strip()
        return sticker or "[attachment]"

    @staticmethod
    def _collapse_spaces(value: str) -> str:
        return " ".join(value.split()).strip()

    @staticmethod
    def _recent_bot_reply(last_bot_reply_at: float) -> bool:
        return last_bot_reply_at > 0 and (time.time() - last_bot_reply_at) < TelegramGroupResponseGate._RECENT_REPLY_WINDOW_SECONDS

    @classmethod
    def _current_sender_recent_streak(
            cls,
            *,
            parsed: list[TelegramGroupHistoryMessage],
            inbound_sender: str,
    ) -> int:
        normalized_sender = cls._collapse_spaces(inbound_sender)
        streak = 1
        for item in reversed(parsed):
            if item.is_bot:
                break
            if cls._collapse_spaces(item.sender_name) != normalized_sender:
                break
            streak += 1
        return streak

    @classmethod
    def _mentions_we0_by_name(cls, normalized_text: str) -> bool:
        return bool(cls._WE0_NAME_RE.search(normalized_text))

    @staticmethod
    def _is_group_message(message: IMInboundMessage) -> bool:
        chat_type = str(message.metadata.get("telegram_chat_type") or "").strip().lower()
        return message.conversation.platform == "telegram" and chat_type in {"group", "supergroup"}

    @staticmethod
    def _system_prompt() -> str:
        return We0IMRuntimePrompts.group_response_gate_system_prompt()
