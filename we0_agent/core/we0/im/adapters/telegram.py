from __future__ import annotations

import asyncio
from dataclasses import dataclass
import importlib
import mimetypes
import os
import random
import re
import secrets
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from we0_agent.common.constants.constants import Constants
from we0_agent.core.we0.im.base import BaseIMChannel
from we0_agent.core.we0.im.config import TelegramIMConfig
from we0_agent.core.we0.im.models import (
    IMAction,
    IMAttachment,
    IMConversationRef,
    IMInboundMessage,
    IMOutboundMessage,
    IMSendResult,
)
from we0_agent.core.we0.im.telegram_outbound_plane import TelegramOutboundPlane
from we0_agent.core.we0.im.telegram_commands import TelegramCommandSpec
from we0_agent.core.we0.im.telegram_profile_config import (
    TelegramChannelAccessConfig,
    TelegramChannelAccessPendingEntry,
    TelegramChannelProfileConfigLoader,
    TelegramReactionSupport,
)

if TYPE_CHECKING:
    import httpx

_CALLBACK_PREFIX = "im:"
_CALLBACK_LIMIT_BYTES = 64
_FILENAME_SANITIZER = re.compile(r"[^A-Za-z0-9._-]+")
_GROUP_CHAT_TYPES = {"group", "supergroup"}
_COMMAND_PATTERN = re.compile(
    r"^/(?P<name>[A-Za-z0-9_]+)(?:@(?P<username>[A-Za-z0-9_]+))?(?:\s+(?P<args>.*))?$",
    re.DOTALL,
)
_SECRET_REDACTION_PATTERNS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(sk-[A-Za-z0-9]{20,})\b"), 5),
    (re.compile(r"\b(AIzaSy[A-Za-z0-9_-]{30,})\b"), 8),
    (re.compile(r"\b(ghp_[A-Za-z0-9]{30,})\b"), 6),
    (re.compile(r"\b(key-[A-Za-z0-9]{20,})\b"), 6),
    (re.compile(r"\b(xai-[A-Za-z0-9]{20,})\b"), 6),
    (re.compile(r"\b(sk-ant-[A-Za-z0-9-]{20,})\b"), 9),
    (re.compile(r"\b(sk-proj-[A-Za-z0-9-]{20,})\b"), 10),
)


@dataclass(slots=True)
class _BufferedTelegramMediaGroup:
    messages: list[IMInboundMessage]


@dataclass(slots=True)
class _TelegramReplyContextSnapshot:
    text: str | None = None
    attachments: list[IMAttachment] | None = None


@dataclass(frozen=True, slots=True)
class _TelegramUploadTarget:
    method: str
    field_name: str
    action: str


@dataclass(frozen=True, slots=True)
class _TelegramTextSendPlan:
    chunks: list[str]
    use_inter_chunk_delay: bool = False


@dataclass(frozen=True, slots=True)
class _TelegramAccessDecision:
    allow: bool
    pairing_code: str | None = None
    force_mention: bool = False
    ack_reaction: str | None = None


class TelegramIMChannel(BaseIMChannel):
    """Telegram Bot API adapter using long polling."""

    name = "telegram"
    display_name = "Telegram"
    _MEDIA_GROUP_DEBOUNCE_SECONDS = 0.8
    _RECENT_TEXT_DEDUP_TTL_SECONDS = 30.0
    _HEALTH_CHECK_INTERVAL_SECONDS = 30.0
    _MAX_POLL_BACKOFF_SECONDS = 60.0
    _PAIRING_CODE_TTL_SECONDS = 900.0
    _PAIRING_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

    def __init__(self, config: TelegramIMConfig) -> None:
        super().__init__()
        self.config = config
        self._client: Any | None = None
        self._poll_task: asyncio.Task[Any] | None = None
        self._health_check_task: asyncio.Task[Any] | None = None
        self._offset = 0
        self._allowed_chat_ids = {str(item).strip() for item in config.allowed_chat_ids if str(item).strip()}
        self._allowed_user_ids = {str(item).strip() for item in config.allowed_user_ids if str(item).strip()}
        media_dir = str(config.media_dir).strip() or Constants.PathConstants.we0_telegram_media_path
        self._media_dir = Path(media_dir).expanduser().resolve()
        self._bot_user_id: str | None = None
        self._bot_username: str | None = None
        self._command_specs: list[TelegramCommandSpec] = []
        self._pending_media_groups: dict[tuple[str, str], _BufferedTelegramMediaGroup] = {}
        self._media_group_tasks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._recently_sent_messages: dict[str, float] = {}
        self._poll_consecutive_errors = 0
        self._fatal_poll_error: BaseException | None = None
        self._fatal_poll_future: asyncio.Future[None] | None = None

    @classmethod
    def from_config(cls, config: TelegramIMConfig | dict[str, Any]) -> "TelegramIMChannel":
        parsed = config if isinstance(config, TelegramIMConfig) else TelegramIMConfig.model_validate(config)
        return cls(parsed)

    def supports_live_text_drafts(self) -> bool:
        return True

    async def start(self) -> None:
        if self._running:
            return

        httpx = _require_httpx()
        self._client = httpx.AsyncClient(**self._client_kwargs(httpx))
        self._running = True
        self._fatal_poll_error = None
        self._fatal_poll_future = asyncio.get_running_loop().create_future()
        logger.info(
            "Telegram HTTP client configured trust_env={} proxy={}",
            self.config.trust_env,
            self._proxy_label(),
        )
        await self._load_bot_identity()
        if self.config.register_commands and self._command_specs:
            await self._sync_commands()

        if self.config.drop_pending_updates:
            await self._call("deleteWebhook", {"drop_pending_updates": True})

        self._poll_consecutive_errors = 0
        self._start_poll_loop()
        self._start_health_check_loop()

    async def stop(self) -> None:
        self._running = False

        if self._poll_task is not None:
            self._poll_task.cancel()
            await asyncio.gather(self._poll_task, return_exceptions=True)
            self._poll_task = None
        if self._health_check_task is not None:
            self._health_check_task.cancel()
            await asyncio.gather(self._health_check_task, return_exceptions=True)
            self._health_check_task = None

        await self._drain_tasks(cancel=True)
        for task in self._media_group_tasks.values():
            task.cancel()
        self._media_group_tasks.clear()
        self._pending_media_groups.clear()
        self._poll_consecutive_errors = 0
        if self._fatal_poll_future is not None and not self._fatal_poll_future.done():
            self._fatal_poll_future.cancel()
        self._fatal_poll_future = None

        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._bot_user_id = None
        self._bot_username = None

    async def send(self, message: IMOutboundMessage) -> IMSendResult:
        async with TelegramOutboundPlane.conversation_lane(message.conversation):
            metadata = dict(message.metadata or {})
            sent_message_ids: list[str] = []
            await self._send_chat_action(
                message.conversation,
                action=str(metadata.get("telegram_chat_action") or "").strip() or None,
            )
            await self._send_reaction(
                message,
                emoji=str(metadata.get("telegram_reaction") or "").strip() or None,
            )
            await self._send_sticker(
                message.conversation,
                sticker_file_id=str(metadata.get("telegram_sticker_file_id") or "").strip() or None,
                reply_to_message_id=message.reply_to_message_id,
            )

            text = (message.text or "").strip()
            if text:
                text = self._redact_delivery_secrets(text)
                access = self._load_profile_access_config()
                plain_text_only = (
                    not message.attachments
                    and not message.actions
                    and not any(
                        str(metadata.get(key) or "").strip()
                        for key in ("telegram_chat_action", "telegram_reaction", "telegram_sticker_file_id")
                    )
                )
                if plain_text_only and self._should_skip_duplicate_text(
                    chat_id=message.conversation.chat_id,
                    text=text,
                ):
                    return IMSendResult(message_ids=sent_message_ids)
                plan = (
                    self._build_text_send_plan(text, access=access)
                    if plain_text_only
                    else _TelegramTextSendPlan(chunks=_chunk_text(text, limit=self._text_chunk_limit(access)))
                )
                reply_mode = self._reply_to_mode(access)
                for index, chunk in enumerate(plan.chunks):
                    payload: dict[str, Any] = {
                        "chat_id": _telegram_scalar(message.conversation.chat_id),
                        "text": chunk,
                    }
                    if message.conversation.thread_id:
                        payload["message_thread_id"] = _telegram_scalar(message.conversation.thread_id)
                    if self._should_attach_reply_to_chunk(
                        reply_mode=reply_mode,
                        chunk_index=index,
                        reply_to_message_id=message.reply_to_message_id,
                    ):
                        reply_to_message_id = str(message.reply_to_message_id or "").strip()
                        payload["reply_to_message_id"] = _telegram_scalar(reply_to_message_id)
                    if index == 0:
                        markup = self._build_reply_markup(message.actions)
                        if markup:
                            payload["reply_markup"] = markup
                    result = await self._call("sendMessage", payload)
                    _append_message_id(sent_message_ids, result)
                    if plan.use_inter_chunk_delay and index < len(plan.chunks) - 1:
                        await asyncio.sleep(_paragraph_split_delay_seconds())

            if message.attachments:
                sent_message_ids.extend(await self._send_attachments(
                    message.conversation,
                    attachments=message.attachments,
                    reply_to_message_id=message.reply_to_message_id if not text else None,
                ))
                return IMSendResult(message_ids=sent_message_ids)

            if not text:
                return IMSendResult(message_ids=sent_message_ids)

            return IMSendResult(message_ids=sent_message_ids)

    def _should_skip_duplicate_text(self, *, chat_id: str, text: str) -> bool:
        now = time.time()
        self._cleanup_recently_sent_messages(now)
        dedup_key = f"{chat_id}:{text[:100]}"
        previous = self._recently_sent_messages.get(dedup_key)
        if previous is not None and now - previous < self._RECENT_TEXT_DEDUP_TTL_SECONDS:
            logger.debug(
                "Skip duplicate Telegram text reply chat_id={} preview={}",
                chat_id,
                text[:50],
            )
            return True
        self._recently_sent_messages[dedup_key] = now
        return False

    def _cleanup_recently_sent_messages(self, now: float) -> None:
        expired = [
            key
            for key, timestamp in self._recently_sent_messages.items()
            if now - timestamp >= self._RECENT_TEXT_DEDUP_TTL_SECONDS
        ]
        for key in expired:
            self._recently_sent_messages.pop(key, None)

    def _build_text_send_plan(
            self,
            text: str,
            *,
            access: TelegramChannelAccessConfig | None,
    ) -> _TelegramTextSendPlan:
        normalized = text.strip()
        limit = self._text_chunk_limit(access)
        if len(normalized) > 200:
            paragraphs = [part.strip() for part in re.split(r"\n\n+", normalized) if part.strip()]
            if 2 <= len(paragraphs) <= 3:
                return _TelegramTextSendPlan(chunks=paragraphs, use_inter_chunk_delay=True)
        return _TelegramTextSendPlan(
            chunks=_chunk_text(
                normalized,
                limit=limit,
                prefer_newline=self._chunk_mode(access) == "newline",
            )
        )

    @staticmethod
    def _text_chunk_limit(access: TelegramChannelAccessConfig | None) -> int:
        if access is None:
            return 4000
        return max(1, min(int(access.text_chunk_limit), 4000))

    @staticmethod
    def _chunk_mode(access: TelegramChannelAccessConfig | None) -> str:
        if access is None:
            return "newline"
        return "length" if access.chunk_mode == "length" else "newline"

    @staticmethod
    def _reply_to_mode(access: TelegramChannelAccessConfig | None) -> str:
        if access is None:
            return "first"
        if access.reply_to_mode in {"off", "all"}:
            return access.reply_to_mode
        return "first"

    @staticmethod
    def _should_attach_reply_to_chunk(
            *,
            reply_mode: str,
            chunk_index: int,
            reply_to_message_id: str | None,
    ) -> bool:
        if not reply_to_message_id:
            return False
        if reply_mode == "off":
            return False
        if reply_mode == "all":
            return True
        return chunk_index == 0

    @staticmethod
    def _redact_delivery_secrets(text: str) -> str:
        redacted = text
        for pattern, prefix_length in _SECRET_REDACTION_PATTERNS:
            redacted = pattern.sub(
                lambda match: _mask_secret_token(match.group(0), prefix_length=prefix_length),
                redacted,
            )
        return redacted

    async def delete_messages(
            self,
            conversation: IMConversationRef,
            message_ids: list[str],
    ) -> int:
        async with TelegramOutboundPlane.conversation_lane(conversation):
            deleted = 0
            for message_id in _unique_message_ids(message_ids):
                try:
                    await self._call("deleteMessage", {
                        "chat_id": _telegram_scalar(conversation.chat_id),
                        "message_id": _telegram_scalar(message_id),
                    })
                    deleted += 1
                except Exception as exc:
                    logger.debug(f"Telegram delete message failed: {exc}")
            return deleted

    async def _send_chat_action(
            self,
            conversation: IMConversationRef,
            *,
            action: str | None,
    ) -> None:
        if not action:
            return
        payload: dict[str, Any] = {
            "chat_id": _telegram_scalar(conversation.chat_id),
            "action": action,
        }
        if conversation.thread_id:
            payload["message_thread_id"] = _telegram_scalar(conversation.thread_id)
        try:
            await self._call("sendChatAction", payload)
        except Exception as exc:
            logger.debug(f"Telegram chat action failed: {exc}")

    async def _send_reaction(
            self,
            message: IMOutboundMessage,
            *,
            emoji: str | None,
    ) -> None:
        normalized_emoji = TelegramReactionSupport.normalize(emoji)
        if not normalized_emoji or not message.reply_to_message_id:
            if emoji and not normalized_emoji:
                logger.debug(
                    "Skip unsupported Telegram reaction chat_id={} message_id={} emoji={}",
                    message.conversation.chat_id,
                    message.reply_to_message_id,
                    emoji,
                )
            return
        try:
            await self._call("setMessageReaction", {
                "chat_id": _telegram_scalar(message.conversation.chat_id),
                "message_id": _telegram_scalar(message.reply_to_message_id),
                "reaction": [{"type": "emoji", "emoji": normalized_emoji}],
                "is_big": False,
            })
        except Exception as exc:
            logger.debug(
                "Telegram reaction failed chat_id={} message_id={} emoji={} error={}",
                message.conversation.chat_id,
                message.reply_to_message_id,
                normalized_emoji,
                exc,
            )

    async def _send_sticker(
            self,
            conversation: IMConversationRef,
            *,
            sticker_file_id: str | None,
            reply_to_message_id: str | None,
    ) -> None:
        if not sticker_file_id:
            return
        payload: dict[str, Any] = {
            "chat_id": _telegram_scalar(conversation.chat_id),
            "sticker": sticker_file_id,
        }
        if conversation.thread_id:
            payload["message_thread_id"] = _telegram_scalar(conversation.thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = _telegram_scalar(reply_to_message_id)
        try:
            await self._call("sendSticker", payload)
        except Exception as exc:
            logger.debug(f"Telegram sticker send failed: {exc}")

    async def _send_attachments(
            self,
            conversation: IMConversationRef,
            *,
            attachments: list[IMAttachment],
            reply_to_message_id: str | None,
    ) -> list[str]:
        message_ids: list[str] = []
        for index, attachment in enumerate(attachments):
            message_id = await self._send_attachment(
                conversation,
                attachment=attachment,
                reply_to_message_id=reply_to_message_id if index == 0 else None,
            )
            if message_id:
                message_ids.append(message_id)
        return message_ids

    async def _send_attachment(
            self,
            conversation: IMConversationRef,
            *,
            attachment: IMAttachment,
            reply_to_message_id: str | None,
    ) -> str | None:
        path = Path(attachment.path).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"attachment not found: {path}")

        target = self._telegram_upload_target(attachment)
        payload: dict[str, Any] = {
            "chat_id": _telegram_scalar(conversation.chat_id),
        }
        if conversation.thread_id:
            payload["message_thread_id"] = _telegram_scalar(conversation.thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = _telegram_scalar(reply_to_message_id)

        await self._send_chat_action(conversation, action=target.action)
        result = await self._call_upload(
            target.method,
            payload=payload,
            field_name=target.field_name,
            attachment=attachment,
            path=path,
        )
        return _extract_message_id(result)

    async def _call_upload(
            self,
            method: str,
            *,
            payload: dict[str, Any],
            field_name: str,
            attachment: IMAttachment,
            path: Path,
    ) -> Any:
        client = self._require_client()
        httpx = _require_httpx()
        try:
            with path.open("rb") as handle:
                response = await client.post(
                    self._api_url(method),
                    data=payload,
                    files={
                        field_name: (
                            attachment.filename or path.name,
                            handle,
                            attachment.mime or "application/octet-stream",
                        )
                    },
                )
        except httpx.ConnectError as exc:
            raise RuntimeError(self._connect_error_message(method)) from exc

        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            description = data.get("description") or "unknown Telegram API error"
            raise RuntimeError(f"Telegram {method} failed: {description}")
        return data.get("result")

    @staticmethod
    def _telegram_upload_target(attachment: IMAttachment) -> _TelegramUploadTarget:
        if attachment.kind == "image":
            return _TelegramUploadTarget(method="sendPhoto", field_name="photo", action="upload_photo")
        if attachment.kind == "voice":
            return _TelegramUploadTarget(method="sendVoice", field_name="voice", action="upload_voice")
        if attachment.kind == "audio":
            return _TelegramUploadTarget(method="sendAudio", field_name="audio", action="upload_document")
        if attachment.kind == "video":
            return _TelegramUploadTarget(method="sendVideo", field_name="video", action="upload_video")
        return _TelegramUploadTarget(method="sendDocument", field_name="document", action="upload_document")

    def set_commands(self, commands: list[TelegramCommandSpec]) -> None:
        self._command_specs = list(commands)

    def _start_poll_loop(self) -> None:
        if self._poll_task is not None and not self._poll_task.done():
            return
        self._poll_task = self._spawn(self._poll_loop(), name="telegram-im-poll")

    def _start_health_check_loop(self) -> None:
        if self._health_check_task is not None and not self._health_check_task.done():
            return
        self._health_check_task = self._spawn(
            self._health_check_loop(),
            name="telegram-im-health-check",
        )

    def _poll_loop_alive(self) -> bool:
        return self._poll_task is not None and not self._poll_task.done()

    async def _health_check_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._HEALTH_CHECK_INTERVAL_SECONDS)
            if not self._running:
                break
            if self._fatal_poll_error is not None:
                break
            if self._poll_loop_alive():
                continue
            logger.warning("Telegram poll loop died unexpectedly; restarting")
            self._start_poll_loop()

    @classmethod
    def _poll_backoff_seconds(cls, *, base_delay: float, consecutive_errors: int) -> float:
        exponent = max(consecutive_errors - 1, 0)
        return min(base_delay * (2 ** exponent), cls._MAX_POLL_BACKOFF_SECONDS)

    async def _poll_loop(self) -> None:
        while self._running:
            try:
                updates = await self._call("getUpdates", {
                    "offset": self._offset,
                    "timeout": self.config.polling.timeout_seconds,
                    "allowed_updates": ["message", "callback_query", "message_reaction"],
                })
                if not isinstance(updates, list):
                    raise RuntimeError("Telegram getUpdates returned a non-list payload")
                self._poll_consecutive_errors = 0
                for update in updates:
                    update_id = int(update.get("update_id", 0))
                    if update_id >= self._offset:
                        self._offset = update_id + 1
                    inbound = await self._normalize_update(update)
                    if inbound is None:
                        continue
                    inbound = await self._apply_access_policy(inbound)
                    if inbound is None:
                        continue
                    if self._queue_media_group_if_needed(inbound):
                        continue
                    self._spawn(
                        self.publish_inbound(inbound),
                        name=f"telegram-im-msg-{inbound.message_id or update_id}",
                    )
            except asyncio.CancelledError:
                raise
            except TelegramPollingConflictError as exc:
                self._fatal_poll_error = exc
                if self._fatal_poll_future is not None and not self._fatal_poll_future.done():
                    self._fatal_poll_future.set_exception(exc)
                self._running = False
                logger.error(
                    "Telegram polling conflict detected; another bot instance is already using this token. "
                    "Stopping this instance. error={}",
                    exc,
                )
                break
            except Exception as exc:
                self._poll_consecutive_errors += 1
                delay_seconds = self._poll_backoff_seconds(
                    base_delay=self.config.polling.reconnect_delay_seconds,
                    consecutive_errors=self._poll_consecutive_errors,
                )
                logger.warning(
                    "Telegram poll loop error attempt={} retry_in={}s error={}",
                    self._poll_consecutive_errors,
                    delay_seconds,
                    exc,
                )
                await asyncio.sleep(delay_seconds)

    async def wait_until_fatal(self) -> None:
        future = self._fatal_poll_future
        if future is None:
            future = asyncio.get_running_loop().create_future()
            self._fatal_poll_future = future
        await future

    async def _apply_access_policy(self, inbound: IMInboundMessage) -> IMInboundMessage | None:
        access = self._load_profile_access_config()
        if access is None:
            return inbound if self._is_allowed(inbound) else None

        decision = await self._evaluate_profile_access(inbound, access)
        if not decision.allow:
            if decision.pairing_code is not None:
                await self._send_pairing_code(inbound, decision.pairing_code)
            return None
        updated = inbound
        if decision.force_mention:
            metadata = dict(inbound.metadata)
            metadata["telegram_mentions_bot"] = True
            updated = inbound.model_copy(update={"metadata": metadata})
        if decision.ack_reaction:
            await self._send_ack_reaction(updated, decision.ack_reaction)
        return updated

    async def _normalize_update(self, update: dict[str, Any]) -> IMInboundMessage | None:
        if "callback_query" in update:
            query = update["callback_query"]
            source_message = query.get("message") or {}
            conversation = self._conversation_from_message(source_message)
            text = self._decode_callback_data(query.get("data"))
            if conversation is None or text is None:
                return None
            command = _extract_command_text(
                text,
                bot_username=self._bot_username,
                is_private=_chat_type(source_message) not in _GROUP_CHAT_TYPES,
                reply_to_bot=True,
            )
            callback_id = query.get("id")
            if callback_id:
                self._spawn(self._answer_callback_query(str(callback_id)))
            return IMInboundMessage(
                conversation=conversation,
                sender_id=str((query.get("from") or {}).get("id") or ""),
                sender_name=_display_name(query.get("from")),
                text=text,
                message_id=str(source_message.get("message_id") or callback_id or ""),
                metadata={
                    "callback_query_id": callback_id,
                    "callback_data": query.get("data"),
                    "telegram_chat_type": _chat_type(source_message),
                    "telegram_update_type": "callback_query",
                    "telegram_command_name": command["name"] if command else None,
                    "telegram_command_args": command["args"] if command else None,
                    "telegram_command_targeted": command["targeted"] if command else False,
                    "telegram_command_raw": command["raw"] if command else None,
                    "telegram_sender_username": _username(query.get("from")),
                    "raw_update": update,
                },
            )

        reaction_update = update.get("message_reaction")
        if isinstance(reaction_update, dict):
            return self._normalize_reaction_update(update, reaction_update)

        message = update.get("message")
        if not isinstance(message, dict):
            return None

        conversation = self._conversation_from_message(message)
        if conversation is None:
            return None

        if _was_bot_added_to_group(message, bot_user_id=self._bot_user_id):
            return IMInboundMessage(
                conversation=conversation,
                sender_id=str((message.get("from") or {}).get("id") or ""),
                sender_name=_display_name(message.get("from")),
                text=_render_bot_added_system_text(message),
                message_id=str(message.get("message_id") or ""),
                metadata={
                    "raw_update": update,
                    "telegram_chat_type": _chat_type(message),
                    "telegram_update_type": "message",
                    "telegram_system_event": "bot_added_to_group",
                    "telegram_mentions_bot": True,
                    "telegram_reply_to_bot": False,
                    "telegram_reply_to_other_bot": False,
                    "telegram_reply_to_human": False,
                    "telegram_command_name": None,
                    "telegram_command_args": None,
                    "telegram_command_targeted": False,
                    "telegram_command_raw": None,
                    "telegram_sender_username": _username(message.get("from")),
                    "telegram_sender_is_bot": bool((message.get("from") or {}).get("is_bot")),
                    "telegram_message_date": message.get("date"),
                    "telegram_media_group_id": None,
                    "telegram_sticker_file_id": None,
                    "telegram_sticker_emoji": None,
                    "telegram_sticker_set_name": None,
                },
            )

        attachments = await self._extract_attachments(message)
        reply_context = await self._extract_reply_context(message)
        forward_prefix = _build_forward_prefix(message)
        if reply_context.attachments:
            attachments.extend(reply_context.attachments)
        chat_type = _chat_type(message)
        reply_to_bot = _is_reply_to_bot(
            message,
            bot_username=self._bot_username,
            bot_user_id=self._bot_user_id,
        )
        reply_to_other_bot = _is_reply_to_other_bot(
            message,
            bot_username=self._bot_username,
            bot_user_id=self._bot_user_id,
        )
        reply_to_human = _is_reply_to_human(
            message,
            bot_username=self._bot_username,
            bot_user_id=self._bot_user_id,
        )
        command = _extract_command(
            message,
            bot_username=self._bot_username,
            is_private=chat_type not in _GROUP_CHAT_TYPES,
            reply_to_bot=reply_to_bot,
        )
        sticker = message.get("sticker") if isinstance(message.get("sticker"), dict) else None
        text = str(message.get("text") or message.get("caption") or "")
        if not text and sticker is not None:
            text = str(sticker.get("emoji") or "[sticker]")
        return IMInboundMessage(
            conversation=conversation,
            sender_id=str((message.get("from") or {}).get("id") or ""),
            sender_name=_display_name(message.get("from")),
            text=text,
            attachments=attachments,
            message_id=str(message.get("message_id") or ""),
            metadata={
                "raw_update": update,
                "telegram_chat_type": chat_type,
                "telegram_update_type": "message",
                "telegram_mentions_bot": _mentions_bot(
                    message,
                    bot_username=self._bot_username,
                    bot_user_id=self._bot_user_id,
                ),
                "telegram_reply_to_bot": reply_to_bot,
                "telegram_reply_to_other_bot": reply_to_other_bot,
                "telegram_reply_to_human": reply_to_human,
                "telegram_command_name": command["name"] if command else None,
                "telegram_command_args": command["args"] if command else None,
                "telegram_command_targeted": command["targeted"] if command else False,
                "telegram_command_raw": command["raw"] if command else None,
                "telegram_sender_username": _username(message.get("from")),
                "telegram_sender_is_bot": bool((message.get("from") or {}).get("is_bot")),
                "telegram_message_date": message.get("date"),
                "telegram_media_group_id": str(message.get("media_group_id") or "").strip() or None,
                "telegram_sticker_file_id": str(sticker.get("file_id") or "") if sticker else None,
                "telegram_sticker_emoji": str(sticker.get("emoji") or "") if sticker else None,
                "telegram_sticker_set_name": str(sticker.get("set_name") or "") if sticker else None,
                "telegram_forward_prefix": forward_prefix,
                "telegram_reply_context_text": reply_context.text,
            },
        )

    def _normalize_reaction_update(
            self,
            update: dict[str, Any],
            reaction_update: dict[str, Any],
    ) -> IMInboundMessage | None:
        conversation = self._conversation_from_message({
            "chat": reaction_update.get("chat"),
            "message_thread_id": reaction_update.get("message_thread_id"),
        })
        if conversation is None:
            return None
        actor = _reaction_actor(reaction_update)
        return IMInboundMessage(
            conversation=conversation,
            sender_id=actor.actor_id,
            sender_name=actor.actor_name,
            text="",
            message_id=str(reaction_update.get("message_id") or ""),
            metadata={
                "raw_update": update,
                "telegram_chat_type": _chat_type_from_chat(reaction_update.get("chat")),
                "telegram_update_type": "message_reaction",
                "telegram_reaction_emoji": _reaction_emoji(reaction_update.get("new_reaction")),
                "telegram_reaction_old_emoji": _reaction_emoji(reaction_update.get("old_reaction")),
                "telegram_reaction_date": reaction_update.get("date"),
                "telegram_reaction_actor_name": actor.actor_name,
                "telegram_reaction_actor_type": actor.actor_type,
                "telegram_sender_username": actor.actor_username,
                "telegram_sender_is_bot": actor.actor_is_bot,
            },
        )

    async def _extract_attachments(self, message: dict[str, Any]) -> list[IMAttachment]:
        if not self.config.download_attachments:
            return []

        attachments: list[IMAttachment] = []
        if photo_sizes := message.get("photo"):
            best_photo = photo_sizes[-1]
            attachment = await self._download_attachment(
                file_id=str(best_photo.get("file_id") or ""),
                kind="image",
                filename=f"photo-{message.get('message_id')}.jpg",
                mime="image/jpeg",
            )
            if attachment:
                attachments.append(attachment)

        if document := message.get("document"):
            is_image_document = _is_image_document(document)
            attachment = await self._download_attachment(
                file_id=str(document.get("file_id") or ""),
                kind="image" if is_image_document else "file",
                filename=document.get("file_name"),
                mime=document.get("mime_type") or _guess_mime(document.get("file_name")),
            )
            if attachment:
                metadata = dict(attachment.metadata)
                metadata["telegram_document"] = True
                if is_image_document:
                    metadata["telegram_image_document"] = True
                attachments.append(attachment.model_copy(update={"metadata": metadata}))

        if audio := message.get("audio"):
            attachment = await self._download_attachment(
                file_id=str(audio.get("file_id") or ""),
                kind="audio",
                filename=audio.get("file_name"),
                mime=audio.get("mime_type") or "audio/mpeg",
            )
            if attachment:
                attachments.append(attachment)

        if voice := message.get("voice"):
            attachment = await self._download_attachment(
                file_id=str(voice.get("file_id") or ""),
                kind="audio",
                filename=f"voice-{message.get('message_id')}.ogg",
                mime=voice.get("mime_type") or "audio/ogg",
            )
            if attachment:
                attachments.append(attachment)

        if video := message.get("video"):
            attachment = await self._download_attachment(
                file_id=str(video.get("file_id") or ""),
                kind="video",
                filename=_video_filename(message_id=str(message.get("message_id") or ""), video=video),
                mime=_video_mime(video),
            )
            if attachment:
                attachments.append(attachment)

        if video_note := message.get("video_note"):
            attachment = await self._download_attachment(
                file_id=str(video_note.get("file_id") or ""),
                kind="video",
                filename=_video_note_filename(message_id=str(message.get("message_id") or "")),
                mime=_video_note_mime(video_note),
            )
            if attachment:
                metadata = dict(attachment.metadata)
                metadata["telegram_video_note"] = True
                attachments.append(attachment.model_copy(update={"metadata": metadata}))

        if sticker := message.get("sticker"):
            attachment = await self._download_attachment(
                file_id=str(sticker.get("file_id") or ""),
                kind="file",
                filename=_sticker_filename(message_id=str(message.get("message_id") or ""), sticker=sticker),
                mime=_sticker_mime(sticker),
            )
            if attachment:
                metadata = dict(attachment.metadata)
                metadata["telegram_sticker"] = True
                attachments.append(attachment.model_copy(update={"metadata": metadata}))

        return attachments

    async def _extract_reply_context(
            self,
            message: dict[str, Any],
    ) -> _TelegramReplyContextSnapshot:
        reply_message = message.get("reply_to_message")
        if not isinstance(reply_message, dict):
            return _TelegramReplyContextSnapshot()

        return _TelegramReplyContextSnapshot(
            text=_build_reply_context_text(
                reply_message,
                bot_user_id=self._bot_user_id,
            ),
            attachments=await self._extract_reply_context_attachments(
                reply_message,
                current_message_id=str(message.get("message_id") or "").strip() or "reply",
            ),
        )

    async def _extract_reply_context_attachments(
            self,
            reply_message: dict[str, Any],
            *,
            current_message_id: str,
    ) -> list[IMAttachment]:
        if not self.config.download_attachments:
            return []

        photo_sizes = reply_message.get("photo")
        if not isinstance(photo_sizes, list) or not photo_sizes:
            return []
        best_photo = photo_sizes[-1]
        if not isinstance(best_photo, dict):
            return []

        attachment = await self._download_attachment(
            file_id=str(best_photo.get("file_id") or ""),
            kind="image",
            filename=f"reply-photo-{current_message_id}.jpg",
            mime="image/jpeg",
        )
        if attachment is None:
            return []

        metadata = dict(attachment.metadata)
        metadata["telegram_attachment_origin"] = "reply_context"
        metadata["telegram_reply_context"] = True
        return [attachment.model_copy(update={"metadata": metadata})]

    async def _download_attachment(
            self,
            *,
            file_id: str,
            kind: Literal["image", "audio", "video", "file"],
            filename: str | None,
            mime: str,
    ) -> IMAttachment | None:
        if not file_id:
            return None

        result = await self._call("getFile", {"file_id": file_id})
        file_path = str(result.get("file_path") or "").strip()
        if not file_path:
            return None

        client = self._require_client()
        response = await client.get(self._file_url(file_path))
        response.raise_for_status()

        target_dir = self._media_dir / kind
        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        target_path = _resolve_target_path(
            target_dir,
            filename or Path(file_path).name or file_id,
        )
        await asyncio.to_thread(target_path.write_bytes, response.content)

        return IMAttachment(
            kind=kind,
            mime=mime or _guess_mime(target_path.name),
            path=str(target_path),
            filename=target_path.name,
            metadata={
                "telegram_file_id": file_id,
                "telegram_file_path": file_path,
            },
        )

    async def _answer_callback_query(self, callback_query_id: str) -> None:
        try:
            await self._call("answerCallbackQuery", {"callback_query_id": callback_query_id})
        except Exception as exc:
            logger.debug(f"Telegram callback ack failed: {exc}")

    async def _load_bot_identity(self) -> None:
        me = await self._call("getMe")
        self._bot_user_id = str(me.get("id") or "").strip() or None
        username = str(me.get("username") or "").strip()
        self._bot_username = username or None

    async def _sync_commands(self) -> None:
        if not self._command_specs:
            return
        commands = [
            {
                "command": spec.name,
                "description": spec.description[:256],
            }
            for spec in self._command_specs
        ]
        await self._call("setMyCommands", {"commands": commands})

    async def _call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        client = self._require_client()
        httpx = _require_httpx()
        try:
            response = await client.post(self._api_url(method), json=payload or {})
        except httpx.ConnectError as exc:
            raise RuntimeError(self._connect_error_message(method)) from exc
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            description = self._error_description_from_response(response)
            if description:
                if self._is_polling_conflict(method=method, description=description):
                    raise TelegramPollingConflictError(
                        f"Telegram {method} failed: {description}"
                    ) from exc
                raise RuntimeError(f"Telegram {method} failed: {description}") from exc
            raise RuntimeError(
                f"Telegram {method} failed with HTTP {response.status_code}"
            ) from exc
        data = response.json()
        if not data.get("ok"):
            description = data.get("description") or "unknown Telegram API error"
            if self._is_polling_conflict(method=method, description=str(description)):
                raise TelegramPollingConflictError(f"Telegram {method} failed: {description}")
            raise RuntimeError(f"Telegram {method} failed: {description}")
        return data.get("result")

    @staticmethod
    def _error_description_from_response(response: Any) -> str | None:
        try:
            data = response.json()
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        description = data.get("description")
        if not isinstance(description, str):
            return None
        normalized = description.strip()
        return normalized or None

    @staticmethod
    def _is_polling_conflict(*, method: str, description: str) -> bool:
        if method != "getUpdates":
            return False
        normalized = str(description or "").strip().lower()
        return (
            "terminated by other getupdates request" in normalized
            or "can't use getupdates method while webhook is active" in normalized
        )

    def _client_kwargs(self, httpx_module: Any) -> dict[str, Any]:
        timeout = httpx_module.Timeout(
            timeout=self.config.polling.timeout_seconds + 15,
            connect=10.0,
            read=self.config.polling.timeout_seconds + 15,
            write=30.0,
        )
        return {
            "timeout": timeout,
            "trust_env": self.config.trust_env,
            "proxy": self._explicit_proxy_url(),
        }

    def _explicit_proxy_url(self) -> str | None:
        proxy_url = str(self.config.proxy_url or "").strip()
        return proxy_url or None

    def _proxy_label(self) -> str:
        explicit = self._explicit_proxy_url()
        if explicit:
            return f"explicit:{explicit}"
        if not self.config.trust_env:
            return "disabled"
        env_proxy = self._env_proxy()
        if env_proxy is None:
            return "env:none"
        return f"env:{env_proxy}"

    def _connect_error_message(self, method: str) -> str:
        proxy = self._proxy_label()
        if proxy.startswith(("explicit:", "env:")) and proxy != "env:none":
            return (
                f"Telegram {method} connect failed. Active proxy configuration: {proxy}. "
                "Check the local proxy, set TELEGRAM_PROXY_URL explicitly in the profile channel env, "
                "or disable environment proxies with TELEGRAM_TRUST_ENV=false."
            )
        return (
            f"Telegram {method} connect failed. No proxy is configured. "
            "Check network connectivity to api.telegram.org."
        )

    @staticmethod
    def _env_proxy() -> str | None:
        for key in (
                "https_proxy",
                "HTTPS_PROXY",
                "all_proxy",
                "ALL_PROXY",
                "http_proxy",
                "HTTP_PROXY",
        ):
            value = str(os.environ.get(key) or "").strip()
            if value:
                return f"{key}={value}"
        return None

    def _build_reply_markup(self, actions: list[IMAction]) -> dict[str, Any] | None:
        if not actions:
            return None

        rows: list[list[dict[str, str]]] = []
        for action in actions:
            callback_data = f"{_CALLBACK_PREFIX}{action.value}"
            if len(callback_data.encode("utf-8")) > _CALLBACK_LIMIT_BYTES:
                logger.debug(f"Skip Telegram inline button with oversized payload: {action.id}")
                return None
            rows.append([{
                "text": action.label,
                "callback_data": callback_data,
            }])
        return {"inline_keyboard": rows}

    def _conversation_from_message(self, message: dict[str, Any]) -> IMConversationRef | None:
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is None:
            return None
        thread_id = message.get("message_thread_id")
        return IMConversationRef(
            platform=self.name,
            chat_id=str(chat_id),
            thread_id=str(thread_id) if thread_id is not None else None,
        )

    def _decode_callback_data(self, data: Any) -> str | None:
        if not isinstance(data, str):
            return None
        if data.startswith(_CALLBACK_PREFIX):
            return data[len(_CALLBACK_PREFIX):]
        return data

    def _is_allowed(self, inbound: IMInboundMessage) -> bool:
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        is_group_chat = chat_type in _GROUP_CHAT_TYPES
        if self._allowed_chat_ids and inbound.conversation.chat_id not in self._allowed_chat_ids:
            return False
        if not is_group_chat and self._allowed_user_ids and inbound.sender_id not in self._allowed_user_ids:
            return False
        if inbound.metadata.get("telegram_update_type") in {"callback_query", "message_reaction"}:
            return True
        if inbound.metadata.get("telegram_system_event") == "bot_added_to_group":
            return True
        if chat_type not in _GROUP_CHAT_TYPES:
            return True
        if not self.config.require_mention_in_groups:
            return True
        if bool(inbound.metadata.get("telegram_mentions_bot")):
            return True
        if self.config.allow_group_replies and bool(inbound.metadata.get("telegram_reply_to_bot")):
            return True
        return False

    def _load_profile_access_config(self) -> TelegramChannelAccessConfig | None:
        if not self.config.use_profile_access:
            return None
        return TelegramChannelProfileConfigLoader.load_access()

    async def _evaluate_profile_access(
            self,
            inbound: IMInboundMessage,
            access: TelegramChannelAccessConfig,
    ) -> _TelegramAccessDecision:
        update_type = str(inbound.metadata.get("telegram_update_type") or "").strip().lower()
        is_group_chat = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower() in _GROUP_CHAT_TYPES
        sender_id = str(inbound.sender_id or "").strip()

        if access.dm_policy == "disabled":
            return _TelegramAccessDecision(allow=False)

        if not is_group_chat:
            if sender_id in access.allow_from:
                return _TelegramAccessDecision(
                    allow=True,
                    ack_reaction=self._normalized_ack_reaction(access, inbound),
                )
            if access.dm_policy == "pairing" and update_type == "message":
                return _TelegramAccessDecision(
                    allow=False,
                    pairing_code=self._pairing_code_for(access, inbound),
                )
            return _TelegramAccessDecision(allow=False)

        group = access.groups.get(str(inbound.conversation.chat_id))
        if group is None:
            return _TelegramAccessDecision(allow=False)
        if group.allow_from and sender_id not in group.allow_from:
            return _TelegramAccessDecision(allow=False)
        if update_type in {"callback_query", "message_reaction"}:
            return _TelegramAccessDecision(allow=True)
        if inbound.metadata.get("telegram_system_event") == "bot_added_to_group":
            return _TelegramAccessDecision(allow=True)
        if not group.require_mention:
            return _TelegramAccessDecision(
                allow=True,
                ack_reaction=self._normalized_ack_reaction(access, inbound),
            )
        if bool(inbound.metadata.get("telegram_mentions_bot")) or bool(inbound.metadata.get("telegram_reply_to_bot")):
            return _TelegramAccessDecision(
                allow=True,
                ack_reaction=self._normalized_ack_reaction(access, inbound),
            )
        if self._matches_mention_patterns(str(inbound.text or ""), access.mention_patterns):
            return _TelegramAccessDecision(
                allow=True,
                force_mention=True,
                ack_reaction=self._normalized_ack_reaction(access, inbound),
            )
        return _TelegramAccessDecision(allow=False)

    @classmethod
    def _pairing_code_for(
            cls,
            access: TelegramChannelAccessConfig,
            inbound: IMInboundMessage,
    ) -> str:
        now_ms = int(time.time() * 1000)
        sender_id = str(inbound.sender_id or "").strip()
        chat_id = str(inbound.conversation.chat_id or "").strip()
        for code, entry in access.pending.items():
            if entry.expires_at < now_ms:
                continue
            if entry.sender_id == sender_id and entry.chat_id == chat_id:
                return code
        return "".join(secrets.choice(cls._PAIRING_CODE_ALPHABET) for _ in range(6))

    @staticmethod
    def _matches_mention_patterns(text: str, patterns: list[str]) -> bool:
        normalized = str(text or "").strip()
        if not normalized:
            return False
        for pattern in patterns:
            try:
                if re.search(pattern, normalized, re.IGNORECASE):
                    return True
            except re.error:
                continue
        return False

    @staticmethod
    def _normalized_ack_reaction(
            access: TelegramChannelAccessConfig,
            inbound: IMInboundMessage,
    ) -> str | None:
        normalized_reaction = TelegramReactionSupport.normalize(access.ack_reaction)
        if not normalized_reaction:
            return None
        if str(inbound.message_id or "").strip() == "":
            return None
        if inbound.metadata.get("telegram_update_type") != "message":
            return None
        if bool(inbound.metadata.get("telegram_sender_is_bot")):
            return None
        return normalized_reaction

    async def _send_pairing_code(self, inbound: IMInboundMessage, code: str) -> None:
        access = self._load_profile_access_config()
        if access is None:
            return
        now_ms = int(time.time() * 1000)
        access.pending[code] = TelegramChannelAccessPendingEntry.model_validate({
            "senderId": str(inbound.sender_id or "").strip(),
            "senderName": str(inbound.sender_name or "").strip(),
            "senderUsername": str(inbound.metadata.get("telegram_sender_username") or "").strip().lstrip("@"),
            "chatId": str(inbound.conversation.chat_id or "").strip(),
            "createdAt": now_ms,
            "expiresAt": now_ms + int(self._PAIRING_CODE_TTL_SECONDS * 1000),
        })
        TelegramChannelProfileConfigLoader.save_access(access)
        try:
            await self._call("sendMessage", {
                "chat_id": _telegram_scalar(inbound.conversation.chat_id),
                "text": (
                    "Pairing code: "
                    f"{code}\n\nRun `we0 channel telegram access pair {code}` in your terminal to approve this DM."
                ),
            })
        except Exception as exc:
            logger.debug("Telegram pairing code reply failed: {}", exc)

    async def _send_ack_reaction(self, inbound: IMInboundMessage, emoji: str) -> None:
        message_id = str(inbound.message_id or "").strip()
        if not message_id:
            return
        try:
            await self._call("setMessageReaction", {
                "chat_id": _telegram_scalar(inbound.conversation.chat_id),
                "message_id": _telegram_scalar(message_id),
                "reaction": [{"type": "emoji", "emoji": emoji}],
                "is_big": False,
            })
        except Exception as exc:
            logger.debug(
                "Telegram ack reaction failed chat_id={} message_id={} emoji={} error={}",
                inbound.conversation.chat_id,
                message_id,
                emoji,
                exc,
            )

    def _api_url(self, method: str) -> str:
        token = self.config.bot_token.get_secret_value()
        return f"{self.config.api_base.rstrip('/')}/bot{token}/{method}"

    def _file_url(self, file_path: str) -> str:
        token = self.config.bot_token.get_secret_value()
        clean_path = file_path.lstrip("/")
        return f"{self.config.api_base.rstrip('/')}/file/bot{token}/{clean_path}"

    def _require_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("Telegram channel is not started")
        return self._client

    def _queue_media_group_if_needed(self, inbound: IMInboundMessage) -> bool:
        key = self._media_group_key(inbound)
        if key is None:
            return False
        bucket = self._pending_media_groups.setdefault(
            key,
            _BufferedTelegramMediaGroup(messages=[]),
        )
        bucket.messages.append(inbound)
        task = self._media_group_tasks.get(key)
        if task is not None and not task.done():
            task.cancel()
        self._media_group_tasks[key] = self._spawn(
            self._flush_media_group_after_delay(key),
            name=f"telegram-media-group-{key[1]}",
        )
        return True

    async def _flush_media_group_after_delay(
            self,
            key: tuple[str, str],
    ) -> None:
        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(self._MEDIA_GROUP_DEBOUNCE_SECONDS)
            bucket = self._pending_media_groups.pop(key, None)
            if bucket is None or not bucket.messages:
                return
            inbound = self._combine_media_group_messages(bucket.messages)
            await self.publish_inbound(inbound)
        except asyncio.CancelledError:
            raise
        finally:
            task = self._media_group_tasks.get(key)
            if task is current_task:
                self._media_group_tasks.pop(key, None)

    @staticmethod
    def _media_group_key(inbound: IMInboundMessage) -> tuple[str, str] | None:
        if inbound.metadata.get("telegram_update_type") != "message":
            return None
        media_group_id = str(inbound.metadata.get("telegram_media_group_id") or "").strip()
        if not media_group_id:
            return None
        if not any(attachment.kind == "image" for attachment in inbound.attachments):
            return None
        return inbound.conversation.chat_id, media_group_id

    @staticmethod
    def _combine_media_group_messages(messages: list[IMInboundMessage]) -> IMInboundMessage:
        first = messages[0]
        text = next((item.text.strip() for item in messages if item.text.strip()), "")
        attachments: list[IMAttachment] = []
        seen_paths: set[str] = set()
        for item in messages:
            for attachment in item.attachments:
                path = attachment.path.strip()
                if path and path in seen_paths:
                    continue
                if path:
                    seen_paths.add(path)
                attachments.append(attachment.model_copy(deep=True))
        metadata = dict(first.metadata)
        metadata["telegram_media_group_buffered"] = True
        metadata["telegram_media_group_size"] = len(messages)
        return first.model_copy(update={
            "text": text,
            "attachments": attachments,
            "metadata": metadata,
        })


def _require_httpx():
    try:
        return importlib.import_module("httpx")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "TelegramIMChannel requires the optional dependency 'httpx'."
        ) from exc


class TelegramPollingConflictError(RuntimeError):
    pass


def _display_name(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    first = str(user.get("first_name") or "").strip()
    last = str(user.get("last_name") or "").strip()
    username = str(user.get("username") or "").strip()
    full_name = " ".join(part for part in [first, last] if part)
    if full_name:
        return full_name
    if username:
        return f"@{username}"
    return None


def _username(user: dict[str, Any] | None) -> str | None:
    if not user:
        return None
    username = str(user.get("username") or "").strip()
    return username or None


def _extract_command(
        message: dict[str, Any],
        *,
        bot_username: str | None,
        is_private: bool,
        reply_to_bot: bool,
) -> dict[str, Any] | None:
    return _extract_command_text(
        _message_text(message).strip(),
        bot_username=bot_username,
        is_private=is_private,
        reply_to_bot=reply_to_bot,
    )


def _extract_command_text(
        text: str,
        *,
        bot_username: str | None,
        is_private: bool,
        reply_to_bot: bool,
) -> dict[str, Any] | None:
    if not text.startswith("/"):
        return None
    match = _COMMAND_PATTERN.match(text)
    if match is None:
        return None

    target_username = str(match.group("username") or "").strip().lstrip("@").lower()
    normalized_bot = (bot_username or "").strip().lstrip("@").lower()
    targeted = is_private or reply_to_bot or bool(
        target_username and normalized_bot and target_username == normalized_bot
    )
    return {
        "name": str(match.group("name") or "").strip().lower(),
        "args": str(match.group("args") or "").strip(),
        "targeted": targeted,
        "raw": text,
    }


def _chat_type(message: dict[str, Any]) -> str:
    chat = message.get("chat") or {}
    return str(chat.get("type") or "").strip().lower()


def _chat_type_from_chat(chat: dict[str, Any] | None) -> str:
    if not isinstance(chat, dict):
        return ""
    return str(chat.get("type") or "").strip().lower()


def _message_text(message: dict[str, Any]) -> str:
    return str(message.get("text") or message.get("caption") or "")


def _message_entities(message: dict[str, Any]) -> list[dict[str, Any]]:
    entities = message.get("entities") or message.get("caption_entities") or []
    if isinstance(entities, list):
        return [entity for entity in entities if isinstance(entity, dict)]
    return []


def _mentions_bot(
        message: dict[str, Any],
        *,
        bot_username: str | None,
        bot_user_id: str | None,
) -> bool:
    username = (bot_username or "").strip().lstrip("@").lower()
    text = _message_text(message)
    if username and re.search(rf"(?<![A-Za-z0-9_])@{re.escape(username)}(?![A-Za-z0-9_])", text, re.IGNORECASE):
        return True
    if not bot_user_id:
        return False
    for entity in _message_entities(message):
        if entity.get("type") != "text_mention":
            continue
        user = entity.get("user") or {}
        if str(user.get("id") or "").strip() == bot_user_id:
            return True
    return False


def _was_bot_added_to_group(
        message: dict[str, Any],
        *,
        bot_user_id: str | None,
) -> bool:
    if not bot_user_id:
        return False
    if _chat_type(message) not in _GROUP_CHAT_TYPES:
        return False
    new_chat_members = message.get("new_chat_members")
    if not isinstance(new_chat_members, list):
        return False
    return any(str(member.get("id") or "").strip() == bot_user_id for member in new_chat_members if isinstance(member, dict))


def _render_bot_added_system_text(message: dict[str, Any]) -> str:
    raw_chat = message.get("chat")
    chat: dict[str, Any] = raw_chat if isinstance(raw_chat, dict) else {}
    chat_id = str(chat.get("id") or "").strip() or "(unknown)"
    title = str(chat.get("title") or "").strip() or f"Group {chat_id}"
    inviter = _display_name(message.get("from")) or _username(message.get("from")) or "someone"
    return (
        f'[System: You were just invited to this group "{title}" (chatId: {chat_id}) by {inviter}. '
        f'FIRST, run `we0 group context {chat_id}` to inspect the title, description, pinned message, admins, known members, and recent history. '
        f'Use that to understand what the group is about. Then greet the group naturally, show you understand the vibe, and if they are already discussing something, comment on it or ask to catch up.]'
    )


def _is_reply_to_bot(
        message: dict[str, Any],
        *,
        bot_username: str | None,
        bot_user_id: str | None,
) -> bool:
    reply_message = message.get("reply_to_message")
    if not isinstance(reply_message, dict):
        return False
    reply_user = reply_message.get("from") or {}
    if bot_user_id and str(reply_user.get("id") or "").strip() == bot_user_id:
        return True
    username = (bot_username or "").strip().lstrip("@").lower()
    reply_username = str(reply_user.get("username") or "").strip().lower()
    return bool(username and reply_username == username)


def _is_reply_to_other_bot(
        message: dict[str, Any],
        *,
        bot_username: str | None,
        bot_user_id: str | None,
) -> bool:
    reply_message = message.get("reply_to_message")
    if not isinstance(reply_message, dict):
        return False
    reply_user = reply_message.get("from") or {}
    if not bool(reply_user.get("is_bot")):
        return False
    return not _is_reply_to_bot(
        message,
        bot_username=bot_username,
        bot_user_id=bot_user_id,
    )


def _is_reply_to_human(
        message: dict[str, Any],
        *,
        bot_username: str | None,
        bot_user_id: str | None,
) -> bool:
    reply_message = message.get("reply_to_message")
    if not isinstance(reply_message, dict):
        return False
    reply_user = reply_message.get("from") or {}
    if not reply_user:
        return False
    if bool(reply_user.get("is_bot")):
        return False
    return not _is_reply_to_bot(
        message,
        bot_username=bot_username,
        bot_user_id=bot_user_id,
    )


def _build_reply_context_text(
        reply_message: dict[str, Any],
        *,
        bot_user_id: str | None,
) -> str | None:
    text = str(reply_message.get("text") or reply_message.get("caption") or "").strip()
    preview = text[:200] + "..." if len(text) > 200 else text
    has_photo = isinstance(reply_message.get("photo"), list) and len(reply_message["photo"]) > 0
    raw_document = reply_message.get("document")
    document = raw_document if isinstance(raw_document, dict) else None
    has_document = document is not None

    fragments: list[str] = []
    if preview:
        fragments.append(f'"{preview}"')
    if has_photo:
        fragments.append("[photo attached]")
    if document is not None:
        filename = str(document.get("file_name") or "").strip() or "document"
        fragments.append(f"[file: {filename}]")
    if not fragments:
        return None

    sender = reply_message.get("from")
    sender_name = _display_name(sender) or _username(sender) or "someone"
    sender_id = str((sender or {}).get("id") or "").strip() if isinstance(sender, dict) else ""
    sender_is_bot = bool((sender or {}).get("is_bot")) if isinstance(sender, dict) else False
    body = " ".join(fragments)
    if bot_user_id and sender_id == bot_user_id:
        return f"[Replying to We0's message: {body}]"
    if sender_is_bot:
        return f"[Replying to {sender_name} [BOT]'s message: {body}]"
    return f"[Replying to {sender_name}'s message: {body}]"


def _build_forward_prefix(message: dict[str, Any]) -> str | None:
    raw_origin = message.get("forward_origin")
    origin = raw_origin if isinstance(raw_origin, dict) else None
    if origin is None:
        return None

    origin_type = str(origin.get("type") or "").strip()
    source = "unknown source"
    if origin_type == "user":
        sender_user = origin.get("sender_user")
        if isinstance(sender_user, dict):
            source = _forward_source_user_text(sender_user)
    elif origin_type in {"chat", "channel"}:
        chat = origin.get("chat")
        if isinstance(chat, dict):
            source = str(chat.get("title") or "").strip() or ("a channel" if origin_type == "channel" else "a group chat")
    elif origin_type == "hidden_user":
        source = str(origin.get("sender_user_name") or "").strip() or "hidden user"

    return f"[Forwarded from {source}]:"


def _forward_source_user_text(user: dict[str, Any]) -> str:
    display_name = _display_name(user)
    username = _username(user)
    if display_name and username and display_name != f"@{username}":
        return f"{display_name} (@{username})"
    if display_name:
        return display_name
    if username:
        return f"@{username}"
    return "unknown user"


def _guess_mime(filename: str | None) -> str:
    guessed, _ = mimetypes.guess_type(filename or "")
    return guessed or "application/octet-stream"


def _sticker_filename(*, message_id: str, sticker: dict[str, Any]) -> str:
    suffix = "webp"
    if bool(sticker.get("is_video")):
        suffix = "webm"
    elif bool(sticker.get("is_animated")):
        suffix = "tgs"
    return f"sticker-{message_id or 'unknown'}.{suffix}"


def _sticker_mime(sticker: dict[str, Any]) -> str:
    if bool(sticker.get("is_video")):
        return "video/webm"
    if bool(sticker.get("is_animated")):
        return "application/x-tgsticker"
    return "image/webp"


def _video_filename(*, message_id: str, video: dict[str, Any]) -> str:
    raw_name = str(video.get("file_name") or "").strip()
    if raw_name:
        return raw_name
    suffix = str(video.get("mime_type") or "").split("/")[-1].strip() or "mp4"
    return f"video-{message_id or 'unknown'}.{suffix}"


def _video_mime(video: dict[str, Any]) -> str:
    return str(video.get("mime_type") or "").strip() or "video/mp4"


def _is_image_document(document: dict[str, Any]) -> bool:
    mime = str(document.get("mime_type") or "").strip().lower()
    if mime.startswith("image/"):
        return True
    filename = str(document.get("file_name") or "").strip().lower()
    return bool(re.search(r"\.(jpg|jpeg|png|gif|webp|bmp)$", filename))


def _video_note_filename(*, message_id: str) -> str:
    return f"video-note-{message_id or 'unknown'}.mp4"


def _video_note_mime(video_note: dict[str, Any]) -> str:
    return str(video_note.get("mime_type") or "").strip() or "video/mp4"


def _chunk_text(text: str, *, limit: int, prefer_newline: bool = True) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit) if prefer_newline else -1
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    return chunks


def _paragraph_split_delay_seconds() -> float:
    return 0.5 + 1.5 * random.random()


def _mask_secret_token(token: str, *, prefix_length: int, suffix_length: int = 4) -> str:
    if len(token) <= prefix_length + suffix_length:
        return token
    return f"{token[:prefix_length]}...{token[-suffix_length:]}"


def _append_message_id(message_ids: list[str], result: Any) -> None:
    message_id = _extract_message_id(result)
    if message_id:
        message_ids.append(message_id)


def _extract_message_id(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    message_id = result.get("message_id")
    if message_id in (None, ""):
        return None
    return str(message_id)


def _unique_message_ids(message_ids: list[str]) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for message_id in message_ids:
        text = str(message_id).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        unique.append(text)
    return unique


def _telegram_scalar(value: str) -> int | str:
    text = str(value).strip()
    if text.startswith("-") and text[1:].isdigit():
        return int(text)
    if text.isdigit():
        return int(text)
    return text


def _sanitize_filename(filename: str) -> str:
    path = Path(filename)
    stem = _FILENAME_SANITIZER.sub("-", path.stem).strip("-") or "file"
    suffix = _FILENAME_SANITIZER.sub("", path.suffix) or ""
    return f"{stem}{suffix}"


def _resolve_target_path(directory: Path, filename: str) -> Path:
    safe_name = _sanitize_filename(filename)
    candidate = directory / safe_name
    if not candidate.exists():
        return candidate

    stem = candidate.stem
    suffix = candidate.suffix
    counter = 1
    while True:
        candidate = directory / f"{stem}-{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


@dataclass(slots=True)
class _TelegramReactionActor:
    actor_id: str
    actor_name: str | None
    actor_username: str | None
    actor_type: str
    actor_is_bot: bool


def _reaction_actor(reaction_update: dict[str, Any]) -> _TelegramReactionActor:
    user = reaction_update.get("user")
    if isinstance(user, dict):
        return _TelegramReactionActor(
            actor_id=str(user.get("id") or ""),
            actor_name=_display_name(user),
            actor_username=_username(user),
            actor_type="user",
            actor_is_bot=bool(user.get("is_bot")),
        )
    actor_chat = reaction_update.get("actor_chat")
    if isinstance(actor_chat, dict):
        title = str(actor_chat.get("title") or "").strip() or None
        username = str(actor_chat.get("username") or "").strip() or None
        return _TelegramReactionActor(
            actor_id=str(actor_chat.get("id") or ""),
            actor_name=title or (f"@{username}" if username else None),
            actor_username=username,
            actor_type="chat",
            actor_is_bot=False,
        )
    return _TelegramReactionActor(
        actor_id="",
        actor_name=None,
        actor_username=None,
        actor_type="unknown",
        actor_is_bot=False,
    )


def _reaction_emoji(reactions: Any) -> str | None:
    if not isinstance(reactions, list):
        return None
    for item in reactions:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "").strip() != "emoji":
            continue
        emoji = str(item.get("emoji") or "").strip()
        if emoji:
            return emoji
    return None
