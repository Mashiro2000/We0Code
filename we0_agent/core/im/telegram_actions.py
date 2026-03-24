from __future__ import annotations

import importlib
import os
from typing import Any, Sequence

from we0_agent.common.settings.settings import SettingsStore
from we0_agent.core.im.config import TelegramIMConfig
from we0_agent.core.im.telegram_native import TelegramStickerRecord, TelegramStickerStore


class TelegramBotApiClient:
    """Minimal reusable Telegram Bot API client for non-polling actions."""

    def __init__(self, config: TelegramIMConfig) -> None:
        self._config = config
        self._client: Any | None = None

    async def __aenter__(self) -> TelegramBotApiClient:
        await self.open()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        await self.close()

    async def open(self) -> None:
        if self._client is not None:
            return
        httpx = _require_httpx()
        self._client = httpx.AsyncClient(**self._client_kwargs(httpx))

    async def close(self) -> None:
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None

    async def send_message(
            self,
            *,
            chat_id: str,
            text: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": self._scalar(chat_id),
            "text": text,
        }
        if thread_id:
            payload["message_thread_id"] = self._scalar(thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = self._scalar(reply_to_message_id)
        return await self._call("sendMessage", payload)

    async def react(
            self,
            *,
            chat_id: str,
            message_id: str,
            emoji: str,
    ) -> Any:
        return await self._call("setMessageReaction", {
            "chat_id": self._scalar(chat_id),
            "message_id": self._scalar(message_id),
            "reaction": [{"type": "emoji", "emoji": emoji}],
            "is_big": False,
        })

    async def send_sticker(
            self,
            *,
            chat_id: str,
            sticker_file_id: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": self._scalar(chat_id),
            "sticker": sticker_file_id,
        }
        if thread_id:
            payload["message_thread_id"] = self._scalar(thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = self._scalar(reply_to_message_id)
        return await self._call("sendSticker", payload)

    async def get_chat(
            self,
            *,
            chat_id: str,
    ) -> Any:
        return await self._call("getChat", {
            "chat_id": self._scalar(chat_id),
        })

    async def get_chat_administrators(
            self,
            *,
            chat_id: str,
    ) -> Any:
        return await self._call("getChatAdministrators", {
            "chat_id": self._scalar(chat_id),
        })

    async def get_chat_member_count(
            self,
            *,
            chat_id: str,
    ) -> Any:
        return await self._call("getChatMemberCount", {
            "chat_id": self._scalar(chat_id),
        })

    async def pin_chat_message(
            self,
            *,
            chat_id: str,
            message_id: str,
            disable_notification: bool = False,
    ) -> Any:
        return await self._call("pinChatMessage", {
            "chat_id": self._scalar(chat_id),
            "message_id": self._scalar(message_id),
            "disable_notification": disable_notification,
        })

    async def unpin_chat_message(
            self,
            *,
            chat_id: str,
            message_id: str | None = None,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": self._scalar(chat_id),
        }
        if message_id is not None:
            payload["message_id"] = self._scalar(message_id)
        return await self._call("unpinChatMessage", payload)

    async def leave_chat(
            self,
            *,
            chat_id: str,
    ) -> Any:
        return await self._call("leaveChat", {
            "chat_id": self._scalar(chat_id),
        })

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
            timeout=self._config.polling.timeout_seconds + 15,
            connect=10.0,
            read=self._config.polling.timeout_seconds + 15,
            write=30.0,
        )
        return {
            "timeout": timeout,
            "trust_env": self._config.trust_env,
            "proxy": self._explicit_proxy_url(),
        }

    def _explicit_proxy_url(self) -> str | None:
        proxy_url = str(self._config.proxy_url or "").strip()
        return proxy_url or None

    def _proxy_label(self) -> str:
        explicit = self._explicit_proxy_url()
        if explicit:
            return f"explicit:{explicit}"
        if not self._config.trust_env:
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

    def _api_url(self, method: str) -> str:
        token = self._config.bot_token.get_secret_value()
        return f"{self._config.api_base.rstrip('/')}/bot{token}/{method}"

    def _require_client(self) -> Any:
        if self._client is None:
            raise RuntimeError("Telegram client is not started")
        return self._client

    @staticmethod
    def _scalar(value: str) -> int | str:
        text = str(value).strip()
        if text.startswith("-") and text[1:].isdigit():
            return int(text)
        if text.isdigit():
            return int(text)
        return text


class TelegramNativeControl:
    """High-level Telegram-native operations shared by CLI and IM runtime."""

    def __init__(self, config: TelegramIMConfig) -> None:
        self._client = TelegramBotApiClient(config)

    async def __aenter__(self) -> TelegramNativeControl:
        await self._client.open()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        await self._client.close()

    @classmethod
    def from_settings(
            cls,
            *,
            project_root: str | os.PathLike[str] | None = None,
    ) -> TelegramNativeControl:
        config = SettingsStore.current(project_root).channels.telegram
        if not config.bot_token.get_secret_value().strip():
            raise RuntimeError("Telegram bot token is empty in settings.channels.telegram.bot_token")
        return cls(config)

    async def react(self, *, chat_id: str, message_id: str, emoji: str) -> Any:
        return await self._client.react(chat_id=chat_id, message_id=message_id, emoji=emoji)

    async def send_sticker(
            self,
            *,
            chat_id: str,
            sticker_file_id: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
    ) -> Any:
        return await self._client.send_sticker(
            chat_id=chat_id,
            sticker_file_id=sticker_file_id,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
        )

    async def send_message(
            self,
            *,
            chat_id: str,
            text: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
    ) -> Any:
        return await self._client.send_message(
            chat_id=chat_id,
            text=text,
            thread_id=thread_id,
            reply_to_message_id=reply_to_message_id,
        )

    async def get_chat(self, *, chat_id: str) -> Any:
        return await self._client.get_chat(chat_id=chat_id)

    async def get_chat_administrators(self, *, chat_id: str) -> Any:
        return await self._client.get_chat_administrators(chat_id=chat_id)

    async def get_chat_member_count(self, *, chat_id: str) -> Any:
        return await self._client.get_chat_member_count(chat_id=chat_id)

    async def pin_chat_message(
            self,
            *,
            chat_id: str,
            message_id: str,
            disable_notification: bool = False,
    ) -> Any:
        return await self._client.pin_chat_message(
            chat_id=chat_id,
            message_id=message_id,
            disable_notification=disable_notification,
        )

    async def unpin_chat_message(
            self,
            *,
            chat_id: str,
            message_id: str | None = None,
    ) -> Any:
        return await self._client.unpin_chat_message(chat_id=chat_id, message_id=message_id)

    async def leave_chat(self, *, chat_id: str) -> Any:
        return await self._client.leave_chat(chat_id=chat_id)

    @classmethod
    async def react_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            emoji: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.react(chat_id=chat_id, message_id=message_id, emoji=emoji)

    @classmethod
    async def send_sticker_from_settings(
            cls,
            *,
            chat_id: str,
            sticker_file_id: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.send_sticker(
                chat_id=chat_id,
                sticker_file_id=sticker_file_id,
                thread_id=thread_id,
                reply_to_message_id=reply_to_message_id,
            )

    @classmethod
    async def send_message_from_settings(
            cls,
            *,
            chat_id: str,
            text: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.send_message(
                chat_id=chat_id,
                text=text,
                thread_id=thread_id,
                reply_to_message_id=reply_to_message_id,
            )

    @classmethod
    async def get_chat_from_settings(
            cls,
            *,
            chat_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.get_chat(chat_id=chat_id)

    @classmethod
    async def get_chat_administrators_from_settings(
            cls,
            *,
            chat_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.get_chat_administrators(chat_id=chat_id)

    @classmethod
    async def get_chat_member_count_from_settings(
            cls,
            *,
            chat_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.get_chat_member_count(chat_id=chat_id)

    @classmethod
    async def pin_chat_message_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            disable_notification: bool = False,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.pin_chat_message(
                chat_id=chat_id,
                message_id=message_id,
                disable_notification=disable_notification,
            )

    @classmethod
    async def unpin_chat_message_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.unpin_chat_message(chat_id=chat_id, message_id=message_id)

    @classmethod
    async def leave_chat_from_settings(
            cls,
            *,
            chat_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.leave_chat(chat_id=chat_id)

    @staticmethod
    async def find_stickers(query: str, *, limit: int = 10) -> list[TelegramStickerRecord]:
        normalized = query.strip()
        if not normalized:
            return []
        emojis: Sequence[str] = tuple(part for part in normalized.split() if part) or (normalized,)
        return await TelegramStickerStore.find_all(emojis, limit=limit)


def _require_httpx():
    try:
        return importlib.import_module("httpx")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Telegram native actions require the optional dependency 'httpx'."
        ) from exc
