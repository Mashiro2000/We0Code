from __future__ import annotations

import asyncio
from typing import Any

from pydantic import BaseModel, Field

from we0_agent.core.we0.im.telegram_actions import TelegramNativeControl
from we0_agent.core.we0.storage.group_log_storage import GroupDirectoryEntry, GroupLogEntry, GroupLogStorage
from we0_agent.core.we0.storage.people_storage import PeopleStorage


class TelegramGroupAdmin(BaseModel):
    display_name: str
    username: str | None = None
    user_id: str | None = None
    is_bot: bool = False
    status: str | None = None
    custom_title: str | None = None

    def render(self) -> str:
        suffix: list[str] = []
        if self.username:
            suffix.append(f"@{self.username}")
        if self.user_id:
            suffix.append(f"id:{self.user_id}")
        if self.status:
            suffix.append(f"status:{self.status}")
        if self.custom_title:
            suffix.append(f"title:{self.custom_title}")
        if self.is_bot:
            suffix.append("bot")
        details = " ".join(suffix)
        return f"{self.display_name} ({details})" if details else self.display_name


class TelegramGroupRemoteInfo(BaseModel):
    chat_id: str
    title: str
    chat_type: str | None = None
    username: str | None = None
    description: str | None = None
    member_count: int | None = None
    pinned_message: str | None = None
    admins: list[TelegramGroupAdmin] = Field(default_factory=list)


class TelegramGroupContextDocument(BaseModel):
    chat_id: str
    metadata: GroupDirectoryEntry | None = None
    remote: TelegramGroupRemoteInfo | None = None
    history: list[GroupLogEntry] = Field(default_factory=list)


class TelegramGroupContextService:
    """Build We0-style Telegram group context from local logs and live Telegram data."""

    @classmethod
    async def build(
            cls,
            chat_id: str,
            *,
            history_limit: int = 100,
            project_root: str | None = None,
    ) -> TelegramGroupContextDocument:
        metadata_task = GroupLogStorage.describe(chat_id)
        history_task = GroupLogStorage.history(chat_id, limit=history_limit)
        remote_task = cls._load_remote_info(chat_id, project_root=project_root)

        metadata, history, remote = await asyncio.gather(
            metadata_task,
            history_task,
            remote_task,
        )
        document = TelegramGroupContextDocument(
            chat_id=str(chat_id),
            metadata=metadata,
            remote=cls._merge_remote_with_metadata(
                chat_id=str(chat_id),
                remote=remote,
                metadata=metadata,
            ),
            history=history,
        )
        await cls._sync_people_profiles(document, project_root=project_root)
        return document

    @classmethod
    async def build_text(
            cls,
            chat_id: str,
            *,
            history_limit: int = 100,
            project_root: str | None = None,
    ) -> str:
        return cls.render(await cls.build(
            chat_id,
            history_limit=history_limit,
            project_root=project_root,
        ))

    @classmethod
    def render(cls, document: TelegramGroupContextDocument) -> str:
        remote = document.remote
        metadata = document.metadata
        title = remote.title if remote is not None else (
            metadata.title if metadata is not None else f"Group {document.chat_id}")
        chat_type = remote.chat_type if remote is not None else (metadata.chat_type if metadata is not None else None)
        known_members = metadata.members if metadata is not None else []
        admins = remote.admins if remote is not None else []

        lines = [
            "[Group]",
            f"chat_id={document.chat_id}",
            f"title={title}",
            f"type={chat_type or '(unknown)'}",
            f"username={cls._render_username(remote.username if remote is not None else None)}",
            f"description={(remote.description if remote is not None and remote.description else '(none)')}",
            f"member_count={remote.member_count if remote is not None and remote.member_count is not None else '(unknown)'}",
            f"known_member_count={len(known_members)}",
            f"admin_count={len(admins)}",
            f"pinned_message={(remote.pinned_message if remote is not None and remote.pinned_message else '(none)')}",
        ]

        lines.extend([
            "",
            "[Known Members]",
            *([f"- {member.render()}" for member in known_members[:20]] or ["- (none yet)"]),
            "",
            "[Admins]",
            *([f"- {admin.render()}" for admin in admins] or ["- (none)"]),
            "",
            "[Recent History]",
            *([entry.render_with_date() for entry in document.history] or ["(empty)"]),
        ])
        return "\n".join(lines)

    @classmethod
    async def _load_remote_info(
            cls,
            chat_id: str,
            *,
            project_root: str | None,
    ) -> TelegramGroupRemoteInfo | None:
        results = await asyncio.gather(
            TelegramNativeControl.get_chat_from_settings(chat_id=chat_id, project_root=project_root),
            TelegramNativeControl.get_chat_administrators_from_settings(chat_id=chat_id, project_root=project_root),
            TelegramNativeControl.get_chat_member_count_from_settings(chat_id=chat_id, project_root=project_root),
            return_exceptions=True,
        )
        chat_result, admins_result, member_count_result = results

        chat = chat_result if isinstance(chat_result, dict) else {}
        if not chat and all(isinstance(item, Exception) for item in results):
            return None

        admins: list[TelegramGroupAdmin] = []
        if isinstance(admins_result, list):
            admins = [cls._parse_admin(item) for item in admins_result if isinstance(item, dict)]

        member_count: int | None = None
        if isinstance(member_count_result, int):
            member_count = member_count_result
        elif isinstance(member_count_result, str) and member_count_result.isdigit():
            member_count = int(member_count_result)

        return TelegramGroupRemoteInfo(
            chat_id=str(chat_id),
            title=cls._normalize_text(str(chat.get("title") or "")) or f"Group {chat_id}",
            chat_type=cls._normalize_text(str(chat.get("type") or "")) or None,
            username=cls._normalize_username(chat.get("username")),
            description=cls._normalize_text(str(chat.get("description") or "")) or None,
            member_count=member_count,
            pinned_message=cls._render_message_preview(chat.get("pinned_message")),
            admins=admins,
        )

    @classmethod
    def _merge_remote_with_metadata(
            cls,
            *,
            chat_id: str,
            remote: TelegramGroupRemoteInfo | None,
            metadata: GroupDirectoryEntry | None,
    ) -> TelegramGroupRemoteInfo | None:
        if remote is None and metadata is None:
            return None
        if remote is None and metadata is not None:
            return TelegramGroupRemoteInfo(
                chat_id=str(chat_id),
                title=metadata.title,
                chat_type=metadata.chat_type,
            )
        if remote is None:
            return None
        if metadata is None:
            return remote
        if not remote.title or remote.title == f"Group {chat_id}":
            remote.title = metadata.title
        if remote.chat_type is None:
            remote.chat_type = metadata.chat_type
        return remote

    @classmethod
    def _parse_admin(cls, payload: dict[str, Any]) -> TelegramGroupAdmin:
        raw_user = payload.get("user")
        user: dict[str, Any] = raw_user if isinstance(raw_user, dict) else {}
        return TelegramGroupAdmin(
            display_name=cls._display_name(user, fallback=str(user.get("id") or "Unknown")),
            username=cls._normalize_username(user.get("username")),
            user_id=cls._normalize_text(str(user.get("id") or "")) or None,
            is_bot=bool(user.get("is_bot")),
            status=cls._normalize_text(str(payload.get("status") or "")) or None,
            custom_title=cls._normalize_text(str(payload.get("custom_title") or "")) or None,
        )

    @classmethod
    def _render_message_preview(cls, payload: Any) -> str | None:
        if not isinstance(payload, dict):
            return None
        sender = payload.get("from") if isinstance(payload.get("from"), dict) else {}
        sender_name = cls._display_name(sender, fallback="Unknown")
        text = cls._normalize_text(str(payload.get("text") or payload.get("caption") or ""))
        if not text:
            if payload.get("photo"):
                text = "[photo]"
            elif payload.get("document"):
                text = "[document]"
            elif payload.get("sticker"):
                text = "[sticker]"
            elif payload.get("video"):
                text = "[video]"
        if not text:
            return None
        return f"[{sender_name}] {text}"

    @staticmethod
    def _render_username(username: str | None) -> str:
        if not username:
            return "(none)"
        return username if username.startswith("@") else f"@{username}"

    @staticmethod
    def _normalize_text(value: str | None) -> str:
        return " ".join(str(value or "").split()).strip()

    @staticmethod
    def _normalize_username(value: Any) -> str | None:
        username = str(value or "").strip().lstrip("@")
        return username or None

    @classmethod
    def _display_name(cls, user: dict[str, Any], *, fallback: str) -> str:
        first = cls._normalize_text(str(user.get("first_name") or ""))
        last = cls._normalize_text(str(user.get("last_name") or ""))
        full_name = " ".join(part for part in [first, last] if part).strip()
        if full_name:
            return full_name
        username = cls._normalize_username(user.get("username"))
        if username:
            return username
        return cls._normalize_text(fallback) or "Unknown"

    @classmethod
    async def _sync_people_profiles(
            cls,
            document: TelegramGroupContextDocument,
            *,
            project_root: str | None,
    ) -> None:
        seen: set[str] = set()

        async def _upsert(
                *,
                sender_id: str | None,
                sender_name: str | None,
                sender_username: str | None,
        ) -> None:
            normalized_id = cls._normalize_text(sender_id or "") or None
            normalized_name = cls._normalize_text(sender_name or "") or None
            normalized_username = cls._normalize_username(sender_username)
            key = "|".join([
                normalized_id or "",
                normalized_name or "",
                normalized_username or "",
            ])
            if not key or key in seen:
                return
            seen.add(key)

            profile = await PeopleStorage.upsert_identity(
                platform="telegram",
                sender_id=normalized_id or "",
                sender_name=normalized_name,
                sender_username=normalized_username,
            )
            if normalized_id:
                await TelegramNativeControl.cache_user_avatar_from_settings(
                    user_id=normalized_id,
                    profile_name=profile.name,
                    project_root=project_root,
                )

        if document.metadata is not None:
            for member in document.metadata.members:
                await _upsert(
                    sender_id=member.user_id,
                    sender_name=member.display_name,
                    sender_username=member.username,
                )

        if document.remote is not None:
            for admin in document.remote.admins:
                await _upsert(
                    sender_id=admin.user_id,
                    sender_name=admin.display_name,
                    sender_username=admin.username,
                )
