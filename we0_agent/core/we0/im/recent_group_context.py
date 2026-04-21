"""Recent cross-group context for private IM chats."""
from __future__ import annotations

import re
from datetime import datetime
import time

from pydantic import BaseModel

from we0_agent.core.we0.im.store import IMBindingStore
from we0_agent.core.project.bootstrap import instance_bootstrap
from we0_agent.core.project.instance import Instance
from we0_agent.core.session.message import AssistantMessage, TextPart, UserMessage
from we0_agent.core.session.session import MessageWithParts, Session
from we0_agent.core.storage.schema import SessionRow
from we0_agent.core.we0.storage.group_log_storage import GroupLogEntry, GroupLogStorage

_SENDER_ID_RE = re.compile(r"^Sender ID:\s*(.+)$", re.MULTILINE)
_SENDER_NAME_RE = re.compile(r"^Sender Name:\s*(.+)$", re.MULTILINE)
_SENDER_USERNAME_RE = re.compile(r"^Sender Username:\s*(.+)$", re.MULTILINE)


class IMIdentity(BaseModel):
    sender_id: str | None = None
    sender_name: str | None = None
    sender_username: str | None = None


class VisibleGroupMessage(BaseModel):
    label: str
    text: str
    timestamp: float | None = None
    sender_id: str | None = None
    sender_name: str | None = None
    sender_username: str | None = None
    is_assistant: bool = False
    is_room_context: bool = False


class RecentGroupInteractionsService:
    """Build We0-style recent group context for private chats."""

    MAX_GROUPS = 3
    MAX_BINDINGS = 8
    RECENT_WINDOW_SECONDS = 30 * 60
    MAX_MESSAGES_PER_GROUP = 15

    @classmethod
    async def build_for_private_chat(
            cls,
            *,
            session_id: str,
            user_id: str | None,
    ) -> str | None:
        identity = await cls._resolve_identity(session_id=session_id, user_id=user_id)
        if identity is None:
            return None

        group_bindings = [
            binding
            for binding in sorted(
                await IMBindingStore.list(),
                key=lambda item: item.updated_at,
                reverse=True,
            )
            if binding.platform == "telegram" and str(binding.chat_id).startswith("-")
        ][: cls.MAX_BINDINGS]
        if not group_bindings:
            return None

        snippets: list[str] = []
        for binding in group_bindings:
            snippet = await cls._build_group_snippet(binding.project_dir, binding.session_id, binding.chat_id, identity)
            if not snippet:
                continue
            snippets.append(snippet)
            if len(snippets) >= cls.MAX_GROUPS:
                break

        if not snippets:
            return None

        return (
                "⚠️ RECENT GROUP INTERACTIONS WITH THIS USER "
                "(This user was recently chatting with you in group chats. "
                "Use this context to understand what they might be following up on. "
                "If they DM you now with a short message, question, or reaction, it may be a soft continuation of one of these group threads):\n"
                + "\n\n".join(snippets)
                + "\n---END CROSS-GROUP CONTEXT---"
        )

    @classmethod
    async def _resolve_identity(
            cls,
            *,
            session_id: str,
            user_id: str | None,
    ) -> IMIdentity | None:
        messages = await Session.stream_messages(session_id)
        sender_id = cls._sender_id_from_user_id(user_id)
        for message in reversed(messages):
            if not isinstance(message.info, UserMessage):
                continue
            parsed = cls._parse_identity_from_message(message)
            if sender_id and not parsed.sender_id:
                parsed.sender_id = sender_id
            if parsed.sender_id or parsed.sender_username or parsed.sender_name:
                return parsed
        if not sender_id:
            return None
        return IMIdentity(sender_id=sender_id)

    @classmethod
    async def _build_group_snippet(
            cls,
            project_dir: str,
            session_id: str,
            chat_id: str,
            identity: IMIdentity,
    ) -> str | None:
        async def _load() -> tuple[SessionRow | None, list[MessageWithParts]]:
            row = await Session.get(session_id)
            messages = await Session.stream_messages(session_id)
            return row, messages

        row, messages = await Instance.provide(project_dir, _load, init=instance_bootstrap)
        visible = cls._visible_group_messages(messages)
        visible.extend(await cls._recent_room_context_messages(chat_id))
        visible.sort(key=lambda item: item.timestamp or 0.0)
        if not visible:
            return None

        recent_messages = cls._recent_relevant_messages(visible, identity)
        if not recent_messages:
            return None

        title = await cls._preferred_group_title(chat_id=chat_id, row=row)
        soft_note = cls._soft_continuation_note(recent_messages, identity)
        excerpt = "\n".join(
            f"[{cls._format_time(message.timestamp)}] [{message.label}]: {message.text}"
            for message in recent_messages[-cls.MAX_MESSAGES_PER_GROUP:]
        )
        if soft_note:
            return f"--- {title} (chatId: {chat_id}) ---\n{soft_note}\n{excerpt}"
        return f"--- {title} (chatId: {chat_id}) ---\n{excerpt}"

    @classmethod
    def _recent_relevant_messages(
            cls,
            visible: list[VisibleGroupMessage],
            identity: IMIdentity,
    ) -> list[VisibleGroupMessage]:
        window_start = time.time() - cls.RECENT_WINDOW_SECONDS
        recent: list[VisibleGroupMessage] = []
        for message in visible:
            if message.timestamp is None or message.timestamp <= window_start:
                continue
            if message.is_room_context or cls._matches_identity(message, identity) or message.is_assistant:
                recent.append(message)
        return recent

    @classmethod
    def _soft_continuation_note(
            cls,
            recent_messages: list[VisibleGroupMessage],
            identity: IMIdentity,
    ) -> str | None:
        conversational = [
            message
            for message in recent_messages
            if not message.is_room_context
        ]
        if not conversational:
            return None
        last = conversational[-1]
        if last.is_assistant:
            return (
                "Soft continuation hint: your last visible move with them here was your own reply, "
                "so a short DM from them may be reacting to that group message."
            )
        if cls._matches_identity(last, identity):
            return (
                "Soft continuation hint: their last visible move with you here was still hanging in the group, "
                "so a short DM may be carrying that thread over."
            )
        return None

    @classmethod
    def _visible_group_messages(cls, messages: list[MessageWithParts]) -> list[VisibleGroupMessage]:
        visible: list[VisibleGroupMessage] = []
        for message in messages:
            text = cls._extract_visible_text(message)
            if not text:
                continue
            if isinstance(message.info, AssistantMessage):
                visible.append(VisibleGroupMessage(
                    label="We0",
                    text=text,
                    timestamp=message.info.time.created,
                    is_assistant=True,
                ))
                continue
            if not isinstance(message.info, UserMessage):
                continue
            identity = cls._parse_identity_from_message(message)
            label = (
                    identity.sender_name
                    or identity.sender_username
                    or identity.sender_id
                    or "Unknown"
            )
            visible.append(VisibleGroupMessage(
                label=label,
                text=text,
                timestamp=message.info.time.created,
                sender_id=identity.sender_id,
                sender_name=identity.sender_name,
                sender_username=identity.sender_username,
            ))
        return visible

    @classmethod
    async def _recent_room_context_messages(cls, chat_id: str) -> list[VisibleGroupMessage]:
        entries = await GroupLogStorage.history(chat_id, limit=50)
        visible: list[VisibleGroupMessage] = []
        for entry in entries:
            if entry.sender_name != "System":
                continue
            text = " ".join(entry.text.split()).strip()
            if not text:
                continue
            visible.append(VisibleGroupMessage(
                label="System",
                text=text,
                timestamp=cls._history_timestamp(entry),
                is_room_context=True,
            ))
        return visible

    @classmethod
    async def _preferred_group_title(
            cls,
            *,
            chat_id: str,
            row: SessionRow | None,
    ) -> str:
        directory_entry = await GroupLogStorage.describe(chat_id)
        if directory_entry is not None:
            directory_title = str(directory_entry.title or "").strip()
            if directory_title and not directory_title.startswith("Group "):
                return directory_title

        if row is not None:
            normalized_title = str(row.title or "").strip()
            if normalized_title:
                return normalized_title

        return chat_id

    @classmethod
    def _parse_identity_from_message(cls, message: MessageWithParts) -> IMIdentity:
        sender_id = None
        sender_name = None
        sender_username = None
        for part in message.parts:
            if not isinstance(part, TextPart) or not part.synthetic:
                continue
            text = (part.text or "").strip()
            if not text.startswith("[IM Context]"):
                continue
            if match := _SENDER_ID_RE.search(text):
                sender_id = match.group(1).strip()
            if match := _SENDER_NAME_RE.search(text):
                sender_name = match.group(1).strip()
            if match := _SENDER_USERNAME_RE.search(text):
                sender_username = cls._normalize_username(match.group(1).strip())
        return IMIdentity(
            sender_id=sender_id,
            sender_name=sender_name,
            sender_username=sender_username,
        )

    @classmethod
    def _extract_visible_text(cls, message: MessageWithParts) -> str:
        parts = [
            " ".join(part.text.split())
            for part in message.parts
            if isinstance(part, TextPart)
               and not part.synthetic
               and not part.display_only
               and part.text
               and part.text.strip()
        ]
        return "\n".join(parts).strip()

    @classmethod
    def _matches_identity(cls, message: VisibleGroupMessage, identity: IMIdentity) -> bool:
        if identity.sender_id and message.sender_id and message.sender_id == identity.sender_id:
            return True
        if (
                identity.sender_username
                and message.sender_username
                and cls._normalize_username(message.sender_username) == identity.sender_username
        ):
            return True
        if (
                identity.sender_name
                and message.sender_name
                and message.sender_name.strip() == identity.sender_name.strip()
        ):
            return True
        return False

    @staticmethod
    def _sender_id_from_user_id(user_id: str | None) -> str | None:
        if not user_id or ":" not in user_id:
            return None
        _platform, _, sender_id = user_id.partition(":")
        return sender_id.strip() or None

    @staticmethod
    def _normalize_username(raw: str | None) -> str | None:
        text = (raw or "").strip()
        if not text:
            return None
        return f"@{text.lstrip('@')}"

    @staticmethod
    def _format_time(timestamp: float | None) -> str:
        if timestamp is None:
            return "??:??"
        return datetime.fromtimestamp(timestamp).strftime("%H:%M")

    @staticmethod
    def _history_timestamp(entry: GroupLogEntry) -> float | None:
        try:
            return datetime.fromisoformat(f"{entry.date}T{entry.time}").timestamp()
        except ValueError:
            return None
