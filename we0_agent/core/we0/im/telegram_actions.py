from __future__ import annotations

from contextlib import asynccontextmanager
import importlib
import os
import time
from pathlib import Path
from typing import Any, AsyncIterator, Literal, Sequence

from pydantic import BaseModel

from we0_agent.core.we0.im.current_chat_delivery import (
    CurrentChatDeliveryEnvSnapshot,
    CurrentChatDeliveryReceiptRegistry,
    CurrentChatToolDelivery,
)
from we0_agent.core.we0.im.models import IMAttachment, IMConversationRef, IMOutboundMessage
from we0_agent.core.we0.im.adapters.telegram import TelegramIMChannel
from we0_agent.core.we0.im.config import TelegramIMConfig
from we0_agent.core.we0.im.execution_lane import IMExecutionLaneRegistry
from we0_agent.core.we0.im.telegram_profile_config import TelegramChannelProfileConfigLoader
from we0_agent.core.we0.im.telegram_native import TelegramStickerRecord, TelegramStickerStore
from we0_agent.core.we0.im.telegram_outbound_plane import TelegramOutboundPlane
from we0_agent.core.we0.selfie.album_policy import SelfieAlbumPolicy
from we0_agent.core.we0.im.patrol_state import TelegramGroupPatrolStateStorage
from we0_agent.core.we0.storage.people_storage import PeopleStorage


class TelegramChatMemberProfile(BaseModel):
    user_id: str
    display_name: str
    username: str | None = None
    is_bot: bool = False
    is_premium: bool = False
    status: str | None = None
    custom_title: str | None = None

    @classmethod
    def from_api_result(cls, payload: Any) -> TelegramChatMemberProfile | None:
        if not isinstance(payload, dict):
            return None
        raw_user = payload.get("user")
        if not isinstance(raw_user, dict):
            return None
        user_id = str(raw_user.get("id") or "").strip()
        if not user_id:
            return None
        return cls(
            user_id=user_id,
            display_name=cls._display_name(raw_user, fallback=user_id),
            username=cls._normalize_username(raw_user.get("username")),
            is_bot=bool(raw_user.get("is_bot")),
            is_premium=bool(raw_user.get("is_premium")),
            status=cls._normalize_text(payload.get("status")),
            custom_title=cls._normalize_text(payload.get("custom_title")),
        )

    @staticmethod
    def _normalize_text(value: Any) -> str | None:
        normalized = " ".join(str(value or "").split()).strip()
        return normalized or None

    @staticmethod
    def _normalize_username(value: Any) -> str | None:
        username = str(value or "").strip().lstrip("@")
        return username or None

    @classmethod
    def _display_name(cls, payload: dict[str, Any], *, fallback: str) -> str:
        first_name = cls._normalize_text(payload.get("first_name")) or ""
        last_name = cls._normalize_text(payload.get("last_name")) or ""
        full_name = " ".join(part for part in (first_name, last_name) if part).strip()
        if full_name:
            return full_name
        username = cls._normalize_username(payload.get("username"))
        if username:
            return username
        return fallback


class TelegramBotApiClient:
    """Minimal reusable Telegram Bot API client for non-polling actions."""

    _TEXT_LIMIT = 4096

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
            "text": self._truncate_text(text),
        }
        if thread_id:
            payload["message_thread_id"] = self._scalar(thread_id)
        if reply_to_message_id:
            payload["reply_to_message_id"] = self._scalar(reply_to_message_id)
        return await self._call("sendMessage", payload)

    async def send_message_draft(
            self,
            *,
            chat_id: str,
            text: str,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": self._scalar(chat_id),
            "text": self._truncate_text(text),
        }
        return await self._call("sendMessageDraft", payload)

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

    async def get_chat_member(
            self,
            *,
            chat_id: str,
            user_id: str,
    ) -> Any:
        return await self._call("getChatMember", {
            "chat_id": self._scalar(chat_id),
            "user_id": self._scalar(user_id),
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

    async def get_user_profile_photos(
            self,
            *,
            user_id: str,
            limit: int = 1,
    ) -> Any:
        return await self._call("getUserProfilePhotos", {
            "user_id": self._scalar(user_id),
            "limit": limit,
        })

    async def get_file(
            self,
            *,
            file_id: str,
    ) -> Any:
        return await self._call("getFile", {"file_id": file_id})

    async def get_sticker_set(
            self,
            *,
            set_name: str,
    ) -> Any:
        return await self._call("getStickerSet", {"name": set_name})

    async def download_file(
            self,
            *,
            file_path: str,
    ) -> bytes:
        client = self._require_client()
        httpx = _require_httpx()
        url = f"{self._config.api_base.rstrip('/')}/file/bot{self._config.bot_token.get_secret_value()}/{file_path.lstrip('/')}"
        try:
            response = await client.get(url)
        except httpx.ConnectError as exc:
            raise RuntimeError(self._connect_error_message("downloadFile")) from exc
        response.raise_for_status()
        return bytes(response.content)

    async def delete_message(
            self,
            *,
            chat_id: str,
            message_id: str,
    ) -> Any:
        return await self._call("deleteMessage", {
            "chat_id": self._scalar(chat_id),
            "message_id": self._scalar(message_id),
        })

    async def edit_message_text(
            self,
            *,
            chat_id: str,
            message_id: str,
            text: str,
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": self._scalar(chat_id),
            "message_id": self._scalar(message_id),
            "text": self._truncate_text(text),
        }
        return await self._call("editMessageText", payload)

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

    @classmethod
    def _truncate_text(cls, text: str) -> str:
        normalized = str(text or "")
        if len(normalized) <= cls._TEXT_LIMIT:
            return normalized
        return normalized[:cls._TEXT_LIMIT]


class TelegramNativeControl:
    """High-level Telegram-native operations shared by CLI and IM runtime."""

    _USER_AVATAR_REFRESH_TTL_SECONDS = 24 * 60 * 60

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
        del project_root
        config = TelegramChannelProfileConfigLoader.load_runtime_config()
        if not config.bot_token.get_secret_value().strip():
            raise RuntimeError(
                "Telegram bot token is empty in "
                f"{TelegramChannelProfileConfigLoader.env_path().as_posix()}"
            )
        return cls(config)

    @classmethod
    @asynccontextmanager
    async def _chat_execution_lane(cls, *, chat_id: str) -> AsyncIterator[None]:
        async with IMExecutionLaneRegistry.lock(
            IMExecutionLaneRegistry.telegram_execution_key(chat_id),
        ):
            yield

    @classmethod
    def _current_chat_target_conversation(
            cls,
            *,
            chat_id: str,
            thread_id: str | None,
    ) -> IMConversationRef:
        snapshot = CurrentChatDeliveryEnvSnapshot.from_environ()
        normalized_chat_id = str(chat_id).strip()
        normalized_thread_id = str(thread_id or "").strip() or None
        if snapshot is not None and snapshot.conversation.chat_id == normalized_chat_id:
            if normalized_thread_id is None:
                return snapshot.conversation
            if snapshot.conversation.thread_id == normalized_thread_id:
                return snapshot.conversation
        return IMConversationRef(
            platform="telegram",
            chat_id=normalized_chat_id,
            thread_id=normalized_thread_id,
        )

    @classmethod
    def _record_current_chat_delivery(
            cls,
            *,
            chat_id: str,
            thread_id: str | None,
            delivery: CurrentChatToolDelivery | None,
    ) -> None:
        if delivery is None or not delivery.has_any:
            return
        CurrentChatDeliveryReceiptRegistry.record_from_env(
            target_conversation=cls._current_chat_target_conversation(
                chat_id=chat_id,
                thread_id=thread_id,
            ),
            delivery=delivery,
        )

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

    async def send_message_draft(
            self,
            *,
            chat_id: str,
            text: str,
    ) -> Any:
        return await self._client.send_message_draft(
            chat_id=chat_id,
            text=text,
        )

    async def get_chat(self, *, chat_id: str) -> Any:
        return await self._client.get_chat(chat_id=chat_id)

    async def get_chat_administrators(self, *, chat_id: str) -> Any:
        return await self._client.get_chat_administrators(chat_id=chat_id)

    async def get_chat_member_count(self, *, chat_id: str) -> Any:
        return await self._client.get_chat_member_count(chat_id=chat_id)

    async def get_chat_member(self, *, chat_id: str, user_id: str) -> Any:
        return await self._client.get_chat_member(chat_id=chat_id, user_id=user_id)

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

    async def get_user_profile_photos(self, *, user_id: str, limit: int = 1) -> Any:
        return await self._client.get_user_profile_photos(user_id=user_id, limit=limit)

    async def get_file(self, *, file_id: str) -> Any:
        return await self._client.get_file(file_id=file_id)

    async def get_sticker_set(self, *, set_name: str) -> Any:
        return await self._client.get_sticker_set(set_name=set_name)

    async def download_file(self, *, file_path: str) -> bytes:
        return await self._client.download_file(file_path=file_path)

    async def delete_message(
            self,
            *,
            chat_id: str,
            message_id: str,
    ) -> Any:
        return await self._client.delete_message(chat_id=chat_id, message_id=message_id)

    async def edit_message_text(
            self,
            *,
            chat_id: str,
            message_id: str,
            text: str,
    ) -> Any:
        return await self._client.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
        )

    @classmethod
    async def react_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            emoji: str,
            project_root: str | os.PathLike[str] | None = None,
            current_chat_delivery: CurrentChatToolDelivery | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    result = await control.react(chat_id=chat_id, message_id=message_id, emoji=emoji)
        cls._record_current_chat_delivery(
            chat_id=chat_id,
            thread_id=None,
            delivery=current_chat_delivery,
        )
        return result

    @classmethod
    async def send_sticker_from_settings(
            cls,
            *,
            chat_id: str,
            sticker_file_id: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
            current_chat_delivery: CurrentChatToolDelivery | None = None,
    ) -> Any:
        resolved_thread_id = await cls._resolve_thread_id(chat_id=chat_id, thread_id=thread_id)
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    result = await control.send_sticker(
                        chat_id=chat_id,
                        sticker_file_id=sticker_file_id,
                        thread_id=resolved_thread_id,
                        reply_to_message_id=reply_to_message_id,
                    )
        cls._record_current_chat_delivery(
            chat_id=chat_id,
            thread_id=resolved_thread_id,
            delivery=current_chat_delivery,
        )
        return result

    @classmethod
    async def send_message_from_settings(
            cls,
            *,
            chat_id: str,
            text: str,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
            current_chat_delivery: CurrentChatToolDelivery | None = None,
    ) -> Any:
        resolved_thread_id = await cls._resolve_thread_id(chat_id=chat_id, thread_id=thread_id)
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    result = await control.send_message(
                        chat_id=chat_id,
                        text=text,
                        thread_id=resolved_thread_id,
                        reply_to_message_id=reply_to_message_id,
                    )
        cls._record_current_chat_delivery(
            chat_id=chat_id,
            thread_id=resolved_thread_id,
            delivery=current_chat_delivery,
        )
        return result

    @classmethod
    async def send_message_draft_from_settings(
            cls,
            *,
            chat_id: str,
            text: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    return await control.send_message_draft(
                        chat_id=chat_id,
                        text=text,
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
    async def get_chat_member_from_settings(
            cls,
            *,
            chat_id: str,
            user_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.get_chat_member(chat_id=chat_id, user_id=user_id)

    @classmethod
    async def get_chat_member_profile_from_settings(
            cls,
            *,
            chat_id: str,
            user_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> TelegramChatMemberProfile | None:
        payload = await cls.get_chat_member_from_settings(
            chat_id=chat_id,
            user_id=user_id,
            project_root=project_root,
        )
        return TelegramChatMemberProfile.from_api_result(payload)

    @classmethod
    async def pin_chat_message_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            disable_notification: bool = False,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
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
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    return await control.unpin_chat_message(chat_id=chat_id, message_id=message_id)

    @classmethod
    async def leave_chat_from_settings(
            cls,
            *,
            chat_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    return await control.leave_chat(chat_id=chat_id)

    @classmethod
    async def cache_user_avatar_from_settings(
            cls,
            *,
            user_id: str,
            profile_name: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> str | None:
        avatar_path = PeopleStorage.avatar_path_for_platform(profile_name, "telegram")
        if avatar_path.exists():
            avatar_age_seconds = max(0.0, time.time() - avatar_path.stat().st_mtime)
            if avatar_age_seconds < cls._USER_AVATAR_REFRESH_TTL_SECONDS:
                return avatar_path.as_posix()

        async with cls.from_settings(project_root=project_root) as control:
            photos = await control.get_user_profile_photos(user_id=user_id, limit=1)
            if not isinstance(photos, dict):
                return None
            total_count = int(photos.get("total_count") or 0)
            if total_count <= 0:
                return None
            items = photos.get("photos")
            if not isinstance(items, list) or not items or not isinstance(items[0], list) or not items[0]:
                return None
            largest = items[0][-1]
            if not isinstance(largest, dict):
                return None
            file_id = str(largest.get("file_id") or "").strip()
            if not file_id:
                return None
            file_info = await control.get_file(file_id=file_id)
            if not isinstance(file_info, dict):
                return None
            file_path = str(file_info.get("file_path") or "").strip()
            if not file_path:
                return None
            content = await control.download_file(file_path=file_path)
            stored = await PeopleStorage.write_avatar(
                profile_name,
                platform="telegram",
                content=content,
            )
            return stored.as_posix()

    @classmethod
    async def get_sticker_set_from_settings(
            cls,
            *,
            set_name: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls.from_settings(project_root=project_root) as control:
            return await control.get_sticker_set(set_name=set_name)

    @classmethod
    async def delete_message_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    return await control.delete_message(chat_id=chat_id, message_id=message_id)

    @classmethod
    async def edit_message_text_from_settings(
            cls,
            *,
            chat_id: str,
            message_id: str,
            text: str,
            project_root: str | os.PathLike[str] | None = None,
    ) -> Any:
        async with cls._chat_execution_lane(chat_id=chat_id):
            async with TelegramOutboundPlane.chat_lane(chat_id):
                async with cls.from_settings(project_root=project_root) as control:
                    return await control.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=text,
                    )

    @staticmethod
    async def find_stickers(query: str, *, limit: int = 10) -> list[TelegramStickerRecord]:
        normalized = query.strip()
        if not normalized:
            return []
        emojis: Sequence[str] = tuple(part for part in normalized.split() if part) or (normalized,)
        return await TelegramStickerStore.find_all(emojis, limit=limit)

    @classmethod
    async def send_attachment_from_settings(
            cls,
            *,
            chat_id: str,
            path: str,
            kind: Literal["image", "audio", "video", "voice", "file"],
            caption: str | None = None,
            thread_id: str | None = None,
            reply_to_message_id: str | None = None,
            project_root: str | os.PathLike[str] | None = None,
            current_chat_delivery: CurrentChatToolDelivery | None = None,
    ) -> Any:
        del project_root
        config = TelegramChannelProfileConfigLoader.load_runtime_config()
        attachment_path = Path(path).expanduser().resolve()
        if not attachment_path.is_file():
            raise FileNotFoundError(f"attachment not found: {attachment_path}")
        await SelfieAlbumPolicy.assert_telegram_attachment_allowed(
            chat_id=str(chat_id),
            attachment_path=attachment_path,
        )
        resolved_thread_id = await cls._resolve_thread_id(chat_id=chat_id, thread_id=thread_id)

        async with cls._chat_execution_lane(chat_id=chat_id):
            channel = TelegramIMChannel.from_config(config)
            await channel.start()
            try:
                result = await channel.send(IMOutboundMessage(
                    conversation=IMConversationRef(
                        platform="telegram",
                        chat_id=str(chat_id),
                        thread_id=resolved_thread_id,
                    ),
                    text=(caption or "").strip(),
                    attachments=[IMAttachment(
                        kind=kind,
                        path=attachment_path.as_posix(),
                        filename=attachment_path.name,
                        mime="application/octet-stream",
                    )],
                    reply_to_message_id=reply_to_message_id,
                ))
                cls._record_current_chat_delivery(
                    chat_id=chat_id,
                    thread_id=resolved_thread_id,
                    delivery=current_chat_delivery,
                )
                return result.model_dump(mode="json")
            finally:
                await channel.stop()

    @staticmethod
    async def _resolve_thread_id(
            *,
            chat_id: str,
            thread_id: str | None,
    ) -> str | None:
        normalized_thread_id = str(thread_id or "").strip()
        if normalized_thread_id:
            return normalized_thread_id

        normalized_chat_id = str(chat_id or "").strip()
        if not normalized_chat_id.startswith("-"):
            return None
        return await TelegramGroupPatrolStateStorage.latest_thread_id(normalized_chat_id)


def _require_httpx():
    try:
        return importlib.import_module("httpx")
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "Telegram native actions require the optional dependency 'httpx'."
        ) from exc
