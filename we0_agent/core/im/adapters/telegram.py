from __future__ import annotations

import asyncio
import importlib
import mimetypes
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from we0_agent.core.im.base import BaseIMChannel
from we0_agent.core.im.config import TelegramIMConfig
from we0_agent.core.im.models import (
    IMAction,
    IMAttachment,
    IMConversationRef,
    IMInboundMessage,
    IMOutboundMessage,
    IMSendResult,
)
from we0_agent.core.im.telegram_commands import TelegramCommandSpec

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


class TelegramIMChannel(BaseIMChannel):
    """Telegram Bot API adapter using long polling."""

    name = "telegram"
    display_name = "Telegram"

    def __init__(self, config: TelegramIMConfig) -> None:
        super().__init__()
        self.config = config
        self._client: Any | None = None
        self._poll_task: asyncio.Task[Any] | None = None
        self._offset = 0
        self._allowed_chat_ids = {str(item).strip() for item in config.allowed_chat_ids if str(item).strip()}
        self._allowed_user_ids = {str(item).strip() for item in config.allowed_user_ids if str(item).strip()}
        self._media_dir = Path(config.media_dir).expanduser().resolve()
        self._bot_user_id: str | None = None
        self._bot_username: str | None = None
        self._command_specs: list[TelegramCommandSpec] = []

    @classmethod
    def from_config(cls, config: TelegramIMConfig | dict[str, Any]) -> "TelegramIMChannel":
        parsed = config if isinstance(config, TelegramIMConfig) else TelegramIMConfig.model_validate(config)
        return cls(parsed)

    async def start(self) -> None:
        if self._running:
            return

        httpx = _require_httpx()
        self._client = httpx.AsyncClient(**self._client_kwargs(httpx))
        self._running = True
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

        self._poll_task = self._spawn(self._poll_loop(), name="telegram-im-poll")

    async def stop(self) -> None:
        self._running = False

        if self._poll_task is not None:
            self._poll_task.cancel()
            await asyncio.gather(self._poll_task, return_exceptions=True)
            self._poll_task = None

        await self._drain_tasks(cancel=True)

        if self._client is not None:
            await self._client.aclose()
            self._client = None
        self._bot_user_id = None
        self._bot_username = None

    async def send(self, message: IMOutboundMessage) -> IMSendResult:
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
            chunks = _chunk_text(text, limit=4000)
            for index, chunk in enumerate(chunks):
                payload: dict[str, Any] = {
                    "chat_id": _telegram_scalar(message.conversation.chat_id),
                    "text": chunk,
                }
                if message.conversation.thread_id:
                    payload["message_thread_id"] = _telegram_scalar(message.conversation.thread_id)
                if index == 0 and message.reply_to_message_id:
                    payload["reply_to_message_id"] = _telegram_scalar(message.reply_to_message_id)
                if index == 0:
                    markup = self._build_reply_markup(message.actions)
                    if markup:
                        payload["reply_markup"] = markup
                result = await self._call("sendMessage", payload)
                _append_message_id(sent_message_ids, result)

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

    async def delete_messages(
            self,
            conversation: IMConversationRef,
            message_ids: list[str],
    ) -> int:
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
        if not emoji or not message.reply_to_message_id:
            return
        try:
            await self._call("setMessageReaction", {
                "chat_id": _telegram_scalar(message.conversation.chat_id),
                "message_id": _telegram_scalar(message.reply_to_message_id),
                "reaction": [{"type": "emoji", "emoji": emoji}],
                "is_big": False,
            })
        except Exception as exc:
            logger.debug(f"Telegram reaction failed: {exc}")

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

        method, field_name = self._telegram_upload_target(attachment)
        payload: dict[str, Any] = {
            "chat_id": _telegram_scalar(conversation.chat_id),
        }
        if conversation.thread_id:
            payload["message_thread_id"] = _telegram_scalar(conversation.thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = _telegram_scalar(reply_to_message_id)

        result = await self._call_upload(
            method,
            payload=payload,
            field_name=field_name,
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
    def _telegram_upload_target(attachment: IMAttachment) -> tuple[str, str]:
        if attachment.kind == "image":
            return "sendPhoto", "photo"
        if attachment.kind == "audio":
            return "sendAudio", "audio"
        if attachment.kind == "video":
            return "sendVideo", "video"
        return "sendDocument", "document"

    def set_commands(self, commands: list[TelegramCommandSpec]) -> None:
        self._command_specs = list(commands)

    async def _poll_loop(self) -> None:
        while self._running:
            try:
                updates = await self._call("getUpdates", {
                    "offset": self._offset,
                    "timeout": self.config.polling.timeout_seconds,
                    "allowed_updates": ["message", "callback_query"],
                })
                for update in updates:
                    update_id = int(update.get("update_id", 0))
                    if update_id >= self._offset:
                        self._offset = update_id + 1
                    inbound = await self._normalize_update(update)
                    if inbound is None or not self._is_allowed(inbound):
                        continue
                    self._spawn(
                        self.publish_inbound(inbound),
                        name=f"telegram-im-msg-{inbound.message_id or update_id}",
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"Telegram poll loop error: {exc}")
                await asyncio.sleep(self.config.polling.reconnect_delay_seconds)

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

        message = update.get("message")
        if not isinstance(message, dict):
            return None

        conversation = self._conversation_from_message(message)
        if conversation is None:
            return None

        attachments = await self._extract_attachments(message)
        chat_type = _chat_type(message)
        reply_to_bot = _is_reply_to_bot(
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
                "telegram_command_name": command["name"] if command else None,
                "telegram_command_args": command["args"] if command else None,
                "telegram_command_targeted": command["targeted"] if command else False,
                "telegram_command_raw": command["raw"] if command else None,
                "telegram_sender_username": _username(message.get("from")),
                "telegram_sticker_file_id": str(sticker.get("file_id") or "") if sticker else None,
                "telegram_sticker_emoji": str(sticker.get("emoji") or "") if sticker else None,
                "telegram_sticker_set_name": str(sticker.get("set_name") or "") if sticker else None,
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
            attachment = await self._download_attachment(
                file_id=str(document.get("file_id") or ""),
                kind="file",
                filename=document.get("file_name"),
                mime=document.get("mime_type") or _guess_mime(document.get("file_name")),
            )
            if attachment:
                attachments.append(attachment)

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
                filename=video.get("file_name"),
                mime=video.get("mime_type") or "video/mp4",
            )
            if attachment:
                attachments.append(attachment)

        return attachments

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
        response.raise_for_status()
        data = response.json()
        if not data.get("ok"):
            description = data.get("description") or "unknown Telegram API error"
            raise RuntimeError(f"Telegram {method} failed: {description}")
        return data.get("result")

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
                "Check the local proxy, set channels.telegram.proxy_url explicitly, "
                "or disable environment proxies with channels.telegram.trust_env=false."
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
        if self._allowed_chat_ids and inbound.conversation.chat_id not in self._allowed_chat_ids:
            return False
        if self._allowed_user_ids and inbound.sender_id not in self._allowed_user_ids:
            return False
        if inbound.metadata.get("telegram_update_type") == "callback_query":
            return True
        chat_type = str(inbound.metadata.get("telegram_chat_type") or "").strip().lower()
        if chat_type not in _GROUP_CHAT_TYPES:
            return True
        if not self.config.require_mention_in_groups:
            return True
        if bool(inbound.metadata.get("telegram_mentions_bot")):
            return True
        if self.config.allow_group_replies and bool(inbound.metadata.get("telegram_reply_to_bot")):
            return True
        return False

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


def _require_httpx():
    try:
        return importlib.import_module("httpx")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "TelegramIMChannel requires the optional dependency 'httpx'."
        ) from exc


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


def _guess_mime(filename: str | None) -> str:
    guessed, _ = mimetypes.guess_type(filename or "")
    return guessed or "application/octet-stream"


def _chunk_text(text: str, *, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, limit)
        if split_at <= 0:
            split_at = limit
        chunks.append(remaining[:split_at].rstrip())
        remaining = remaining[split_at:].lstrip()
    return chunks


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
